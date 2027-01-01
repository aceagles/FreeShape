"""The process executor: the engine contract with one worker process per tab (ADR 0002).

Each tab runs in its own `concurrent.futures.ProcessPoolExecutor(max_workers=1)` with the "spawn" start
method (the only one a packaged Windows / macOS build has); its first call (worker.load) loads the tab. The
standard pool supervises the child: if it dies, the pool breaks and every pending future raises
`BrokenProcessPool`, which marks the tab errored (`TabErrored`) -- the other tabs, in other processes, carry
on. `restart(tab)` builds a new pool and brings the tab back.

The parent holds the authoritative state of every tab: the bytes it was opened from (`open_tab_data`; `open_tab`
reads them from the file once, at open), the blobs those bytes name (read from the caller's blob lookup and sent
with the load), and every edit applied since, saved or not. A worker builds its tab from those bytes and never
reads the tab file. A restart replays the log onto the bytes -- not onto the file, which may be stale or
rewritten -- so a crash loses no edit, however long ago the last save was.

The parent also owns the Link graph. A tab that consumes others (an assembly, a drawing) gets, with each call,
the outputs of the tabs its links name -- parts as BREP bytes with their hashes and element-name maps, a
studio's variables, an assembly's placements -- matched to open tabs by the in-process rule (tab id, uid, then file
path, opening a linked file as a tab of its own if no tab has it). They are sent only when they changed.
Each hand-over is recorded as an edge in `links.graph` with a digest of what was handed; after `submit_edit`
the tabs that consume the edited one are rebuilt, each once, in topological order, if their digest changed
(`rebuild_dependents`). `submit` alone does not do that: call `rebuild_dependents` after it. The
worker never resolves a link from disk: it has no view of the other open tabs, so the file would miss their
unsaved edits.

Starting a worker costs a Python start plus `import OCP` -- seconds, against milliseconds for an edit. So a
spare worker is kept warm (`Spares`): a pool already started, its initializer run and OCP imported, holding
no tab. Opening or restarting a tab takes the spare and starts the next one in the background.

Threads: call the engine from one thread. `submit` returns a Future that completes on the pool's own thread;
that callback only updates the tab's own record. A preview that waited behind another (`_queue_preview`) is
handed to the worker from that thread, with no inputs: the engine's thread sent them ahead of it.
With Qt up, the cyclic garbage collector runs only on the GUI
thread (`gui_gc`): the pools' threads allocate while that thread waits on them, and a Qt widget they collected
would wait for the GUI thread in turn (issue #72).
"""
from __future__ import annotations

import copy
import itertools
import multiprocessing
import multiprocessing.connection
import os
import secrets
import sys
import threading
import time
from concurrent.futures import CancelledError, Future, ProcessPoolExecutor
from concurrent.futures import wait as wait_futures
from concurrent.futures.process import BrokenProcessPool

from .. import blobstore
from .. import document as D
from .. import gui_gc
from .. import kernel as K
from .. import links
from .. import migrations as M
from ..sources import as_resolver
from .. import tabkinds as TK
from .. import timing
from . import worker as W
from .contract import Engine, EngineError, TabErrored
from .encode import Encoder
from .executor import KINDS, fetch_blobs, file_kind, put_blobs, read_data
from .inputs import cross_package, external_id
from .linkgraph import key_configs, lean_package, link_key, package_digest, propagate

STOP_GRACE_S = 3.0           # how long a closed tab's worker gets to finish before it is killed
STALL_S = 300.0              # a worker with a call to answer that uses no CPU for this long is stuck: it is ended
WATCH_EVERY_S = 5.0          # how often a waiting call checks that its worker is still working


def cpu_seconds(pid):
    """CPU time (user + system, all threads) process `pid` has used, or None where it can't be read (macOS, for
    now: there Cancel is the only way out of a stuck worker). A worker
    that is building uses CPU all the time, even while one long OCC call holds the GIL, so CPU time is how a
    caller tells a busy worker from a stuck one."""
    try:
        if sys.platform.startswith("linux"):
            with open(f"/proc/{pid}/stat", "rb") as fh:
                f = fh.read().rsplit(b")", 1)[1].split()        # the name, in brackets, may hold spaces
            return (int(f[11]) + int(f[12])) / os.sysconf("SC_CLK_TCK")
        if sys.platform == "win32":
            return _win_cpu_seconds(pid)
    except (OSError, ValueError, IndexError):
        return None
    return None


def _win_cpu_seconds(pid):
    import ctypes
    from ctypes import wintypes
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.OpenProcess.restype = wintypes.HANDLE
    k.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    k.GetProcessTimes.argtypes = (wintypes.HANDLE,) + (ctypes.POINTER(wintypes.FILETIME),) * 4
    k.CloseHandle.argtypes = (wintypes.HANDLE,)
    h = k.OpenProcess(0x1000, False, int(pid))      # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return None
    try:
        t = [wintypes.FILETIME() for _ in range(4)]   # creation, exit, kernel, user
        if not k.GetProcessTimes(h, *(ctypes.byref(x) for x in t)):
            return None
        return sum((x.dwHighDateTime << 32 | x.dwLowDateTime) for x in t[2:]) / 1e7
    finally:
        k.CloseHandle(h)


def _new_pool(ctx):
    """A single-worker pool whose process is started now (it imports the engine while nobody waits)."""
    timing.mark("worker: starting a process")
    pool = ProcessPoolExecutor(max_workers=1, mp_context=ctx, initializer=W.initialize, initargs=(os.getpid(),))
    fut = pool.submit(W.probe)
    if timing.ON:
        fut.add_done_callback(lambda f: timing.mark("worker: process warm (OCP imported)"))
    return pool


class Spares:
    """Warm workers holding no tab yet, shared by every ProcessEngine of this process. Each ends with this
    process (the pool's exit handler) or when it goes away (worker._watch_parent)."""

    def __init__(self):
        self._ready = []
        self._lock = threading.Lock()

    def take(self, ctx, keep=1):
        """A started pool for a new tab; then tops the spares back up to `keep`."""
        pool = None
        with self._lock:
            while self._ready and pool is None:
                cand = self._ready.pop(0)
                if getattr(cand, "_broken", False):
                    cand.shutdown(wait=False, cancel_futures=True)
                else:
                    pool = cand
        if pool is None:
            pool = _new_pool(ctx)
        _time_warm(pool)
        self.fill(ctx, keep)
        return pool

    def fill(self, ctx, keep=1):
        with self._lock:
            while len(self._ready) < keep:
                self._ready.append(_new_pool(ctx))

    def clear(self):
        """End every spare (wait=True: their processes are gone when this returns)."""
        with self._lock:
            ready, self._ready = self._ready, []
        for pool in ready:
            pool.shutdown(wait=True, cancel_futures=True)


SPARES = Spares()


def warm_spare(keep=1):
    """Start warm workers until `keep` are ready to take a tab. Returns at once: each one starts and imports
    OCP in the background. For a caller that wants the first tab it opens to find one (`freeshape serve`, F42)."""
    SPARES.fill(multiprocessing.get_context("spawn"), keep)


def _time_warm(pool):
    """Record on `pool` how long, from now, its worker takes to answer: about 0 for a warm spare, the process
    start plus `import OCP` for a cold one. Read by `ProcessEngine.worker_wait` (the open timing, F42)."""
    t0 = time.perf_counter()

    def done(_f):
        pool.warm_wait_s = time.perf_counter() - t0
    try:
        pool.submit(W.probe).add_done_callback(done)
    except Exception:                    # noqa: BLE001 -- a broken pool: the load that follows reports it
        pass


class _Tab:
    """The parent's record of one tab."""

    def __init__(self, kind, path, data, name):
        self.tab = None
        self.kind = kind
        self.path = path
        self.data = data         # the file's bytes at open (None for a new tab): what the edit log replays onto
        self.name = name
        self.uid = None
        self.edits = []          # every edit applied since `data`, saves included -- the unsaved state
        self.revision = 0
        self.sources = []        # every link source this tab has held, so its inputs go with each call
        self.pool = None
        self.pid = None
        self.error = None        # why the worker stopped, while the tab is errored
        self.epoch = 0           # bumps on every (re)start
        self.wants = {}          # upstream tab id -> link keys it reads, as of the last `_upstream`
        self.sent = None         # key of the upstream outputs the worker holds
        self.lean = {}           # configurations -> (state key, package): this tab's outputs as an input of other tabs
        self.open_name = None    # the name open_tab_data was given (None: the data's own)
        self.lookup = None       # the blob lookup open_tab_data was given
        self.blobs = {}          # {key: bytes} the worker holds: sent from `lookup`, or returned by it (`tab_data`)
        self.previews = 0        # preview numbers handed out (I5.4)
        self.id_seed = secrets.token_hex(8)     # seeds the worker's id suffixes, so a restart mints the same ids
        self.preview_busy = False    # a preview is with the worker (submitted to its pool, not yet answered)
        self.preview_wait = None     # (arg, Future) of the one preview waiting behind it, or None
        self.lock = threading.Lock()

    def take_meta(self, meta):
        with self.lock:
            self.name, self.path, self.uid = meta["name"], meta["path"], meta["uid"]
            self.revision, self.pid = meta["revision"], meta["pid"]
            for src in meta["sources"]:
                if src not in self.sources:
                    self.sources.append(src)


def _file_sources(kind, d, path):
    """The link sources an Assembly or Drawing file holds, read without loading it (so its inputs can go with the load)."""
    if kind == "variables":
        return []
    try:
        d = M.migrate(TK.get(kind).chain, copy.deepcopy(d), path)
    except Exception:            # noqa: BLE001 -- the worker's own load reports a bad file
        return []
    out = []
    for src in links.tab_sources(kind, d):
        src = dict(src)
        if path is not None and src.get("relpath") and not (src.get("path") and os.path.exists(src["path"])):
            # as the loaders do
            cand = os.path.normpath(os.path.join(os.path.dirname(path), src["relpath"]))
            if os.path.exists(cand):
                src["path"] = cand
        out.append(src)
    return out


def _superseded(arg):
    """The answer of a preview a newer request replaced before it started."""
    return {"preview": arg["number"], "feature": arg["feature"], "ok": False, "outputs": None, "error": None,
            "superseded": True}


def _answer(out, result=None, error=None):
    """Settle a preview's Future, unless its waiter has cancelled it already."""
    if out.set_running_or_notify_cancel():
        if error is not None:
            out.set_exception(error)
        else:
            out.set_result(result)


def _wait_exit(proc, timeout):
    try:
        return bool(multiprocessing.connection.wait([proc.sentinel], timeout))
    except (ValueError, OSError):       # already joined and closed
        return True


class ProcessEngine(Engine):
    """`spares`: how many warm workers to keep ready for the next tab (0: start each worker on demand).
    `id_policy`: how the workers make new feature ids (document.set_id_policy: None or "hosted")."""

    def __init__(self, meshes=True, spares=1, placed=False, stall_s=STALL_S, id_policy=None):
        self.id_policy = id_policy
        self.meshes = meshes
        self.stall_s = stall_s                 # None: wait on a worker for as long as it takes (`_watch`)
        self.placed = placed                   # Part Studio parts may come as placed copies (contract.PartOut.loc)
        self.spares = spares
        self._ctx = multiprocessing.get_context("spawn")
        self.links = links.LinkResolver()      # the Link graph: edges only, nothing is resolved through it
        self.document_id = None                # the Document these tabs belong to (`use_document`)
        self.cross = None                      # resolves a source naming another Document, pinned to a Version
        self._pinned = {}                      # (Document, folder path, Version, tab, kind) -> (id, package, state)
        self._pin_enc = Encoder(meshes=False)
        self.by_tab_id = False                 # a tab was opened by data with no path: tab-id sources match by id only
        self._tabs: dict[str, _Tab] = {}
        self._ids = itertools.count(1)

    # ------------------------------------------------------------------ workers
    def _start(self, t, upstream, key):
        spec = {"tab": t.tab, "kind": t.kind, "path": t.path, "data": t.data, "name": t.name,
                "edits": copy.deepcopy(t.edits), "revision": t.revision, "meshes": self.meshes, "placed": self.placed,
                "upstream": upstream, "upstream_key": key, "document_id": self.document_id,
                "open_name": t.open_name, "blobs": None if t.lookup is None else dict(t.blobs),
                "by_tab_id": self.by_tab_id, "id_policy": self.id_policy, "id_seed": t.id_seed}
        t.epoch += 1
        t.error, t.lean, t.sent = None, {}, key
        timing.mark(f"engine: tab {t.tab} needs a worker")
        gui_gc.guard()
        t.pool = SPARES.take(self._ctx, self.spares)
        t.take_meta(self._wait(t, t.pool.submit(W.load, spec)))
        timing.mark(f"engine: tab {t.tab} loaded in its worker")

    def _stop(self, t):
        pool, t.pool = t.pool, None
        if pool is None:
            return
        procs = list((getattr(pool, "_processes", None) or {}).values())
        pool.shutdown(wait=False, cancel_futures=True)
        for p in procs:
            if not _wait_exit(p, STOP_GRACE_S):
                p.kill()
                _wait_exit(p, STOP_GRACE_S)

    def _died(self, t, exc):
        with t.lock:
            if t.error is None:
                t.error = f"its worker process (pid {t.pid}) stopped ({exc})"

    def _check_alive(self, t):
        """Mark the tab errored if its worker is gone, without sending it anything."""
        if t.error is None and t.pool is not None:
            procs = list((getattr(t.pool, "_processes", None) or {}).values())
            if getattr(t.pool, "_broken", False) or any(_wait_exit(p, 0) for p in procs):
                self._died(t, "the process exited")
        if t.error is not None:
            raise TabErrored(t.tab, t.error)

    def _watch(self, t, fut):
        """fut.result(), for a call the tab's worker is running. A worker that is alive but has used no CPU for
        `stall_s` seconds will not answer: it is ended (`abort`) and the call raises TabErrored saying so. A
        busy worker is never ended, however long the build; Cancel (`abort`) stops one nobody wants."""
        if self.stall_s is None:
            return fut.result()
        cpu, since = None, time.monotonic()
        while not wait_futures([fut], WATCH_EVERY_S).done:
            gui_gc.collect_if_due()
            procs = list((getattr(t.pool, "_processes", None) or {}).keys()) if t.pool is not None else []
            now = [cpu_seconds(p) for p in procs]
            if not procs or None in now:        # no worker yet, or its CPU time can't be read: no watchdog
                cpu, since = None, time.monotonic()
                continue
            used, idle = sum(now), time.monotonic() - since
            if cpu is None or used - cpu > max(0.1, 0.01 * idle):   # more than 1% of a core: still working
                cpu, since = used, time.monotonic()
            elif time.monotonic() - since > self.stall_s:
                self.abort(t.tab, f"its worker stopped answering: it did no work for {self.stall_s:.0f} s")
                break
        return fut.result()

    def _wait(self, t, fut):
        try:
            return self._watch(t, fut)
        except BrokenProcessPool as e:
            self._died(t, e)
            raise TabErrored(t.tab, t.error) from e
        except BaseException:
            t.sent = None           # whatever the worker holds now, resend the inputs with the next call
            raise

    def _submit(self, t, op, arg=None, seen=(), blobs=None):
        gui_gc.guard()
        if op == "preview":
            return self._queue_preview(t, arg)
        self._check_alive(t)
        upstream, key = self._upstream(t, seen)
        self._record_inputs(t, upstream)
        try:
            fut = t.pool.submit(W.call, op, arg, upstream if key != t.sent else None, key, blobs or None)
        except BrokenProcessPool as e:
            self._died(t, e)
            raise TabErrored(t.tab, t.error) from e
        t.sent = key                # calls run in order in the one worker, so the next call finds them there
        return fut

    def _call(self, t, op, arg=None, seen=()):
        return self._wait(t, self._submit(t, op, arg, seen))

    # ------------------------------------------------------------------ previews (I5.4)
    def _queue_preview(self, t, arg):
        """The queue rule for previews. A tab has at most one preview with its worker and one waiting behind it:
        a request while the worker has one becomes the waiting one, and supersedes the one that was waiting (it
        never started; its Future answers `superseded`). The waiting one goes to the worker when the one before it
        answers. So requests made faster than the worker builds cost at most two rebuilds per burst, and the
        newest is always built. Returns a Future of the answer."""
        self._check_alive(t)
        upstream, key = self._upstream(t)
        self._record_inputs(t, upstream)
        if key != t.sent:
            # the inputs as they are now go to the worker first, so a waiting preview can be sent with none (it
            # runs after every call made before it, on the inputs the last of them handed over)
            try:
                t.pool.submit(W.call, "meta", None, upstream, key)
            except BrokenProcessPool as e:
                self._died(t, e)
                raise TabErrored(t.tab, t.error) from e
            t.sent = key
        out = Future()
        with t.lock:
            busy = t.preview_busy
            if busy:
                old, t.preview_wait = t.preview_wait, (arg, out)
            else:
                t.preview_busy = True
        if busy:
            if old is not None:
                _answer(old[1], _superseded(old[0]))
            return out
        self._send_preview(t, arg, out)
        return out

    def _send_preview(self, t, arg, out):
        """Hand one preview to the worker; its answer goes to `out` and then the waiting one, if any, follows.
        Runs on the engine's thread for the first and on the pool's thread for each that waited."""
        try:
            if t.pool is None:
                raise EngineError(f"tab {t.tab!r} is closed")
            if t.error is not None:
                raise TabErrored(t.tab, t.error)
            fut = t.pool.submit(W.call, "preview", arg)
        except BaseException as e:      # noqa: BLE001 -- answered through `out`
            fut = Future()
            fut.set_exception(e)
        fut.add_done_callback(lambda f: self._preview_done(t, f, out))

    def _preview_done(self, t, fut, out):
        err = None
        try:
            got = fut.result()
        except BrokenProcessPool as e:
            self._died(t, e)
            err = TabErrored(t.tab, t.error)
        except CancelledError:
            err = EngineError(f"tab {t.tab!r} closed before its preview ran")
        except BaseException as e:      # noqa: BLE001 -- handed to the caller
            err = e
        with t.lock:
            nxt, t.preview_wait = t.preview_wait, None
            t.preview_busy = nxt is not None
        _answer(out, got if err is None else None, err)
        if nxt is not None:
            self._send_preview(t, *nxt)

    # ------------------------------------------------------------------ the Link graph
    def use_document(self, document_id, registry=None):
        """Say which Document the tabs belong to. A source naming another Document is then never matched to a
        tab, and is resolved through `registry` (a sources.SourceResolver; a bare Document registry is wrapped
        in a FolderRegistryResolver) at its pinned Version (`_external`)."""
        registry = as_resolver(registry)
        cur = getattr(self.cross, "sources", None)
        if document_id != self.document_id or (registry is not cur and registry != cur):
            self.document_id = document_id
            self.cross = links.LinkResolver(registry=registry) if registry is not None else None
            if self.cross is not None:
                self.cross.own_id = document_id
            self._pinned.clear()

    def _external(self, src):
        """(id, package, state) of the pinned view a cross-Document source names, or None when it does not
        resolve (the consumer's worker then reports the unresolved link). Cached per Document, source key (the
        folder path), Version and tab: a Version does not change."""
        kind = src.get("kind")
        if kind not in ("studio", "assembly", "variables") or self.cross is None:
            return None
        try:
            doc = src.get("document") or self.document_id      # no Document named: a Version of this one (I1.11)
            config = src.get("config") if kind == "studio" else None
            key = (doc, self.cross.sources.source_key(doc), src.get("version"), src.get("tab"), kind, config)
            hit = self._pinned.get(key)
            if hit is None:
                pkg = cross_package(kind, self.cross._cross_doc(dict(src, document=doc), kind), self._pin_enc,
                                    (config,) if config else ())
                hit = self._pinned[key] = (external_id(src), pkg, package_digest(kind, lean_package(pkg)))
            return hit
        except Exception:               # noqa: BLE001 -- an unreadable pin is the consumer's error, not ours
            return None

    def _match(self, src):
        """The open tab a link source names -- by uid, then file path -- opening the file as a tab of its own
        if no tab has it. The rule of InProcessEngine.provide; worker._WorkerEngine.provide applies it again
        to what is sent, so both sides agree. A source of another Document names no tab of this one."""
        kind = src.get("kind")
        if kind not in ("studio", "assembly", "variables") or links.is_pinned(src, self.document_id):
            return None
        uid, path = src.get("uid"), src.get("path")
        tabs = [t for t in self._tabs.values() if t.kind == kind]
        hit = self._tabs.get(src.get("tab")) if src.get("tab") else None
        if hit is not None and hit.kind != kind:
            hit = None
        if hit is None:
            hit = next((t for t in tabs if uid and t.uid == uid), None)
        if hit is None and path and not (src.get("tab") and self.by_tab_id):    # a tab id names it: never a path
            hit = self._by_path(path)
            if hit is None and os.path.exists(path):
                try:
                    if file_kind(path) == kind:
                        hit = self._tabs[self.open_tab(path)]
                except Exception:       # noqa: BLE001 -- an unreadable link is the consumer's error, not ours
                    hit = None
        return hit if hit is not None and hit.kind == kind else None

    def _upstream(self, t, seen=()):
        """({tab id: package}, key) of the outputs `t` consumes. The key changes whenever any of them does. A
        studio's package carries the configurations `t`'s sources name."""
        seen = seen + (t,)
        pkgs, key, wants, live = {}, [], {}, []
        for src in list(t.sources):
            if links.is_pinned(src, self.document_id):      # a pinned input: its package, and no live edge
                ext = self._external(src)
                if ext is not None:
                    wants.setdefault(ext[0], set()).add(link_key(src))
                    if ext[0] not in pkgs:
                        pkgs[ext[0]] = ext[1]
                        key.append((ext[0], ext[2]))
                continue
            u = self._match(src)
            if u is not None and u in seen and u.kind == "studio" and u.tab not in pkgs:
                # I1.8: a source that leads back to `t`. Its consumer gets an empty studio that is in error, so the
                # Derived that closes the loop turns red naming it; the edge keeps the cycle in the Link graph.
                loop = " -> ".join(self._label(x.tab) for x in (seen[seen.index(u):] + (u,)))
                msg = "Circular link: " + loop
                wants.setdefault(u.tab, set()).add(link_key(src))
                pkgs[u.tab] = {"kind": "studio", "uid": u.uid, "name": str(u.name), "path": u.path, "parts": [],
                               "error": msg}
                key.append((u.tab, ("cycle", msg)))
                continue
            if u is None or u in seen:
                continue
            wants.setdefault(u.tab, set()).add(link_key(src))
            if u not in live:
                live.append(u)
        for u in live:                  # once every source is seen: the configurations each tab is read in
            if u.tab in pkgs:
                continue
            lean = self._lean(u, seen, key_configs(wants[u.tab]))
            if lean is not None:
                pkgs[u.tab] = lean[1]
                key.append((u.tab, lean[0]))
        t.wants = {up: tuple(sorted(k)) for up, k in wants.items()}
        return pkgs, tuple(key)

    def _record_inputs(self, t, pkgs):
        """Record the edges into `t` for the outputs just handed to its worker. An upstream tab that was not
        handed (its worker is down) keeps the edge it had."""
        old = self.links.graph.inputs(t.tab)
        edges = {}
        for up, keys in t.wants.items():
            pkg = pkgs.get(up)
            if pkg is not None:
                edges[up] = links.Edge(pkg["kind"], keys, package_digest(pkg["kind"], lean_package(pkg), keys))
            elif up in old:
                edges[up] = old[up]
        self.links.record_inputs(t.tab, edges)

    def _digest_now(self, tab, edge):
        u = self._tabs.get(tab)
        lean = self._lean(u, (), key_configs(edge.keys)) if u is not None else None
        if lean is None:                          # closed or down: its consumers keep the version they have
            return edge.digest
        return package_digest(u.kind, lean_package(lean[1]), edge.keys)

    def _label(self, tab):
        t = self._tabs.get(tab)
        return f"{tab} “{t.name}”" if t is not None else str(tab)

    def rebuild_dependents(self, tab):
        self._get(tab)
        return propagate(self.links.graph, tab, self._digest_now,
                         lambda x: self._call(self._tabs[x], "rebuild"), self._label)

    def _lean(self, u, seen, configs=()):
        """(state key, package) of tab `u` as an input, carrying the configurations `configs` (a sorted tuple of
        names) besides the active one; cached per `configs` until its revision or its own inputs change.
        None while `u` is errored: its consumers then keep showing its last version, as when it is closed."""
        if u.error is not None:
            return None
        state = (u.epoch, u.revision, self._upstream(u, seen)[1], tuple(configs))
        hit = u.lean.get(state[3])
        if hit is None or hit[0] != state:
            u.lean = {c: v for c, v in u.lean.items() if v[0][:3] == state[:3]}     # drop what is out of date
            try:
                hit = u.lean[state[3]] = (state, self._call(u, "upstream", list(configs), seen=seen))
            except TabErrored:
                return None
        return hit

    # ------------------------------------------------------------------ tab registry
    def _get(self, tab) -> _Tab:
        t = self._tabs.get(tab)
        if t is None:
            raise EngineError(f"no tab {tab!r}")
        return t

    def _by_path(self, path):
        ap = os.path.abspath(path)
        return next((t for t in self._tabs.values() if t.path and os.path.abspath(t.path) == ap), None)

    def _register(self, t, tab):
        if tab is not None and tab in self._tabs:
            raise EngineError(f"tab id {tab!r} is already open")
        while tab is None or tab in self._tabs:
            tab = f"T{next(self._ids)}"
        t.tab = tab
        self._tabs[tab] = t
        try:
            upstream = self._upstream(t)
            self._start(t, *upstream)
            self._record_inputs(t, upstream[0])
        except BaseException:
            self._tabs.pop(tab, None)
            self._stop(t)
            raise
        return tab

    def open_tab(self, path, tab=None):
        open_already = self._by_path(path)
        if open_already is not None:
            return open_already.tab
        kind = file_kind(path)
        path = os.path.abspath(path)
        with open(path, "rb") as fh:
            data = fh.read()
        return self.open_tab_data(kind, data, tab, path=path)

    def open_tab_data(self, kind, data, tab=None, name=None, blobs=None, path=None, revision=0):
        """The worker builds the tab from `data` (never from a file). The blobs the data names are read from
        `blobs` here and sent with the load, once; an edit that names blobs the worker was not sent carries them.
        `revision` is where the tab's revision starts: a tab reopened on other data starts past its old one."""
        d = read_data(kind, data, path)
        if tab is not None and tab in self._tabs:
            raise EngineError(f"tab id {tab!r} is already open")
        if path is None:
            self.by_tab_id = True
        t = _Tab(kind, path, bytes(data), name or d.get("name"))
        t.uid = d.get("uid")
        t.open_name = name or None
        t.lookup = blobs
        t.blobs = fetch_blobs(d, blobs, {}) if blobs is not None else {}
        t.sources = _file_sources(kind, d, path)
        t.revision = revision
        return self._register(t, tab)

    def tab_data(self, tab, blobs=None):
        """The worker returns the bytes, every blob key they name, and the bytes of the blobs this process does
        not hold yet (a Python feature's new stored build); those are kept here and all are put into the sink."""
        t = self._get(tab)
        data, keys, new = self._call(t, "data")
        t.blobs.update(new)
        sink = blobs if blobs is not None else t.lookup
        if sink is None and keys and t.path:
            sink = blobstore.store_for(t.path)
        missing = [k for k in keys if k not in t.blobs]
        if missing:
            raise EngineError(f"tab {tab!r}: the worker named blobs this process does not hold: {missing}")
        put_blobs(sink, {k: t.blobs[k] for k in keys}, tab)
        return data

    def new_tab(self, kind, name=None, tab=None, sources=(), blobs=None):
        """An empty tab; with `blobs`, an edit that names blobs carries them to the worker (as for a tab opened
        by data)."""
        if kind not in KINDS:
            raise EngineError(f"unknown tab kind {kind!r}")
        t = _Tab(kind, None, None, name)
        t.lookup = blobs
        t.sources = [copy.deepcopy(s) for s in sources if isinstance(s, dict)]
        return self._register(t, tab)

    def abort(self, tab, why="cancelled"):
        """End the tab's worker now, from any thread: a call waiting on it raises TabErrored (`why`) instead of
        waiting for a build nobody wants any more. The tab stays errored until `restart` or `close_tab`."""
        t = self._tabs.get(tab)
        if t is None:
            return
        with t.lock:
            if t.error is None:
                t.error = why
        self._stop(t)

    def close_tab(self, tab):
        """Drop the tab and end its worker (killed if it has not finished within STOP_GRACE_S)."""
        t = self._get(tab)
        del self._tabs[tab]
        self.links.forget_tab(tab)
        self._stop(t)

    def tabs(self):
        return [(t.tab, t.kind, str(t.name), t.path) for t in self._tabs.values()]

    # ------------------------------------------------------------------ the contract
    def submit(self, tab, edit) -> Future:
        """Send one edit to the tab's worker; the Future gives the tab's new revision, or raises EngineError
        for an edit the tab refuses and TabErrored if the worker died first."""
        t = self._get(tab)
        for src in links.edit_sources(edit, t.sources) or [self._insert_source(t, edit)]:
            if src is not None and src not in t.sources:
                t.sources.append(copy.deepcopy(src))                 # so its input goes with the edit
        logged = copy.deepcopy(edit)
        blobs = fetch_blobs(edit, t.lookup, t.blobs) if t.lookup is not None else {}
        t.blobs.update(blobs)                                        # a restart sends them with the load
        fut, out, epoch = self._submit(t, "edit", edit, blobs=blobs), Future(), t.epoch

        def done(f):
            try:
                meta = f.result()
            except BrokenProcessPool as e:
                self._died(t, e)
                out.set_exception(TabErrored(t.tab, t.error))
                return
            except BaseException as e:      # noqa: BLE001 -- handed to the caller
                t.sent = None
                out.set_exception(e)
                return
            if t.epoch == epoch:
                with t.lock:
                    t.edits.append(logged)
                t.take_meta(meta)
            out.set_result(meta["revision"])

        fut.add_done_callback(done)
        return out

    def _insert_source(self, t, edit):
        """The source an Assembly's `insert` edit reads: the whole Part Studio tab it names, in the configuration it
        names (I1.8), so the Studio's package goes to the worker with the edit, carrying that configuration. With
        `document` and `version` it is that pinned Version's tab. None for any other edit, or a tab that is no Part
        Studio there (the worker refuses it)."""
        if t.kind != "assembly" or not isinstance(edit, dict) or edit.get("op") != "insert":
            return None
        tab = edit.get("tab")
        src = {"kind": "studio", "tab": tab, "part": None}
        if edit.get("config") and isinstance(edit["config"], str):
            src["config"] = edit["config"]
        document, version = edit.get("document"), edit.get("version")
        if document is not None or version is not None:
            if not (isinstance(tab, str) and isinstance(document, str) and isinstance(version, str)
                    and document != self.document_id):
                return None
            src.update(document=document, version=version)
            ext = self._external(src)
            if ext is None and self.cross is not None:
                try:                    # say why here: the worker is handed nothing and could only say that
                    self.cross._cross_doc(src, "studio")
                except K.KernelError as e:
                    raise EngineError(f"insert: {e}") from e
            return None if ext is None else dict(src, studio_name=ext[1]["name"])
        hit = self._match(src) if isinstance(tab, str) else None
        return None if hit is None else dict(src, studio_name=str(hit.name))

    def submit_edit(self, tab, edit):
        revision = self._watch(self._get(tab), self.submit(tab, edit))
        self.rebuild_dependents(tab)
        return revision

    def outputs(self, tab):
        return self._call(self._get(tab), "outputs")

    def state(self, tab):
        """What a tab list shows of `tab`, from its worker (I3.1, executor `_Tab.state`): {"tab", "kind", "revision",
        "errors", "features"}. The worker rebuilds the tab as `outputs` would but encodes no part and builds no
        mesh."""
        return self._call(self._get(tab), "state")

    def meshes_built(self, tab):
        """How many tessellations the tab's worker has run (`Encoder.meshes_built`): what a test reads to prove a
        call built no mesh."""
        return self._call(self._get(tab), "meshes_built")

    def step_reads(self, tab):
        """How many times the tab's worker process has read a STEP file (`kernel.STEP_READS`): what a test reads to
        prove a build used an Import's stored build (I4.4)."""
        return self._call(self._get(tab), "step_reads")

    def refs(self, tab, picks, base=None):
        """Picks turned into stored references by the tab's worker (contract.Engine.refs). A query: no edit is
        logged, no revision moves and nothing is rebuilt."""
        if base is None:
            return self._call(self._get(tab), "refs", picks)
        return self._call(self._get(tab), "refs", {"picks": picks, "base": base})

    def measure(self, tab, picks):
        """The measurement of a selection, made by the tab's worker (contract.Engine.measure). A query: no edit is
        logged, no revision moves and nothing is rebuilt."""
        return self._call(self._get(tab), "measure", picks)

    def published(self, tab, config=None):
        """What the Part Studio tab `tab` publishes to the tabs that link it, as the worker's `upstream` call gives it
        (the package a Derived of it is built from): {"parts": [lean parts, Context bodies and surfaces left out],
        "sketches": [SketchOut dicts], "connectors": [MateConnectorOut dicts], "aliases", "error", "config_names",
        ...}; None while the tab is errored. With `config` (one of its configuration names, I1.8) the parts, sketches
        and connectors are those of that configuration. A query, cached as the tab's input of other tabs is (card
        I10.2: the browser's Derived dialog lists a source's contents from it)."""
        hit = self._lean(self._get(tab), (), (config,) if config else ())
        if hit is None:
            return None
        pkg = hit[1]
        sub = (pkg.get("configs") or {}).get(config) if config else None
        if sub is None:
            return pkg
        return {**{k: v for k, v in pkg.items() if k != "configs"}, **sub}

    def base_outputs(self, tab, feature, at=None):
        """The model a feature dialog picks against, from the tab's worker (contract.Engine.base_outputs). A query."""
        return self._call(self._get(tab), "base", feature if at is None else {"feature": feature, "at": at})

    def outputs_at(self, tab, index):
        """The Part Studio built from features[:index] by the tab's worker, its stored rollback unmoved
        (contract.Engine.outputs_at). A query: no edit is logged, no revision moves and nothing is rebuilt."""
        return self._call(self._get(tab), "outputs_at", index)

    def hold_blob(self, tab, data):
        """Bytes (an image a Canvas will name) held among the Part Studio's blobs by its worker; the sha256 key
        (contract.Engine.hold_blob). Not an edit: no revision moves, the tab is not dirty."""
        return self._call(self._get(tab), "hold_blob", bytes(data))

    def display(self, tab, known):
        """(StudioDisplay, {mesh key: FSM1 bytes}) of a Part Studio tab, from its worker (contract.Engine.display).
        A query: `known` (mesh keys the caller holds) goes as a sorted list."""
        return self._call(self._get(tab), "display", sorted(known))

    def get_blob(self, tab, key):
        """The bytes under `key` in the tab's blobs, from its worker (contract.Engine.get_blob). A query."""
        return self._call(self._get(tab), "get_blob", key)

    def feature(self, tab, feature):
        """One stored feature and the studio's variables (contract.Engine.feature). A query."""
        return self._call(self._get(tab), "feature", feature)

    def sketch_frame(self, tab, plane, at=None):
        """A sketch plane's frame and the model edges, from the tab's worker (contract.Engine.sketch_frame). A query."""
        return self._call(self._get(tab), "sketch_frame", plane if at is None else {"plane": plane, "at": at})

    def project_edge(self, tab, plane, pick, at=None):
        """One model edge as a sketch entity, from the tab's worker (contract.Engine.project_edge). A query."""
        arg = {"plane": plane, "pick": pick}
        if at is not None:
            arg["at"] = at
        return self._call(self._get(tab), "project_edge", arg)

    def export(self, tab, fmt, parts, options):
        """The tab as it is now, exported by its worker (contract.Engine.export). A query: no edit is logged."""
        return self._call(self._get(tab), "export", {"format": fmt, "parts": None if parts is None else list(parts),
                                                      "options": dict(options or {})})

    def _mate_dialog(self, tab, verb, dialog, arg=None):
        t = self._get(tab)
        if t.kind != "assembly":
            raise EngineError(f"only an Assembly has mates (this tab is a {t.kind})")
        return self._call(t, "mate_dialog", {"verb": verb, "dialog": dialog, "arg": copy.deepcopy(arg)})

    def mate_dialog_open(self, tab, dialog, spec):
        """Open a mate dialog in the tab's worker (contract.Engine.mate_dialog_open). A query: no edit is logged. A
        worker that is restarted loses its mate dialogs."""
        return self._mate_dialog(tab, "open", dialog, spec)

    def mate_dialog_update(self, tab, dialog, changes):
        """Change and preview a mate dialog in the tab's worker (contract.Engine.mate_dialog_update). A query."""
        return self._mate_dialog(tab, "update", dialog, changes)

    def mate_dialog_result(self, tab, dialog):
        """The edit that accepts a mate dialog (contract.Engine.mate_dialog_result). A query."""
        return self._mate_dialog(tab, "result", dialog)

    def mate_dialog_close(self, tab, dialog):
        """Forget a mate dialog in the tab's worker (contract.Engine.mate_dialog_close)."""
        return self._mate_dialog(tab, "close", dialog)

    def _relation_dialog(self, tab, verb, dialog, arg=None):
        t = self._get(tab)
        if t.kind != "assembly":
            raise EngineError(f"only an Assembly has relations (this tab is a {t.kind})")
        return self._call(t, "relation_dialog", {"verb": verb, "dialog": dialog, "arg": copy.deepcopy(arg)})

    def relation_dialog_open(self, tab, dialog, spec):
        """Open a relation dialog in the tab's worker (contract.Engine.relation_dialog_open). A query."""
        return self._relation_dialog(tab, "open", dialog, spec)

    def relation_dialog_update(self, tab, dialog, changes):
        """Change and preview a relation dialog in the tab's worker. A query."""
        return self._relation_dialog(tab, "update", dialog, changes)

    def relation_dialog_result(self, tab, dialog):
        """The edit that accepts a relation dialog (contract.Engine.relation_dialog_result). A query."""
        return self._relation_dialog(tab, "result", dialog)

    def relation_dialog_close(self, tab, dialog):
        """Forget a relation dialog in the tab's worker. A query."""
        return self._relation_dialog(tab, "close", dialog)

    def plan_standard(self, tab, type, picks, params=None):
        """What insert_standard would do with these picks, planned by the tab's worker (contract.Engine.plan_standard).
        A query: no edit is logged, no revision moves and nothing is rebuilt."""
        t = self._get(tab)
        if t.kind != "assembly":
            raise EngineError(f"only an Assembly holds Standard parts (this tab is a {t.kind})")
        return self._call(t, "plan_standard", {"type": type, "picks": copy.deepcopy(picks),
                                               "params": copy.deepcopy(params)})

    def start_feature(self, tab, type, picks, at=None):
        """A new feature seeded from picks (contract.Engine.start_feature). A query."""
        arg = {"type": type, "picks": picks}
        if at is not None:
            arg["at"] = at
        return self._call(self._get(tab), "start_feature", arg)

    def startable(self, tab, picks):
        """Which feature types can start with `picks` (contract.Engine.startable). A query."""
        return self._call(self._get(tab), "startable", picks)

    def submit_preview(self, tab, feature, type, params, at=None):
        """The model with a feature's proposed params, built by the tab's worker (contract.Engine.preview). A query:
        no edit is logged, no revision moves and nothing is rebuilt. Returns (n, Future); see `_queue_preview` for
        how a newer request supersedes one that has not started."""
        t = self._get(tab)
        if t.kind != "studio":
            raise EngineError(f"only a Part Studio has a feature preview (this tab is a {t.kind})")
        src = links.feature_source({"type": type, "params": params})
        if src is not None and src not in t.sources:
            t.sources.append(copy.deepcopy(src))      # a Derived's source goes with its preview, as with its edit
        with t.lock:
            t.previews += 1
            n = t.previews
        arg = {"feature": feature, "type": type, "params": copy.deepcopy(params), "number": n}
        if at is not None:
            arg["at"] = at
        return n, self._submit(t, "preview", arg)

    # ------------------------------------------------------------------ crashes
    def errored(self, tab):
        """Why the tab's worker stopped, or None while it is running."""
        t = self._get(tab)
        try:
            self._check_alive(t)
        except TabErrored:
            pass
        return t.error

    def restart(self, tab):
        """A new worker for the tab, rebuilt from its file bytes and edit log; returns its outputs."""
        t = self._get(tab)
        self._stop(t)
        try:
            upstream = self._upstream(t)
            self._start(t, *upstream)
            self._record_inputs(t, upstream[0])
        except BrokenProcessPool as e:
            self._died(t, e)
            raise TabErrored(t.tab, t.error) from e
        return self.outputs(tab)

    def worker_wait(self, tab):
        """Seconds the tab's last (re)start waited for its worker to be warm (None when not known)."""
        return getattr(self._get(tab).pool, "warm_wait_s", None)

    def pid(self, tab):
        """The tab's worker process id."""
        return self._get(tab).pid

    def run_in_worker(self, tab, fn, *args):
        """fn(*args) in the tab's worker (fn importable by name there; worker.current() is the tab). For
        tests and diagnostics."""
        t = self._get(tab)
        self._check_alive(t)
        upstream, key = self._upstream(t)
        if key != t.sent:                  # fn reads the inputs as they are now, like any other call
            self._wait(t, t.pool.submit(W.call, "meta", None, upstream, key))
            t.sent = key
        return self._wait(t, t.pool.submit(fn, *args))
