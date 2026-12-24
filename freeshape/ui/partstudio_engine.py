"""The Part Studio tab as an engine client (I3.6).

A Part Studio tab keeps its `Document` as the editing model (feature list, undo, save, hidden parts). With
the engine on, the Document no longer rebuilds on the GUI thread: its `rebuild` is replaced by a request to
the process executor (freeshape.engine.ProcessEngine; one worker process per tab). The request is the
difference between the tab's features and the ones the worker already holds, sent as engine edits; the
worker rebuilds, and the parts it returns (BREP + display mesh + element names) become the Document's
`state` and the viewport's meshes. The GUI thread only unpacks the result.

Threads. The engine is called from one thread only (a single-thread pool owned by `StudioEngine`); results
reach the GUI thread through a Qt signal. Edits made while a rebuild runs are coalesced: only the newest
tab content is sent next, and a result that is already out of date is not drawn.

What still runs on the GUI thread, because the engine contract has no output for it yet (I3.7): the cheap
non-solid features (sketch, plane, variable -- the 2D solver and region faces) are re-run against the parts
the engine returned, so the sketcher and the plane list keep working; and feature dialogs still build their
previews with `PartStudioDoc.compute`. Opening a file also builds it once in `PartStudioDoc.load`.
"""
from __future__ import annotations

import copy
import dataclasses
import hashlib
import itertools
import json
import os
import shutil
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor

import numpy as np
from PySide6.QtCore import QCoreApplication, QObject, QTimer, Signal

from .. import blobstore
from .. import docstore
from .. import features as F
from .. import kernel as K
from .. import links
from .. import naming as N
from ..memtrim import release_memory
from ..sources import FolderRegistryResolver
from .. import plugins
from .. import tabkinds as TK
from .. import timing
from ..engine import LinkCycleError, ProcessEngine, TabErrored
from ..engine import process as engine_process
from ..document import PartStudioDoc, config_row
from ..sketch import Sketch

_LETTER = {"face": "F", "edge": "E", "vertex": "V"}
_NO_CONFIGS = {"rows": [], "active": 0}
_EMPTY = {"features": [], "rollback": None, "folders": {}, "overrides": {}, "configs": _NO_CONFIGS,
          "python_builds": {}}
_LIGHT = ("variable", "sketch", "plane", "axis")        # feature types re-run on the GUI thread (see the module doc)
RELEASE_AFTER_S = 0.5      # decoding plus drawing a result this long means a big payload: release_memory() after


# =========================================================================== pure helpers

def _sketch_from_engine(fid, so):
    """A features.SketchResult from the engine's SketchOut: the solved sketch on the plane the engine built it on."""
    pl = so.plane
    plane = K.Plane(np.array(pl["origin"], float), np.array(pl["xdir"], float), np.array(pl["normal"], float))
    return F.sketch_result(fid, plane, Sketch.from_dict(so.sketch))


def snapshot(doc):
    """What the engine needs of a Part Studio: its features and rollback bar, folders and part colours / names,
    its configurations, and its stored builds, copied; "blobs" holds the bytes of the blobs those builds name
    that the Document can read ({key: bytes}, read here on the GUI thread)."""
    return {"features": copy.deepcopy(doc.features), "rollback": doc.rollback, "name": doc.name,
            "folders": copy.deepcopy(doc.folders), "overrides": copy.deepcopy(doc.part_overrides),
            "configs": copy.deepcopy(doc.configs), "python_builds": copy.deepcopy(doc.python_builds),
            "blobs": _build_blobs(doc)}


def _build_blobs(doc):
    """{key: bytes} of the BREP and name-map blobs that the Document's stored builds name (a Python feature's or
    a Derived feature's `parts`, a plugin feature's `breps`) and its Context features' captures; one it cannot read is left out (its feature is then
    red in the worker, as it would be here)."""
    out = {}
    for entry in doc.python_builds.values():
        if not isinstance(entry, dict):
            continue
        keys = [r.get(k) for r in entry.get("parts") or () if isinstance(r, dict) for k in ("brep", "names")]
        for key in keys + list(entry.get("breps") or ()):
            if isinstance(key, str) and key not in out:
                try:
                    out[key] = doc._blob_get(key)
                except (blobstore.BlobError, ValueError, TypeError):
                    pass
    for f in doc.features:                  # the image of each Canvas (I12.3): the worker builds the canvas from it
        key = (doc._file_feature(f).get("params") or {}).get("blob") if f.get("type") == "canvas" else None
        if isinstance(key, str) and key not in out:
            try:
                out[key] = doc._blob_get(key)
            except (blobstore.BlobError, ValueError, TypeError):
                pass
    for key, data in doc._context_blobs().items():      # the captures of its Context features: the worker has no other way to read them
        out.setdefault(key, data)
    for key, data in doc.import_build_blobs().items():  # what its imports build from: a stored build, else the STEP file (#64)
        out.setdefault(key, data)
    return out


def side(doc):
    """The part of `snapshot` that a change can alter without a rebuild (folders, part names and colours),
    as comparable text: the window sends the engine a change of it."""
    return json.dumps([doc.folders, doc.part_overrides], sort_keys=True, default=str)


def _bare(f):
    return {k: v for k, v in f.items() if k != "folder"}


def plan_edits(have, want):
    """The engine edits that turn a tab holding `have` into one holding `want` (both {"features": [...],
    "rollback": n | None, "folders": {...}, "overrides": {...}, "configs": {...}, "python_builds": {...}}): set
    the stored builds that differ, first, so a feature added next can show its own; delete what is gone, replace
    what changed, add what is new or moved, put the features into the folders `want` has, give parts their names
    and colours, set the configuration table and the active configuration, then put the rollback bar where `want`
    has it. A feature's folder is not a change of the feature: moving one between folders rebuilds nothing."""
    cur = [dict(f) for f in have["features"]]        # what the engine holds, with each feature's folder
    want_ids = {f["id"] for f in want["features"]}
    edits, structure = _plan_builds(have, want), False
    gone = [f["id"] for f in cur if f["id"] not in want_ids]
    if gone:
        edits.append({"op": "delete_features", "ids": gone})
        cur = [f for f in cur if f["id"] in want_ids]
        structure = True
    for i, f in enumerate(want["features"]):
        if i < len(cur) and cur[i]["id"] == f["id"]:
            if _bare(cur[i]) != _bare(f):
                g = copy.deepcopy(_bare(f))
                if cur[i].get("folder"):
                    g["folder"] = cur[i]["folder"]
                edits.append({"op": "replace_feature", "feature": copy.deepcopy(g)})
                cur[i] = g
            continue
        if any(c["id"] == f["id"] for c in cur):                   # moved: out and back in at its new place
            edits.append({"op": "delete_features", "ids": [f["id"]]})
            cur = [c for c in cur if c["id"] != f["id"]]
        edits.append({"op": "add_feature", "feature": copy.deepcopy(_bare(f)), "index": i})
        cur.insert(i, _bare(f))
        structure = True
    edits += _plan_folders(have, want, cur)
    edits += _plan_overrides(have, want)
    edits += _plan_configs(have, want)
    if want["rollback"] != have["rollback"] or (structure and have["rollback"] is not None):
        edits.append({"op": "set_rollback", "index": want["rollback"]})
    return edits


def _plan_folders(have, want, cur):
    """Folder edits for a tab whose features are `cur` (each carrying the folder the engine has it in)."""
    folders = want.get("folders") or {}
    in_want = {f["id"]: f["folder"] for f in want["features"] if f.get("folder") in folders}
    in_cur = {f["id"]: f["folder"] for f in cur if f.get("folder")}
    edits = []
    for fo in sorted(set(in_cur.values())):                       # a folder whose members changed starts again
        if {i for i, v in in_cur.items() if v == fo} != {i for i, v in in_want.items() if v == fo}:
            edits.append({"op": "ungroup_folder", "folder": fo})
            in_cur = {i: v for i, v in in_cur.items() if v != fo}
    held = set(in_cur.values())
    old = have.get("folders") or {}
    for fo, info in folders.items():
        ids = [f["id"] for f in want["features"] if in_want.get(f["id"]) == fo]
        if not ids:
            continue
        if fo not in held:
            edits.append({"op": "make_folder", "ids": ids, "name": info["name"], "folder": fo})
            if not info.get("open", True):
                edits.append({"op": "set_folder_open", "folder": fo, "value": False})
            continue
        if old.get(fo, {}).get("name") != info["name"]:
            edits.append({"op": "rename_folder", "folder": fo, "name": info["name"]})
        if old.get(fo, {}).get("open", True) != info.get("open", True):
            edits.append({"op": "set_folder_open", "folder": fo, "value": info.get("open", True)})
    return edits


def _plan_configs(have, want):
    """set_configs when the configuration table changed, else set_active_config when only the active row did."""
    old, new = have.get("configs") or _NO_CONFIGS, want.get("configs") or _NO_CONFIGS
    rows = new.get("rows") or []
    active = min(max(int(new.get("active", 0)), 0), len(rows) - 1) if rows else 0     # as config_row reads it
    if (old.get("rows") or []) != rows:
        return [{"op": "set_configs", "rows": copy.deepcopy(rows), "active": active}]
    if rows and int(old.get("active", 0)) != active:
        return [{"op": "set_active_config", "config": active}]
    return []


def _plan_builds(have, want):
    """set_stored_build edits for the stored builds that differ (None: the entry is gone)."""
    old, new = have.get("python_builds") or {}, want.get("python_builds") or {}
    return [{"op": "set_stored_build", "feature": fid, "build": copy.deepcopy(new.get(fid))}
            for fid in sorted(set(old) | set(new)) if old.get(fid) != new.get(fid)]


def _plan_overrides(have, want):
    """set_part_override edits for the part names and colours that differ (None: the override is gone)."""
    old, new = have.get("overrides") or {}, want.get("overrides") or {}
    edits = []
    for pid in sorted(set(old) | set(new)):
        kw = {}
        for k in ("name", "color"):
            a, b = old.get(pid, {}).get(k), new.get(pid, {}).get(k)
            if (list(a) if k == "color" and a is not None else a) != (list(b) if k == "color" and b is not None else b):
                kw[k] = list(b) if k == "color" and b is not None else b
        if kw:
            edits.append({"op": "set_part_override", "part": pid, **kw})
    return edits


def kernel_mesh(m, nfaces):
    """A K.Mesh from the engine's MeshOut: its triangles are grouped by face, so each face's range is a count."""
    tf = np.asarray(m.tri_face, np.int32) - 1
    ranges = [tuple(r) for r in getattr(m, "face_ranges", None) or ()]      # the engine's own ranges
    if len(ranges) != nfaces:                                              # an older mesh: count them
        counts = np.bincount(tf, minlength=nfaces) if len(tf) else np.zeros(nfaces, np.int64)
        ends = np.cumsum(counts)
        ranges = list(zip((ends - counts).tolist(), ends.tolist()))
    return K.Mesh(np.asarray(m.verts, np.float32), np.asarray(m.normals, np.float32),
                  np.asarray(m.tris, np.uint32), tf, ranges, [np.asarray(p, np.float32) for p in m.edge_polys],
                  np.asarray(m.vertices, np.float32))


def element_name(state, pid, kind, index):
    """The element name of the `index`-th (1-based, MapShapes order) face / edge / vertex of part `pid`, from
    the element-name map the engine returned for it (None: no map, or that element has no name)."""
    return ((getattr(state, "engine_names", None) or {}).get(pid) or {}).get(kind, {}).get(index)


def element_index(state, pid, kind, name):
    """The 1-based index of the element called `name` in part `pid` (None: no such name)."""
    for i, n in ((getattr(state, "engine_names", None) or {}).get(pid) or {}).get(kind, {}).items():
        if n == name:
            return i
    return None


def mesh_hash(m):
    """A content hash of a displayed mesh (K.Mesh or MeshOut), to tell whether the picture changed."""
    import hashlib
    h = hashlib.sha256()
    for a in (m.verts, m.tris):
        h.update(np.ascontiguousarray(a).tobytes())
    return h.hexdigest()


# =========================================================================== per-tab record

def _blank(doc):
    """A new, empty Part Studio of no Document and no file -- the window's placeholder tab: its engine tab would
    hold nothing, so it is opened at the first edit. Taking a worker for it at once made the next Document opened
    wait for a cold one (#52)."""
    return (getattr(doc, "tab_id", None) is None and not getattr(doc, "path", None)
            and not getattr(doc, "features", None) and not getattr(doc, "read_only_version", None))


class _Rec:
    def __init__(self, doc, kind="studio"):
        self.doc = doc
        self.kind = kind             # "studio" | "variables" | "assembly" | "drawing" (the last three: see LiveTabs)
        self.want_tab = None         # the engine tab id to ask for: the manifest tab id of a Document tab
        self.sig = None              # assembly / drawing: the links its engine copy was opened with
        self.tab = None              # engine tab id (engine thread only)
        self.side = None             # side(doc) as last sent: a change of it is a request
        self.have = _EMPTY           # what the engine tab holds (engine thread only)
        self.cache = {}              # part hash -> (shape, K.Mesh) (engine thread only)
        self.blobs = docstore.HeldBlobs({})     # studio: its engine tab's blob lookup (engine thread only)
        self.want = None             # newest snapshot, not yet sent
        self.dirty = False
        self.busy = False
        self.alive = True
        self.shown = {}              # part id -> engine hash of the part on screen
        self.meshes = {}             # part id -> hash of the mesh on screen
        self.revision = None
        self.cancelled = False       # `StudioEngine.cancel`: the running build was stopped on purpose


class Cancelled(Exception):
    """A build stopped by `StudioEngine.cancel`: not a failure of the engine."""


class _Result:
    def __init__(self, snap, out, parts):
        self.snap, self.errors, self.variables, self.revision = snap, dict(out.errors), dict(out.variables), out.revision
        self.parts = parts           # [(PartOut, shape, K.Mesh)]
        self.context = []            # the same for the Context bodies (reference parts, shown but never the studio's)
        self.connectors = list(getattr(out, "connectors", []))     # [MateConnectorOut]
        self.planes = dict(getattr(out, "planes", None) or {})     # plane feature id -> Plane.to_dict()
        self.axes = dict(getattr(out, "axes", None) or {})         # axis feature id -> {"o", "d", "span"}
        self.canvases = list(getattr(out, "canvases", None) or [])  # [CanvasOut] (I12.1), for the 3D view (I12.3)
        self.sketches = {sk.id: sk for sk in getattr(out, "sketches", None) or ()}   # sketch feature id -> SketchOut
        self.error_refs = dict(getattr(out, "error_refs", None) or {})   # failed feature id -> refs to where
        self.rebuilt = []            # tab ids the engine rebuilt because this tab's output changed (Link graph)
        self.extra = []              # [(rec, _Result)] for the Part Studios among them
        self.copies = None           # saved copies of plugin features from the worker (StudioEngine._plugin_copies)


# =========================================================================== the client

class StudioEngine(QObject):
    """Owns one ProcessEngine (created on first use, on the engine thread) and the engine tabs of the window's
    Part Studio tabs."""

    _finished = Signal(object, object)

    def __init__(self, window, spares=1):
        super().__init__(window)
        self.window = window
        self.spares = spares
        self._engine = None
        self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="studio-engine")
        self._recs = {}
        self.broken = None           # why the engine could not be used, once it could not
        self._closed = False
        self._finished.connect(self._on_finished)
        self.live = LiveTabs(self)   # Variable Studio / Assembly / Drawing tabs and the Link graph (I3.8)
        self.fail_hooks = []         # called with the reason when the engine fails, before tabs rebuild here

    # ------------------------------------------------------------------ tabs
    def attach(self, doc):
        """Make this Part Studio an engine client: its rebuilds go to the engine from now on. Any other tab kind
        goes to `LiveTabs`."""
        if getattr(doc, "kind", "studio") != "studio":
            return self.live.attach(doc)
        if self._closed or self.broken or id(doc) in self._recs or getattr(doc, "read_only_version", None):
            return                   # (a read-only version has its own links: its tabs rebuild in the window)
        self.live.attach_upstream(doc)
        rec = self._recs[id(doc)] = _Rec(doc)
        rec.want_tab = self.live.tab_id(doc)
        timing.mark(f"engine: Part Studio {getattr(doc, 'name', '')!r} attached")
        doc.rebuild = lambda rec=rec: self._rebuild(rec)
        doc.listeners.append(lambda rec=rec: self._side_changed(rec))
        if _blank(doc):             # nothing to build: it takes a worker at its first edit (#52)
            rec.side = side(doc)
            self.prewarm()
        else:
            self._request(rec)

    def attached(self, doc):
        return id(doc) in self._recs

    def prune(self):
        """Close the engine tab of every Part Studio the window no longer has."""
        open_docs = {id(d) for d in self.window.docs.values()}
        for key in [k for k, r in self._recs.items() if k not in open_docs]:
            self._drop(self._recs.pop(key))

    def _drop(self, rec):
        rec.alive = False
        rec.doc.__dict__.pop("rebuild", None)
        self.live.forget(rec.doc)
        self._pool.submit(self._close_tab, rec)

    def _close_tab(self, rec):
        if self._engine is not None and rec.tab is not None:
            try:
                self._engine.close_tab(rec.tab)
            except Exception:       # noqa: BLE001 -- already gone
                pass
            timing.mark(f"engine: tab {rec.tab} closed (its worker ended)")
            rec.tab = None

    # ------------------------------------------------------------------ requests
    def _rebuild(self, rec):
        """Replaces PartStudioDoc.rebuild: ask the engine; the Document's lists redraw now, its parts when they arrive."""
        self._request(rec)
        rec.doc.notify()

    def _side_changed(self, rec):
        """Folders or part colours changed without a rebuild: the engine's copy needs the same edit."""
        if rec.alive and not self._closed and rec.side != side(rec.doc):
            self._request(rec)

    def _request(self, rec):
        if rec.kind == "studio":
            rec.side = side(rec.doc)
        rec.want, rec.dirty = (snapshot(rec.doc) if rec.kind == "studio" else self.live.snapshot(rec)), True
        self._pump(rec)

    def _pump(self, rec):
        if rec.busy or not rec.dirty or not rec.alive or self._closed:
            return
        rec.busy, rec.dirty = True, False
        fut = self._pool.submit(self._job, rec, rec.want)
        fut.add_done_callback(lambda f, rec=rec: self._finished.emit(rec, f))

    def idle(self):
        return not any(r.busy or r.dirty for r in self._recs.values())

    def cancel(self, doc):
        """Stop the build running for `doc` now: its worker is ended rather than waited for, and the tab is
        built again from scratch on its next request. False when nothing is running for it."""
        rec = self._recs.get(id(doc))
        if rec is None or not rec.busy:
            return False
        tab = rec.tab
        if self._engine is None or tab is None:     # still opening: its result is simply superseded
            return False
        rec.cancelled = True
        self._engine.abort(tab)
        return True

    def wait(self, doc, cancelled=lambda: False, tick=None, poll=0.02):
        """Run the Qt event loop until `doc`'s build is back, so the window stays live meanwhile. `tick(seconds)`
        is called as it goes (a progress line); once `cancelled()` is true the build is stopped (`cancel`) and
        False is returned. True also when the engine fails or the tab goes: the caller then reads `broken`."""
        rec = self._recs.get(id(doc))
        t0 = time.monotonic()
        while rec is not None and rec.alive and not self._closed and not self.broken and (rec.busy or rec.dirty):
            if cancelled():
                self.cancel(doc)
                return False
            QCoreApplication.processEvents()
            time.sleep(poll)
            if tick is not None:
                tick(time.monotonic() - t0)
        QCoreApplication.processEvents()
        return True

    def settle(self, timeout=120.0):
        """Run the Qt event loop until every request has come back; False if `timeout` s pass first."""
        end = time.monotonic() + timeout
        while not self.idle():
            if time.monotonic() > end:
                return False
            QCoreApplication.processEvents()
            time.sleep(0.005)
        QCoreApplication.processEvents()
        return True

    def prewarm(self):
        """Start the warm spare worker in the background, if there is none, so the next tab opened does not wait
        for a Python start plus `import OCP` (seconds on Windows, #52). It runs on the engine thread ahead of any
        later tab, which then takes that spare even before it is warm, instead of starting another. Off with
        FREESHAPE_PREWARM=0. Returns the Future, or None when off."""
        if self._closed or self.broken or self.spares < 1 or os.environ.get("FREESHAPE_PREWARM") == "0":
            return None
        return self._pool.submit(self._prewarm)

    def _prewarm(self):
        if self._closed:
            return
        timing.mark("engine: prewarming a worker")
        try:
            engine_process.SPARES.fill(self._get_engine()._ctx, self.spares)
        except Exception as e:      # noqa: BLE001 -- the next tab starts its own worker and reports the failure
            timing.mark(f"engine: prewarm failed: {e}")

    # ------------------------------------------------------------------ the engine thread
    def _get_engine(self):
        if self._engine is None:
            self._engine = ProcessEngine(spares=self.spares, placed=True)   # placed copies come once (PartOut.loc)
        return self._engine

    def _job(self, rec, snap):
        eng = self._get_engine()
        if rec.kind != "studio":
            return self.live.job(eng, rec, snap)
        rebuilt = []
        for attempt in (0, 1):
            try:
                if rec.tab is None:
                    refs = links.tab_sources("studio", snap)
                    rec.tab = self.live.open_new(eng, "studio", rec, str(snap["name"]), refs, blobs=rec.blobs)
                    rec.have = _EMPTY
                for key, data in snap["blobs"].items():  # put under the hash of their bytes: wrong bytes name nothing
                    if not rec.blobs.has(key):
                        rec.blobs.put(data)
                for edit in plan_edits(rec.have, snap):
                    self.live.submit(eng, rec.tab, edit, rebuilt)
                rec.have = snap
                out = eng.outputs(rec.tab)
                timing.mark(f"engine: rebuild of {rec.tab} back from the worker")
                break
            except TabErrored:
                if rec.cancelled:   # stopped on purpose: drop the worker, never build the same thing again
                    try:
                        eng.close_tab(rec.tab)
                    except Exception:   # noqa: BLE001
                        pass
                    rec.tab, rec.have = None, _EMPTY
                    raise Cancelled() from None
                if attempt:
                    raise
                try:                # the worker died: start the tab again from what the window holds
                    eng.close_tab(rec.tab)
                except Exception:   # noqa: BLE001
                    pass
                rec.tab = None
        t0 = time.perf_counter()
        res = self._decode(rec, snap, out)
        res.decode_s = time.perf_counter() - t0
        res.rebuilt, res.extra = rebuilt, self.live.collect(eng, rec, rebuilt)
        return res

    def _decode(self, rec, snap, out):
        """The parts of a StudioOutputs as shapes and meshes (a part that did not change is not decoded again)."""
        parts, ctx, cache = [], [], {}
        for into, outs in ((parts, out.parts), (ctx, getattr(out, "context", None) or ())):
            for p in outs:
                hit = rec.cache.get(p.hash) or cache.get(p.hash)
                if hit is None and getattr(p, "loc", None) is not None:
                    # a placed part: its geometry (shared by every copy) is read once, then moved into place
                    key = "base:" + p.base
                    base = rec.cache.get(key) or cache.get(key)
                    if base is None:
                        shape = K.shape_from_brep(p.brep)
                        base = (shape, kernel_mesh(p.mesh, len(K.faces(shape))) if p.mesh is not None else None)
                    cache[key] = base
                    hit = (K.located(base[0], p.loc), K.moved_mesh(base[1], p.loc) if base[1] is not None else None)
                if hit is None:
                    shape = K.shape_from_brep(p.brep)
                    hit = (shape, kernel_mesh(p.mesh, len(K.faces(shape))) if p.mesh is not None else None)
                cache[p.hash] = hit
                into.append((p, hit[0], hit[1]))
        rec.cache = cache
        res = _Result(snap, out, parts)
        res.context = ctx
        res.copies = self._plugin_copies(rec, snap)
        if res.copies and res.copies[0]:    # the worker holds the copies it made: the window's taking them is no change
            rec.have = dict(rec.have, python_builds=dict(rec.have.get("python_builds") or {}, **res.copies[0]))
        return res

    def _plugin_copies(self, rec, snap):
        """({feature id: entry}, {blob key: bytes}) of the saved copies of the tab's plugin features, and the stored
        builds of its imports that the window does not hold for the file as it is now (#64), as the worker that
        built them writes them into its tab data; None when there is nothing to fetch. The window's Document keeps
        them for its next save (PartStudioDoc.take_plugin_copies)."""
        fids = {f["id"] for f in snap["features"] if plugins.is_plugin_type(f.get("type"))}
        held_builds = snap.get("python_builds") or {}
        fids |= {f["id"] for f in snap["features"] if f.get("type") == "import" and not f.get("suppressed")
                 and (f.get("params") or {}).get("blob") and not F.stored_import_build(
                     f, held_builds.get(f["id"]), lambda _k: True)}
        if not fids or self._engine is None or rec.tab is None:
            return None
        held = docstore.HeldBlobs({})
        try:
            builds = json.loads(self._engine.tab_data(rec.tab, blobs=held)).get("python_builds") or {}
        except Exception:           # noqa: BLE001 -- the window keeps the copies it has; the next build tries again
            return None
        entries = {fid: e for fid, e in builds.items()
                   if fid in fids and (plugins.is_copy(e) or F.is_import_build(e))}
        keys = [k for e in entries.values() for k in (e["breps"] if plugins.is_copy(e) else e["bases"])]
        return entries, {k: held.held[k] for k in keys if k in held.held}

    def reload_plugins(self):
        """The window loaded the plugins folder again: each Part Studio's worker starts again (it replays the
        tab's edits and loads the folder as it rebuilds), so plugin features rebuild with the new code."""
        def restart():
            for rec in list(self._recs.values()):
                if rec.kind == "studio" and rec.alive and rec.tab is not None and self._engine is not None:
                    try:
                        self._engine.restart(rec.tab)
                    except TabErrored:      # its next request opens it again from the window's copy
                        pass
        if not self._closed and self._recs:
            self._pool.submit(restart)
            for rec in list(self._recs.values()):
                if rec.kind == "studio":
                    self._request(rec)

    def in_engine(self, doc, fn):
        """fn(engine, tab id) on the engine thread; its result. For tests and diagnostics."""
        rec = self._recs[id(doc)]
        return self._pool.submit(lambda: fn(self._get_engine(), rec.tab)).result()

    # ------------------------------------------------------------------ back on the GUI thread
    def _on_finished(self, rec, fut):
        rec.busy = False
        try:
            res = fut.result()
        except Cancelled:               # the Document as it is now goes to a new worker
            rec.cancelled = False
            if rec.alive and not self._closed:
                self._request(rec)
            return
        except BaseException as e:      # noqa: BLE001 -- the engine failed: the tab goes back to rebuilding here
            if rec.kind != "studio":    # only this tab's engine copy is lost: it refreshes on every change instead
                self.live.mirror_failed(rec, e)
                return
            self._failed(rec, e)
            return
        applied = []
        if rec.kind == "studio" and rec.alive and not rec.dirty:   # else a newer request is on its way: skip drawing
            t0 = time.perf_counter()
            applied.append(self.live.apply(rec, res))
            timing.mark(f"open: parts drawn ({len(res.parts)} parts)")
            if getattr(res, "decode_s", 0.0) + time.perf_counter() - t0 >= RELEASE_AFTER_S:
                QTimer.singleShot(0, self._release_memory)     # once `res` (the payload's bytes) has gone
        self.live.finished(rec, res, applied)
        self._pump(rec)
        self.prune()

    @staticmethod
    def _release_memory():
        """A big payload has been drawn: hand what decoding it freed back to the OS (memtrim)."""
        t0 = time.perf_counter()
        release_memory()
        timing.mark(f"window: released freed memory in {1e3 * (time.perf_counter() - t0):.1f} ms")

    def _failed(self, rec, exc):
        self.broken = f"{type(exc).__name__}: {exc}"
        for hook in list(self.fail_hooks):    # e.g. an import being waited on takes itself out first (see wait)
            hook(self.broken)
        msg = f"The engine failed ({self.broken}); this Part Studio now rebuilds in the window"
        recs, self._recs = list(self._recs.values()), {}
        for r in recs:
            self._drop(r)
        self.window.status.showMessage(msg)
        for r in recs:
            if r.kind == "studio":
                r.doc.rebuild()
        self.live.refresh_consumers([], [], force=True)

    def _apply(self, rec, res):
        doc = rec.doc
        st = F.ModelState()
        shown = [(p, shape, mesh, False) for p, shape, mesh in res.parts]
        shown += [(p, shape, mesh, True) for p, shape, mesh in res.context]     # Context bodies: reference parts
        for p, shape, mesh, ref in shown:
            fc = {i - 1: tuple(c) for i, c in p.face_colors.items()} if p.face_colors else None
            st.parts[p.id] = F.Part(p.id, p.name, shape, tuple(p.color), fc, ref)
            names = {(_LETTER[k], i): n for k, d in p.names.items() for i, n in d.items()}
            if names:
                st.set_named(p.id, N.NamedShape(shape, names))
        st.engine_names = {p.id: p.names for p, *_ in shown}      # the engine's name maps, for picking
        st.connectors = {c.id: dict({"name": c.name, "part": c.part or None, "frame": c.frame},
                                    **({"sketch": c.sketch} if getattr(c, "sketch", "") else {}))
                         for c in res.connectors}
        st.vars = dict(res.variables)
        n = len(res.snap["features"]) if res.snap["rollback"] is None else min(res.snap["rollback"],
                                                                                 len(res.snap["features"]))
        row = config_row(res.snap.get("configs"))        # the variables the engine built with, not the raw ones
        # Planes, axes and sketches come from the engine, which built each one against the model as it was at that
        # feature. Re-running them here would resolve their faces and edges in the finished parts, where a later
        # feature may have changed (and so renamed) the face: the plane, axis or sketch would then silently vanish
        # (a sketch on a face that was later chamfered could not be shown or highlighted).
        planes, axes = getattr(res, "planes", None) or {}, getattr(res, "axes", None) or {}
        sketches = getattr(res, "sketches", None) or {}
        for f in res.snap["features"][:n]:
            f = PartStudioDoc._configured(f, row)
            if f["type"] in _LIGHT and not f.get("suppressed"):
                if f["type"] == "plane" and f["id"] in planes:
                    st.planes[f["id"]] = K.Plane.from_dict(planes[f["id"]])
                    continue
                if f["type"] == "axis" and f["id"] in axes:
                    ax = axes[f["id"]]
                    st.axes[f["id"]] = {"o": [float(x) for x in ax["o"]], "d": [float(x) for x in ax["d"]],
                                        "span": None if ax.get("span") is None else [float(x) for x in ax["span"]]}
                    continue
                if f["type"] == "sketch" and f["id"] in sketches:
                    try:
                        st.sketches[f["id"]] = _sketch_from_engine(f["id"], sketches[f["id"]])
                        continue
                    except Exception:   # noqa: BLE001 -- fall back to running it here
                        pass
                try:
                    F.RUNNERS[f["type"]](st, F.prepare(f, st))
                except Exception:       # noqa: BLE001 -- the engine's `errors` already say why it failed
                    pass
        st.canvases = {c.id: {k: v for k, v in dataclasses.asdict(c).items() if k != "hidden"}
                       for c in getattr(res, "canvases", ())}
        doc.state = st
        doc.errors = dict(res.errors)
        doc.error_refs = dict(getattr(res, "error_refs", None) or {})
        if res.copies:
            doc.take_plugin_copies(*res.copies)
        doc._apply_overrides(st)
        rec.shown = {p.id: p.hash for p, *_ in res.parts}
        rec.meshes = {}
        if any(mesh is not None for _p, _s, mesh, _r in shown):    # room for them all before the first goes in
            self.window.viewport.fit_mesh_cache(len(shown))
        for p, shape, mesh, _ref in shown:
            if mesh is not None:
                self.window.viewport.seed_mesh(shape, mesh)
                rec.meshes[p.id] = mesh_hash(mesh)
        rec.revision = res.revision
        doc.notify()


    # ------------------------------------------------------------------ what is displayed
    def displayed(self, doc):
        """{part id: hash of its mesh} as last drawn for this tab (empty before the first result)."""
        return dict(self._recs[id(doc)].meshes)

    def displayed_parts(self, doc):
        """{part id: engine hash (of the part's BREP)} as last drawn for this tab."""
        return dict(self._recs[id(doc)].shown)

    # ------------------------------------------------------------------ end
    def shutdown(self):
        """End every engine tab and worker (and the warm spare); returns when they are gone. Safe to repeat."""
        if self._closed:
            return
        self._closed = True
        for rec in self._recs.values():
            rec.alive = False
            rec.doc.__dict__.pop("rebuild", None)
        self._recs.clear()

        def close():
            if self._engine is not None:
                self._engine.close()
            engine_process.SPARES.clear()

        self._pool.submit(close).result()
        self._pool.shutdown(wait=True)
        self.live.cleanup()


# =========================================================================== I3.8: the other tab kinds, and live updates

def plan_rows(have, want):
    """The Variable Studio edits that turn a tab holding rows `have` into one holding `want`: drop surplus rows
    from the end, rewrite the rows that differ, add the missing ones."""
    cur, edits = list(have), []
    while len(cur) > len(want):
        edits.append({"op": "remove_row", "index": len(cur) - 1})
        cur.pop()
    for i, row in enumerate(want):
        if i >= len(cur):
            edits.append({"op": "add_row", "name": row.get("name", ""), "expression": row.get("expression", "")})
        elif cur[i] != row:
            e = {"op": "set_row", "index": i}
            for k in ("name", "expression"):
                if cur[i].get(k) != row.get(k):
                    e[k] = row.get(k, "")
            edits.append(e)
    return edits


def geometry_hash(shape):
    """A hash of what a shape looks like -- solid count, volume, bounding box, to 1e-4, and for each surface
    body its face count and area -- for shapes that are built again on each side (a Drawing's model is a
    compound made where it is drawn), so that their BREP text cannot be compared."""
    lo, hi = K.bbox(shape)
    key = [len(K.solids(shape)), round(float(K.volume(shape)), 4)] + [round(float(x), 4) for x in (*lo, *hi)]
    loose = [b for b in K.bodies(shape) if K.is_surface(b)]
    if loose:       # no volume to tell them apart; a solid-only shape keeps its old key
        key += [len(K.faces(b)) for b in loose] + [round(float(K.mass_props(b)["area"]), 4) for b in loose]
    return hashlib.sha256(repr(key).encode()).hexdigest()


class _Done:
    """The result of a job on a Variable Studio, Assembly or Drawing tab."""

    def __init__(self, rebuilt, extra):
        self.rebuilt, self.extra = rebuilt, extra

class LiveTabs:
    """What `StudioEngine` adds in I3.8, so that the window's tabs are one Link graph.

    Every tab of an open Document -- Part Studio, Variable Studio, Assembly, Drawing -- has an engine tab named
    by its manifest tab id, which is also what the links inside the Document name. A Variable Studio is edited
    with row edits; an Assembly or Drawing is opened in the engine from a copy of the window's document and
    opened again when its links change (the engine only needs them: the window keeps the placements and mates).
    An edit to any tab goes to the engine, which rebuilds the tabs that consume it (`rebuild_dependents`, once
    each, upstream first); the job returns their ids, and `finished` then draws the Part Studios among them and
    refreshes the Assemblies and Drawings -- no tab switch needed. An Assembly or Drawing that is not a tab of
    a Document (a loose file) has no engine copy: it refreshes whenever a Part Studio's parts change.

    The engine thread runs `job`, `open_new`, `submit` and `collect`; everything else runs on the GUI thread."""

    def __init__(self, engine):
        self.engine = engine
        self._tmp = None
        self._files = itertools.count(1)
        self._ids = itertools.count(1)
        self._attaching = set()
        self._hashes = {}                    # id(shape) -> (shape, sha256 of its BREP text)
        self.cycle = None                    # the last LinkCycleError message, if an edit made one

    # ------------------------------------------------------------------ ids and links (GUI thread)
    def tab_id(self, doc):
        """The manifest tab id of a document that is a tab of the open Document, else None."""
        tab = self.engine.window._folder_tab(doc)
        return tab.id if tab is not None else None

    @staticmethod
    def sources(doc):
        """The link sources a tab consumes."""
        return links.tab_sources(getattr(doc, "kind", None), doc)

    def source_tabs(self, doc):
        out = []
        for s in self.sources(doc):
            if isinstance(s, dict) and s.get("tab") and not s.get("document") and not s.get("version") \
                    and s["tab"] not in out:
                out.append(s["tab"])
        return out

    def attach_upstream(self, doc):
        """Make the tabs `doc` consumes engine tabs first, so that they are open in the engine before it is."""
        w = self.engine.window
        if w.folder is None or id(doc) in self._attaching:
            return
        self._attaching.add(id(doc))
        try:
            for tid in self.source_tabs(doc):
                tab = w.folder.tab(tid)
                if tab is not None and tab.doc is not None and tab.doc is not doc:
                    self.engine.attach(tab.doc)
        finally:
            self._attaching.discard(id(doc))

    def attach(self, doc):
        """A Variable Studio, Assembly or Drawing tab of the open Document joins the engine."""
        eng = self.engine
        tid = self.tab_id(doc)
        if eng._closed or eng.broken or id(doc) in eng._recs or tid is None or getattr(doc, "read_only_version", None):
            return
        self.attach_upstream(doc)
        rec = eng._recs[id(doc)] = _Rec(doc, doc.kind)
        rec.want_tab = tid
        doc.listeners.append(lambda d=doc: self.changed(d))
        eng._request(rec)

    def changed(self, doc):
        """The window's document changed: send the engine what it needs of it."""
        eng = self.engine
        rec = eng._recs.get(id(doc))
        if rec is None or not rec.alive or eng._closed:
            return
        if rec.kind != "variables" and self.signature(rec) == (rec.want or {}).get("sig"):
            return                           # the links did not change: the engine copy is as good as it was
        eng._request(rec)

    def snapshot(self, rec):
        doc = rec.doc
        if rec.kind == "variables":
            return {"rows": [dict(r) for r in doc.rows], "name": doc.name}
        sig = self.signature(rec)
        snap = {"sig": sig, "name": doc.name}
        if sig != rec.sig or rec.tab is None:
            snap["json"] = doc.to_json(embed=False)
            if rec.kind == "assembly":      # the blobs that JSON names (its STEP files), read here on the GUI thread
                held = docstore.HeldBlobs({})
                doc.write_blobs(store=held, embed=False)
                snap["blobs"] = held.held
        return snap

    @staticmethod
    def signature(rec):
        doc = rec.doc
        if rec.kind == "assembly":
            return json.dumps([[i["id"], i["source"]] for i in doc.instances], sort_keys=True, default=str)
        return json.dumps(doc.source, sort_keys=True, default=str)

    def reset(self, old_docs):
        """The files under every tab changed at once (Workspace switch, merge): close the engine tabs of the old
        documents now, so that the new ones open under the same ids on a clean Link graph."""
        eng = self.engine
        for d in old_docs:
            rec = eng._recs.pop(id(d), None)
            if rec is not None:
                eng._drop(rec)

    # ------------------------------------------------------------------ the engine thread
    def bind_document(self, eng):
        """Tell the engine which Document its tabs belong to, so a source naming another one is a pinned input."""
        folder = self.engine.window.folder
        reg = getattr(folder, "registry", None)
        eng.use_document(getattr(folder, "id", None), FolderRegistryResolver(reg) if reg is not None else None)

    def open_new(self, eng, kind, rec, name, sources=(), blobs=None):
        self.bind_document(eng)
        tid = rec.want_tab or f"L{next(self._ids)}"
        if any(t[0] == tid for t in eng.tabs()):          # a tab of a document that was dropped meanwhile
            for other in list(self.engine._recs.values()):
                if other is not rec and other.tab == tid:
                    other.tab = None
            try:
                eng.close_tab(tid)
            except Exception:                              # noqa: BLE001
                pass
        return eng.new_tab(kind, name=name, tab=tid, sources=sources, blobs=blobs)

    def submit(self, eng, tab, edit, rebuilt):
        """eng.submit_edit, noting the tabs it rebuilt in `rebuilt`. A circular link is not fatal: the edit is
        applied and the cycle is reported."""
        try:
            eng.submit_edit(tab, edit)
        except LinkCycleError as e:
            self.cycle = str(e)
        for t in eng.rebuild_order():
            if t not in rebuilt:
                rebuilt.append(t)

    def job(self, eng, rec, snap):
        rebuilt = []
        for attempt in (0, 1):
            try:
                if rec.kind == "variables":
                    if rec.tab is None:
                        rec.tab, rec.have = self.open_new(eng, "variables", rec, str(snap["name"])), []
                    for edit in plan_rows(rec.have, snap["rows"]):
                        self.submit(eng, rec.tab, edit, rebuilt)
                    rec.have = snap["rows"]
                elif rec.tab is None or "json" in snap:
                    self._reopen(eng, rec, snap)
                break
            except TabErrored:
                if attempt:
                    raise
                try:
                    eng.close_tab(rec.tab)
                except Exception:                           # noqa: BLE001
                    pass
                rec.tab, rec.sig = None, None
                if rec.kind != "variables":
                    snap = dict(snap, json=rec.doc.to_json(embed=False))
        return _Done(rebuilt, self.collect(eng, rec, rebuilt))

    def _reopen(self, eng, rec, snap):
        """Open (again) the engine copy of an Assembly or Drawing from the window's document."""
        if rec.tab is not None:
            try:
                eng.close_tab(rec.tab)
            except Exception:                               # noqa: BLE001
                pass
            rec.tab = None
        if self._tmp is None:
            self._tmp = tempfile.mkdtemp(prefix="freeshape-live-")
        ext = TK.get(rec.kind).ext
        path = os.path.join(self._tmp, f"{rec.want_tab}-{next(self._files)}{ext}")
        with open(path, "w") as fh:
            fh.write(snap["json"])
        if snap.get("blobs"):           # its STEP files, which the JSON names by blob key (I4.9): the worker reads
            store = blobstore.store_for(path)       # them beside the copy, as `open_tab` gives it no blob lookup
            for raw in snap["blobs"].values():
                store.put(raw)
        if any(t[0] == rec.want_tab for t in eng.tabs()):
            eng.close_tab(rec.want_tab)
        self.bind_document(eng)
        rec.tab = eng.open_tab(path, tab=rec.want_tab)
        rec.sig = snap["sig"]

    def collect(self, eng, rec, rebuilt):
        """[(rec, _Result)] for the Part Studios of the window that the engine rebuilt: their parts changed with
        the Variable Studio they read, without any edit of their own."""
        out = []
        for other in list(self.engine._recs.values()):
            if other is not rec and other.kind == "studio" and other.tab in rebuilt and other.tab is not None:
                out.append((other, self.engine._decode(other, other.have, eng.outputs(other.tab))))
        return out

    # ------------------------------------------------------------------ back on the GUI thread
    def apply(self, rec, res):
        """Draw a Part Studio's result; (tab id, first result?, did its parts change?)."""
        first, old = rec.revision is None, dict(rec.shown)
        if len(self._hashes) > 2048:
            self._hashes.clear()
        for p, shape, _mesh in res.parts:                   # the engine's own hash of each shape it handed over
            self._hashes[id(shape)] = (shape, p.hash)
        self.engine._apply(rec, res)
        return (rec.want_tab or rec.tab, first, rec.shown != old)

    def finished(self, rec, res, applied):
        eng = self.engine
        for other, res2 in getattr(res, "extra", ()):
            if other.alive and not other.dirty and id(other.doc) in eng._recs:
                applied.append(self.apply(other, res2))
        self.refresh_consumers(getattr(res, "rebuilt", ()), applied)

    def mirror_failed(self, rec, exc):
        eng = self.engine
        if eng._recs.get(id(rec.doc)) is rec:
            eng._recs.pop(id(rec.doc))
        eng._drop(rec)
        eng.window.status.showMessage(f"The engine could not follow “{rec.doc.name}” ({type(exc).__name__}: {exc}); "
                                      "it now refreshes whenever a Part Studio changes", 10000)
        self.refresh_consumers([], [], force=True)

    def refresh_consumers(self, rebuilt, applied, force=False):
        """Refresh the window's Assemblies and Drawings that the engine says are out of date: the tabs it
        rebuilt, and the tabs that consume a Part Studio that has just drawn its first result. A document that has
        no engine copy refreshes whenever a Part Studio's parts changed."""
        eng, w = self.engine, self.engine.window
        rebuilt = set(rebuilt)
        fresh = {tid for tid, first, _ in applied if first and tid}
        any_changed = force or any(changed or first for _, first, changed in applied)
        if not (rebuilt or fresh or any_changed):
            return
        docs = [d for d in list(w.docs.values()) if getattr(d, "kind", "") in ("assembly", "drawing")
                and not getattr(d, "read_only_version", None)]
        docs.sort(key=lambda d: d.kind != "assembly")       # a drawing of an assembly after the assembly
        for d in docs:
            tab = w._folder_tab(d)
            if tab is not None and id(d) in eng._recs:
                due = tab.id in rebuilt or any(t in fresh for t in self.source_tabs(d))
                if due and any(t in fresh for t in self.source_tabs(d)):
                    fresh.add(tab.id)
            else:
                due = any_changed
            if due:
                try:
                    d.refresh(notify=True)
                except Exception as e:                      # noqa: BLE001 -- the document shows its own error
                    w.status.showMessage(f"Could not refresh “{d.name}”: {e}", 8000)

    # ------------------------------------------------------------------ what is displayed
    def forget(self, doc):
        """A tab closed: drop its shapes' hashes and with them the shapes this map holds (#63)."""
        st = getattr(doc, "state", None)
        for p in (st.parts.values() if st is not None else ()):
            hit = self._hashes.get(id(p.shape))
            if hit is not None and hit[0] is p.shape:
                del self._hashes[id(p.shape)]

    def hash_of(self, shape):
        hit = self._hashes.get(id(shape))
        if hit is None or hit[0] is not shape:
            from ..engine.encode import brep_text
            hit = self._hashes[id(shape)] = (shape, hashlib.sha256(brep_text(shape)).hexdigest())
        return hit[1]

    # ------------------------------------------------------------------ what is displayed
    def displayed(self, doc, geometry=False):
        """What the window shows of a tab, as hashes of the shapes it holds: {part id: hash} for a Part Studio,
        {instance id: hash of its part} for an Assembly, `geometry_hash` of the model drawn for a Drawing, {name: value}
        for a Variable Studio. A shape the engine handed over has the engine's hash of it; any other (a read-only
        version's tabs rebuild in the window) is hashed here, which gives another value for the same shape unless
        `geometry` asks for `geometry_hash` throughout."""
        kind = getattr(doc, "kind", "studio")
        hash_of = geometry_hash if geometry else self.hash_of
        if kind == "assembly":
            return {i["id"]: hash_of(doc.parts[i["id"]].shape) for i in doc.instances if i["id"] in doc.parts}
        if kind == "drawing":
            return None if doc.shape is None else geometry_hash(doc.shape)
        if kind == "variables":
            return dict(doc.values()[0])
        return {p.id: hash_of(p.shape) for p in doc.state.parts.values() if not getattr(p, "reference", False)}

    def link_edges(self, doc):
        """[(consumer tab id, upstream tab id)] of the engine's Link graph, read on the engine thread."""
        return self.engine.in_engine(doc, lambda e, tab: e.link_edges())

    def cleanup(self):
        if self._tmp is not None:
            shutil.rmtree(self._tmp, ignore_errors=True)
            self._tmp = None
