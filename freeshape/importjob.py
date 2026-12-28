"""The Import job (CONTEXT.md, ADR 0021): an uploaded STEP or BREP file turned into what an Import feature's stored
build needs, in a process of its own, within a memory budget.

`run(blob_key, store, budget_mb, report)` starts `python -m freeshape.importjob` (a child process, apart from any
tab's worker), waits for it and returns an `ImportResult`. The child reads the uploaded blob and writes, into a
staging folder of its own:

* the stored build of an Import feature of that file, exactly as `features.import_build_record` makes it for
  `python_builds` (one BREP blob per distinct geometry, unplaced, and per part its name, colour, face colours, base
  and placement, under `features.import_stamp`), so an Import feature given the entry builds without the file;
* each distinct geometry's display mesh (an FSM1 block, display.encode_mesh), meshed at the model size of the
  import's own bounding box, stepped as `Encoder.set_model` steps it, and named `display.mesh_key(stable_hash(geo),
  model_diag)` as `Encoder.display_part` names it. The job cannot know the tab it lands in: in an empty tab these
  are the keys the tab asks for; in a tab of another size step the tab meshes again when it is next displayed.

It reports progress on stdout, one JSON object per line, `{"stage": "reading"|"shapes"|"meshes"|"done", "done": n,
"total": m}`, in that stage order; the last line has done == total. The parent watches the child's resident memory
once a second and kills it when it passes `budget_mb`, failing with "this import needs more than <budget> MB of
memory". Once the child has finished, the parent copies the staged blobs into the caller's stores (`ImportStore`),
so the child needs neither serve nor the stores' credentials. `ImportJob.cancel()` kills the child and removes the
blobs this job put that were not there before it (nothing else names them), and the staging folder.

Memory: the parent holds no copy of a folder blob (the child reads the file in place, hash-checking it as it
streams); a store without files (the hosted object store) is copied to a staging file once. The child holds the
reader's OCAF document and shapes. Measured peak resident memory of the child (28 Dec 2026, OCP 8, 1 s samples):
the public micron sample (67 MB STEP, 1,223 parts) 1.4 GB in 109 s; the public trident sample (177 MB STEP) passed
2.8 GB while meshing (210 of 474 meshes) and was stopped there, so a 177 MB STEP needs more than 2.8 GB and the
3000 MB default is too low for it. The budget also has to fit the host: serve and the tab workers share it. Note
that `wait()` runs the memory watch: call it (from a thread if need be) for the budget to hold.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass, field

IMPORT_MEMORY_MB = 3000          # the default budget (config `import_memory_mb`); to be set from measurement
WATCH_INTERVAL_S = 1.0           # how often the parent reads the child's resident memory
STAGES = ("reading", "shapes", "meshes", "done")
_FID = "import"                  # the feature id the child's parts are numbered under; the entry does not hold it


def budget_message(budget_mb) -> str:
    return f"this import needs more than {int(budget_mb)} MB of memory"


@dataclass
class ImportStore:
    """Where a job's output goes. `blobs`: the Document's blob store, which holds the uploaded file and gets the
    stored build's BREP blobs (blobstore.BlobStore, hosted.blobs.ObjectBlobStore: `get`, `put(data)`, `has`).
    `display`: the display mesh store, filed by key (`put(block, key=)`, `has`): the Document's display-cache/
    BlobStore, or the object store's `display/` prefix. Both may have `delete(key)`; a BlobStore without one has
    the file unlinked."""
    blobs: object
    display: object


@dataclass
class ImportResult:
    state: str                                       # "done", "failed" or "cancelled"
    error: str = ""
    entry: dict | None = None                        # the stored build ({"stamp", "bases", "parts"})
    meshes: list = field(default_factory=list)       # the display mesh keys, one per distinct geometry
    model_diag: float | None = None                  # the stepped diagonal the meshes were made at
    written: list = field(default_factory=list)      # [(store name, key)] this job put that were not there before
    peak_mb: float = 0.0                             # the child's largest resident memory the parent saw


# =========================================================================== parent side

def rss_mb(pid):
    """Resident memory of process `pid` in MB, or None when it cannot be read (gone, or not Linux)."""
    try:
        with open(f"/proc/{int(pid)}/status") as fh:
            for line in fh:
                if line.startswith("VmRSS:"):
                    return int(line.split()[1]) / 1024.0
    except (OSError, ValueError, IndexError):
        pass
    try:
        import psutil      # optional: other platforms
        return psutil.Process(int(pid)).memory_info().rss / 2 ** 20
    except Exception:      # noqa: BLE001 -- no psutil, or the process is gone
        return None


def _delete(store, key):
    try:
        if hasattr(store, "delete"):
            store.delete(key)
            return
        from . import blobstore
        if isinstance(store, blobstore.BlobStore):
            os.unlink(store._path(key))
    except (OSError, Exception):  # noqa: BLE001 -- gone already, or unreachable: nothing more to do here
        pass


class ImportJob:
    """One import job. `start()` spawns the child, `wait()` returns its ImportResult, `cancel()` stops it from any
    thread. `report(line)` is called with each progress dict as it arrives (from the thread that calls wait)."""

    def __init__(self, blob_key, store: ImportStore, budget_mb=None, report=None, filename="import.step"):
        self.blob_key = blob_key
        self.store = store
        self.budget_mb = float(budget_mb if budget_mb is not None else IMPORT_MEMORY_MB)
        self.report = report or (lambda _line: None)
        self.filename = os.path.basename(str(filename or "import.step"))
        self.proc = None
        self.result = None
        self._staging = None
        self._lines = []
        self._error = ""
        self._cancelled = threading.Event()
        self._lock = threading.RLock()               # held while blobs are put into the stores (re-entrant: a
        #                                              store's put may call cancel on this very thread)
        self._written = []
        self._committed = False

    @property
    def pid(self):
        return self.proc.pid if self.proc is not None else None

    def _input(self):
        """The path the child reads the uploaded file from: the folder blob itself, else a staged copy."""
        from . import blobstore
        blobs = self.store.blobs
        if isinstance(blobs, blobstore.BlobStore):
            if not blobs.has(self.blob_key):
                raise blobstore.BlobError(f"no blob {self.blob_key}")
            return blobs._path(self.blob_key)
        path = os.path.join(self._staging, "input")
        data = blobs.get(self.blob_key, max_bytes=blobstore.IMPORT_MAX_BYTES)
        with open(path, "wb") as fh:
            fh.write(data)
        del data
        return path

    def start(self):
        self._staging = tempfile.mkdtemp(prefix="freeshape-import-")
        try:
            src = self._input()
        except Exception as e:  # noqa: BLE001 -- a missing or refused blob
            self._finish(ImportResult("failed", error=f"the uploaded file cannot be read: {e}"))
            return self
        cmd = [sys.executable, "-m", "freeshape.importjob", "--input", src, "--blob", self.blob_key,
               "--filename", self.filename, "--out", os.path.join(self._staging, "out")]
        env = dict(os.environ)
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        env["PYTHONPATH"] = root + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
        self.proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stdin=subprocess.DEVNULL, env=env,
                                     start_new_session=(os.name == "posix"))
        self._reader = threading.Thread(target=self._read_lines, name="freeshape-import-progress", daemon=True)
        self._reader.start()
        return self

    def _read_lines(self):
        for raw in self.proc.stdout:
            try:
                line = json.loads(raw)
            except ValueError:
                continue
            if isinstance(line, dict):
                self._lines.append(line)       # list.append is atomic; _drain pops from the other end

    def _drain(self):
        """Hand the progress lines that arrived since the last call to `report`."""
        while self._lines:
            line = self._lines.pop(0)
            if line.get("stage") in STAGES:
                self.report(line)
            elif line.get("error"):
                self._error = str(line["error"])

    def _kill(self):
        p = self.proc
        if p is None or p.poll() is not None:
            return
        try:
            if os.name == "posix":
                os.killpg(p.pid, signal.SIGKILL)       # the child leads its own session: nothing it started lives on
            else:
                p.kill()
        except (ProcessLookupError, PermissionError):
            pass
        try:
            p.wait(5)
        except subprocess.TimeoutExpired:
            pass

    def wait(self, timeout=None) -> ImportResult:
        """Block until the job ends (or `timeout` seconds pass: then None) and return its ImportResult."""
        if self.result is not None:
            return self.result
        deadline = None if timeout is None else time.monotonic() + timeout
        peak = 0.0
        while self.proc.poll() is None:
            if self._cancelled.is_set():
                break
            mb = rss_mb(self.proc.pid)
            if mb is not None:
                peak = max(peak, mb)
                if mb > self.budget_mb:
                    self._kill()
                    self._drain()
                    return self._finish(ImportResult("failed", error=budget_message(self.budget_mb), peak_mb=peak))
            self._drain()
            step = WATCH_INTERVAL_S if deadline is None else min(WATCH_INTERVAL_S, deadline - time.monotonic())
            if step <= 0:
                return None
            try:
                self.proc.wait(step)
            except subprocess.TimeoutExpired:
                pass
        if self._cancelled.is_set():
            return self._finish(self._cancel_result())
        self._reader.join(5)
        self._drain()
        if self.proc.returncode != 0:
            return self._finish(ImportResult("failed", peak_mb=peak, error=self._error or
                                             f"the import job stopped (exit {self.proc.returncode})"))
        try:
            res = self._commit()
        except Exception as e:  # noqa: BLE001 -- a store that refused a write
            with self._lock:
                self._remove_written()
            if self._cancelled.is_set():
                return self._finish(ImportResult("cancelled", error="the import was cancelled"))
            return self._finish(ImportResult("failed", error=f"the import's results could not be stored: {e}",
                                             peak_mb=peak))
        res.peak_mb = peak
        return self._finish(res)

    def _commit(self):
        """Put the staged blobs into the caller's stores; ImportResult("cancelled") if cancel() came first."""
        out = os.path.join(self._staging, "out")
        with self._lock:
            if self._cancelled.is_set():
                return self._cancel_result(locked=True)
            with open(os.path.join(out, "build.json")) as fh:
                build = json.load(fh)
            for name, keys, put in (("blobs", build["entry"]["bases"], lambda s, k, d: s.put(d)),
                                    ("display", build["meshes"], lambda s, k, d: s.put(d, key=k))):
                store = getattr(self.store, name)
                for key in dict.fromkeys(keys):
                    if self._cancelled.is_set():
                        return self._cancel_result(locked=True)
                    if store.has(key):
                        continue
                    with open(os.path.join(out, name, key), "rb") as fh:
                        data = fh.read()
                    got = put(store, key, data)
                    if name == "blobs" and got != key:
                        raise ValueError(f"blob {key} was stored as {got}")
                    self._written.append((name, key))
            if self._cancelled.is_set():
                return self._cancel_result(locked=True)
            self._committed = True       # from here on the blobs are the caller's: cancel() leaves them
        return ImportResult("done", entry=build["entry"], meshes=list(build["meshes"]),
                            model_diag=build["model_diag"], written=list(self._written))

    def _remove_written(self):
        for name, key in self._written:
            _delete(getattr(self.store, name), key)
        self._written = []

    def _cancel_result(self, locked=False):
        if locked:
            self._remove_written()
        else:
            with self._lock:
                self._remove_written()
        return ImportResult("cancelled", error="the import was cancelled")

    def _finish(self, res):
        self.result = res
        if self._staging:
            shutil.rmtree(self._staging, ignore_errors=True)
        return res

    def cancel(self):
        """Stop the job: kill the child and remove what it wrote that nothing else names. Safe from any thread and
        more than once; a job that already ended done keeps its result (the caller owns those blobs now)."""
        if self.result is not None:
            return
        self._cancelled.set()
        self._kill()
        with self._lock:                 # a commit in progress stops at its next blob; then remove what it put
            if not self._committed:
                self._remove_written()
                if self._staging:
                    shutil.rmtree(self._staging, ignore_errors=True)


def run(blob_key, store: ImportStore, budget_mb=None, report=None, filename="import.step") -> ImportResult:
    """Run one import job to its end (see the module docstring) and return its ImportResult."""
    return ImportJob(blob_key, store, budget_mb, report, filename).start().wait()


# =========================================================================== child side

def _emit(out, stage, done, total):
    out.write(json.dumps({"stage": stage, "done": int(done), "total": int(total)}) + "\n")
    out.flush()


def _watch_parent():
    """End this process when the parent that started it is gone, so a killed serve leaves no job behind."""
    ppid = os.getppid()

    def watch():
        while os.getppid() == ppid:
            time.sleep(1.0)
        os._exit(1)

    threading.Thread(target=watch, name="freeshape-import-parent", daemon=True).start()


def _check_hash(path, key):
    """Stream the file through sha256 (no copy held) and raise unless it is `key`."""
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    if h.hexdigest() != key:
        raise ValueError("the uploaded file does not match its key")


def _read(path, filename):
    """[(shape, name or None, colour or None, {face index: colour})], as features._read_import reads the file, but
    from `path` in place (no copy in memory) and past the STEP cache, which would read the whole file again."""
    from . import kernel as K
    from .features import is_brep_name
    if is_brep_name(filename):
        return [(s, None, None, {}) for s in K.import_brep(path)]
    try:
        return K._import_step_with_colors(path)
    except Exception:          # noqa: BLE001 -- plain geometry as a fallback, as features._read_import does
        return [(s, None, None, {}) for s in K.import_step(path)]


def work(src, blob_key, filename, out_dir, progress):
    """Everything the child does; `progress(stage, done, total)`."""
    from . import display as D
    from . import features as F
    from .engine.encode import Encoder, mesh_out
    from OCP.BRepTools import BRepTools

    progress("reading", 0, 1)
    _check_hash(src, blob_key)
    items = _read(src, filename)
    progress("reading", 1, 1)

    state = F.ModelState()               # the parts as run_import makes them (names are not stored: not seeded)
    for shape, name, color, fcols in items:
        part = state.new_part(shape, _FID, tuple(color) if color else None)
        state.parts[part.id] = F.Part(part.id, name or part.name, part.shape, part.color, fcols or None)
    del items
    parts = list(state.parts.values())
    if not parts:
        raise ValueError(f"{filename} has no solid to import")

    enc = Encoder()
    distinct = {}                        # mesh key -> unplaced geometry, as Encoder.display_part names it
    enc.set_model([p.shape for p in parts])
    for p in parts:
        place = enc._placement(p.shape)
        geo = p.shape if place is None else place[0]
        distinct.setdefault(D.mesh_key(enc.stable(geo), enc.model_diag), geo)

    geos = {}                            # as import_build_record files bases: by hash of the unplaced shape
    for p in parts:
        place = enc._placement(p.shape)
        geos.setdefault(hash(p.shape if place is None else place[0]), None)
    n_bases = len(geos)
    written = [0]

    def brep(shape):
        written[0] += 1
        progress("shapes", min(written[0], n_bases), n_bases)
        return F._unplaced_brep(shape)

    progress("shapes", 0, n_bases)
    entry, blobs = F.import_build_record(state, _FID, F.import_stamp({"filename": filename, "blob": blob_key}),
                                         brep)
    progress("shapes", n_bases, n_bases)
    os.makedirs(os.path.join(out_dir, "blobs"), exist_ok=True)
    for key, data in blobs.items():
        with open(os.path.join(out_dir, "blobs", key), "wb") as fh:
            fh.write(data)
    del blobs

    os.makedirs(os.path.join(out_dir, "display"), exist_ok=True)
    progress("meshes", 0, len(distinct))
    for i, (key, geo) in enumerate(distinct.items(), 1):
        block = D.encode_mesh(mesh_out(geo, None, enc.model_diag))
        BRepTools.Clean_s(geo)          # the block holds the triangles now
        with open(os.path.join(out_dir, "display", key), "wb") as fh:
            fh.write(block)
        progress("meshes", i, len(distinct))

    with open(os.path.join(out_dir, "build.json"), "w") as fh:
        json.dump({"entry": entry, "meshes": list(distinct), "model_diag": enc.model_diag}, fh)
    progress("done", len(parts), len(parts))


def main(argv=None):
    import argparse
    ap = argparse.ArgumentParser(prog="python -m freeshape.importjob")
    ap.add_argument("--input", required=True)
    ap.add_argument("--blob", required=True)
    ap.add_argument("--filename", default="import.step")
    ap.add_argument("--out", required=True)
    a = ap.parse_args(argv)
    # Progress owns stdout: anything else that writes to fd 1 (OCCT's own messages) goes to stderr instead.
    out = os.fdopen(os.dup(1), "w", buffering=1)
    os.dup2(2, 1)
    sys.stdout = sys.stderr
    _watch_parent()
    try:
        work(a.input, a.blob, a.filename, a.out, lambda s, d, t: _emit(out, s, d, t))
    except Exception as e:  # noqa: BLE001 -- the parent shows the message as the job's failure
        out.write(json.dumps({"stage": "failed", "error": f"{type(e).__name__}: {e}"}) + "\n")
        out.flush()
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
