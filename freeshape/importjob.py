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
once a second (its high-water mark, VmHWM) and kills it when it passes `budget_mb`, failing with "this import needs
more than <budget> MB of memory". The child also reports its own peak as its last line, `{"peak_mb": n}`, and a job
whose peak passed the budget fails the same way without its output being stored, even if it ended between two
samples. Once the child has finished, the parent copies the staged blobs into the caller's stores (`ImportStore`),
so the child needs neither serve nor the stores' credentials. It reports that as its own stage, `{"stage": "storing",
"done": blobs stored, "total": blobs}`, and it may take at most `commit_timeout()` (FS_IMPORT_COMMIT_TIMEOUT, default
30 minutes): an object store that cannot place writes retries each put for minutes, and the job would otherwise stay
running at the child's last progress for ever. Past the limit the job fails, saying how many blobs were stored.
`ImportJob.cancel()` kills the child and removes the blobs this job put that were not there before it (nothing else
names them), and the staging folder.

The queue (I4.3, "the queue" below): a job store holds one record per Import job (queued, running, done, failed or
cancelled, with its stage and progress) and `JobRunner` runs the oldest queued job, one at a time, off serve's event
loop. A done job keeps its result (the stored build entry, mesh keys, model diagonal, blob keys written) in the store:
in a table when hosted (`hosted/jobs.py`, so it survives a restart), in memory otherwise.

Landing (I4.4): when the child ends done, the runner calls its `land(job, result)` before the job is marked done.
Serve's `land` adds the Import feature and its stored build to the job's tab as one Microversion by the person who
started the job; when it returns a reason (the tab was deleted, the starter lost edit right) or raises, the job ends
failed with that reason and nothing is added. A job cancelled while it waited to land is not landed.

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
STORING = "storing"              # the parent's own stage: the staged blobs going into the caller's stores
COMMIT_TIMEOUT_S = 1800.0        # how long storing a finished job's blobs may take before the job fails (see wait)
CANCEL_JOIN_S = 10.0             # how long a cancel waits for a commit in progress to remove what it put
LAND_TIMEOUT_S = 1800.0          # how long serve's landing of a finished job may take before the job fails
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

def rss_mb(pid, peak=False):
    """Resident memory of process `pid` in MB, or None when it cannot be read (gone, or not Linux). `peak=True`
    reads the high-water mark (VmHWM) instead, so a rise that fell back between two samples still shows."""
    field_name = "VmHWM:" if peak else "VmRSS:"
    try:
        with open(f"/proc/{int(pid)}/status") as fh:
            for line in fh:
                if line.startswith(field_name):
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
        self._child_peak = 0.0                       # the child's own VmHWM, which it reports as it exits
        self._cancelled = threading.Event()
        self._lock = threading.RLock()               # held while blobs are put into the stores (re-entrant: a
        #                                              store's put may call cancel on this very thread)
        self._written = []
        self._committed = False
        self._stored = (0, 0)                        # (blobs stored, blobs to store) of the commit so far
        self._end_lock = threading.Lock()            # orders wait()'s return against a commit thread it left behind
        self._committing = False                     # a commit thread is running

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
            elif "peak_mb" in line:
                try:
                    self._child_peak = float(line["peak_mb"])
                except (TypeError, ValueError):
                    pass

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
            mb = rss_mb(self.proc.pid, peak=True)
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
        # The child's peak can fall between two samples (a small import ends within one interval). It reports its
        # own high-water mark as it exits; the budget holds on that too. (wait4's ru_maxrss is no use here: a
        # forked child starts with its parent's size.)
        peak = max(peak, self._child_peak)
        if peak > self.budget_mb:
            return self._finish(ImportResult("failed", error=budget_message(self.budget_mb), peak_mb=peak))
        if self.proc.returncode != 0:
            return self._finish(ImportResult("failed", peak_mb=peak, error=self._error or
                                             f"the import job stopped (exit {self.proc.returncode})"))
        res = self._commit_bounded(peak)
        res.peak_mb = peak
        return self._finish(res)

    def _commit_bounded(self, peak):
        """Run `_commit` on a thread of its own and wait for it at most `commit_timeout()` seconds. A store that has
        stopped answering (an object store that cannot place a write retries each put for minutes) would otherwise
        keep the job running for ever, showing the child's last progress. Past the limit, or on cancel(), this
        returns at once: the commit thread stops at its next blob and removes what it put (and the staging folder)."""
        out = {}

        def commit():
            try:
                out["res"] = self._commit()
            except Exception as e:  # noqa: BLE001 -- a store that refused a write
                with self._lock:
                    self._remove_written()
                out["error"] = e
            finally:
                with self._end_lock:
                    self._committing = False
                    abandoned = self.result is not None
                if abandoned and self._staging:          # wait() returned before the commit ended
                    shutil.rmtree(self._staging, ignore_errors=True)

        self._committing = True
        t = threading.Thread(target=commit, name="freeshape-import-commit", daemon=True)
        t.start()
        limit = commit_timeout()
        deadline = time.monotonic() + limit
        while t.is_alive():
            t.join(WATCH_INTERVAL_S)
            if not t.is_alive():
                break
            if self._cancelled.is_set():
                t.join(CANCEL_JOIN_S)                    # a store that answers: what the job put is gone on return
                return ImportResult("cancelled", error="the import was cancelled")
            if time.monotonic() >= deadline:
                self._cancelled.set()                    # the commit stops at its next blob and removes what it put
                done, total = self._stored
                return ImportResult("failed", peak_mb=peak, error=(
                    f"the import's results could not be stored: the store took longer than {limit:g} s "
                    f"({done} of {total} blobs stored); start the import again"))
        if "error" in out:
            if self._cancelled.is_set():
                return ImportResult("cancelled", error="the import was cancelled")
            return ImportResult("failed", error=f"the import's results could not be stored: {out['error']}", peak_mb=peak)
        return out["res"]

    def _commit(self):
        """Put the staged blobs into the caller's stores; ImportResult("cancelled") if cancel() came first. Reports
        {"stage": "storing", "done", "total"} (blobs) as it goes."""
        out = os.path.join(self._staging, "out")
        with self._lock:
            if self._cancelled.is_set():
                return self._cancel_result(locked=True)
            with open(os.path.join(out, "build.json")) as fh:
                build = json.load(fh)
            plan = [(name, key) for name, keys in (("blobs", build["entry"]["bases"]), ("display", build["meshes"]))
                    for key in dict.fromkeys(keys)]
            pause = commit_delay()
            self._stored = (0, len(plan))
            self._say_stored()
            for n, (name, key) in enumerate(plan, 1):
                store = getattr(self.store, name)
                if self._cancelled.is_set():
                    return self._cancel_result(locked=True)
                if pause:
                    time.sleep(pause)
                if not store.has(key):
                    with open(os.path.join(out, name, key), "rb") as fh:
                        data = fh.read()
                    got = store.put(data) if name == "blobs" else store.put(data, key=key)
                    if name == "blobs" and got != key:
                        raise ValueError(f"blob {key} was stored as {got}")
                    self._written.append((name, key))
                self._stored = (n, len(plan))
                self._say_stored()
            if self._cancelled.is_set():
                return self._cancel_result(locked=True)
            self._committed = True       # from here on the blobs are the caller's: cancel() leaves them
        return ImportResult("done", entry=build["entry"], meshes=list(build["meshes"]),
                            model_diag=build["model_diag"], written=list(self._written))

    def _say_stored(self):
        done, total = self._stored
        try:
            self.report({"stage": STORING, "done": done, "total": total})
        except Exception:  # noqa: BLE001 -- a listener that fails never stops the commit
            pass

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
        with self._end_lock:
            self.result = res
            committing = self._committing
        if self._staging and not committing:         # a commit still running removes the folder when it ends
            shutil.rmtree(self._staging, ignore_errors=True)
        return res

    def cancel(self):
        """Stop the job: kill the child and remove what it wrote that nothing else names. Safe from any thread and
        more than once; a job that already ended done keeps its result (the caller owns those blobs now)."""
        if self.result is not None:
            return
        self._cancelled.set()
        self._kill()
        # A commit in progress stops at its next blob and removes what it put itself. Never wait for it here: one put
        # into a store that has stopped answering can take minutes, and cancel() is called from serve's event loop.
        if not self._lock.acquire(blocking=False):
            return
        try:
            if not self._committed and not self._committing:
                self._remove_written()
                if self._staging:
                    shutil.rmtree(self._staging, ignore_errors=True)
        finally:
            self._lock.release()


def run(blob_key, store: ImportStore, budget_mb=None, report=None, filename="import.step") -> ImportResult:
    """Run one import job to its end (see the module docstring) and return its ImportResult."""
    return ImportJob(blob_key, store, budget_mb, report, filename).start().wait()




# =========================================================================== the queue (I4.3)
#
# One record per Import job, in a job store; one runner thread per serve process takes the oldest queued job from the
# store and runs it as an ImportJob, one at a time. The store is `MemoryJobStore` here (folder mode: an in-memory
# list, gone when serve stops) or `hosted.jobs.PgJobStore` (a table, a Postgres advisory lock per host); both have
# the calls the runner and serve use:
#
#   add(document, tab, person, name, blob) -> job       get(id) -> job or None        list(document) -> [job]
#   claim() -> job or None     the oldest queued job becomes running (None: nothing queued, or this host is busy)
#   progress(id, stage, done, total) -> job or None      None when the job is no longer running
#   finish(id, state, reason="", result=None) -> job or None   running -> done|failed|cancelled; None otherwise
#   cancel(id) -> job or None  queued, running or failed -> cancelled (done and cancelled are returned as they are)
#   retry(id) -> job or None   failed or cancelled -> queued, at the back (other states: returned unchanged)
#   fail_running(reason) -> [job]   at start-up: this host's running jobs -> failed
#   result(id) -> dict or None the result a done job kept: {"entry", "meshes", "model_diag", "written"}
#   release()                  the runner is done with the job it claimed (hosted: lets go of the host lock)
#
# A job is a dict: id, document, tab, person, name, blob, state, stage, done, total, reason, created, started, ended
# (times are seconds since the epoch, None until they happen). It never carries the result.

QUEUED, RUNNING, DONE, FAILED, CANCELLED = "queued", "running", "done", "failed", "cancelled"
JOB_STATES = (QUEUED, RUNNING, DONE, FAILED, CANCELLED)
JOB_FIELDS = ("id", "document", "tab", "person", "name", "blob", "state", "stage", "done", "total", "reason",
              "created", "started", "ended")
RESTART_REASON = "the server restarted during this import; start it again"
CANCEL_REASON = "the import was cancelled"
PROGRESS_INTERVAL_S = 0.5        # progress is shown at most this often (twice a second); state changes at once
CANCEL_WATCH_S = 1.0             # how often the runner looks for a cancel made on another host
MAX_TEST_DELAY_S = 600.0


def commit_delay():
    """Test hook: with FREESHAPE_TEST=1 and FS_IMPORT_COMMIT_DELAY=<seconds>, each blob a finished job stores waits that
    long first (at most MAX_TEST_DELAY_S), as a slow object store would. Inert in every real run (0)."""
    if os.environ.get("FREESHAPE_TEST") != "1":
        return 0.0
    try:
        return max(0.0, min(float(os.environ.get("FS_IMPORT_COMMIT_DELAY") or 0), MAX_TEST_DELAY_S))
    except ValueError:
        return 0.0


def commit_timeout():
    """How long storing a finished job's blobs may take (seconds): FS_IMPORT_COMMIT_TIMEOUT, else COMMIT_TIMEOUT_S."""
    try:
        got = float(os.environ.get("FS_IMPORT_COMMIT_TIMEOUT") or COMMIT_TIMEOUT_S)
    except ValueError:
        return COMMIT_TIMEOUT_S
    return got if got > 0 else COMMIT_TIMEOUT_S


def land_timeout():
    """How long serve waits for a finished job to land (seconds): FS_IMPORT_LAND_TIMEOUT, else LAND_TIMEOUT_S."""
    try:
        got = float(os.environ.get("FS_IMPORT_LAND_TIMEOUT") or LAND_TIMEOUT_S)
    except ValueError:
        return LAND_TIMEOUT_S
    return got if got > 0 else LAND_TIMEOUT_S


def job_delay():
    """Test hook (I4.4): with FREESHAPE_TEST=1 and FS_IMPORT_JOB_DELAY=<seconds> in the environment, a job that ended
    done waits that long (at most MAX_TEST_DELAY_S), still running, before it lands, so a test can act while a job
    runs. Inert in every real run (0)."""
    if os.environ.get("FREESHAPE_TEST") != "1":
        return 0.0
    try:
        return max(0.0, min(float(os.environ.get("FS_IMPORT_JOB_DELAY") or 0), MAX_TEST_DELAY_S))
    except ValueError:
        return 0.0


class MemoryJobStore:
    """The job store of folder mode: a list in memory (an import job does not outlive the serve process)."""

    def __init__(self, clock=time.time):
        self._clock = clock
        self._lock = threading.Lock()
        self._jobs = []                  # every job, oldest created first; a record also holds `queued` and `result`

    def _public(self, rec):
        return {k: rec[k] for k in JOB_FIELDS}

    def _find(self, job_id):
        return next((r for r in self._jobs if r["id"] == job_id), None)

    def add(self, document, tab, person, name, blob):
        now = self._clock()
        rec = {"id": os.urandom(8).hex(), "document": str(document), "tab": tab, "person": person, "name": name,
               "blob": blob, "state": QUEUED, "stage": "", "done": 0, "total": 0, "reason": "", "created": now,
               "started": None, "ended": None, "queued": now, "result": None}
        with self._lock:
            self._jobs.append(rec)
            return self._public(rec)

    def get(self, job_id):
        with self._lock:
            rec = self._find(job_id)
            return self._public(rec) if rec else None

    def list(self, document):
        with self._lock:
            return [self._public(r) for r in self._jobs if r["document"] == str(document)]

    def claim(self):
        with self._lock:
            queued = [r for r in self._jobs if r["state"] == QUEUED]
            if not queued:
                return None
            rec = min(queued, key=lambda r: r["queued"])     # sorted is stable: ties keep list order
            rec.update(state=RUNNING, started=self._clock(), ended=None, stage="", done=0, total=0, reason="")
            return self._public(rec)

    def progress(self, job_id, stage, done, total):
        with self._lock:
            rec = self._find(job_id)
            if rec is None or rec["state"] != RUNNING:
                return None
            rec.update(stage=stage, done=int(done), total=int(total))
            return self._public(rec)

    def finish(self, job_id, state, reason="", result=None):
        with self._lock:
            rec = self._find(job_id)
            if rec is None or rec["state"] != RUNNING:
                return None
            rec.update(state=state, reason=reason, ended=self._clock(), result=result)
            if state == DONE:
                rec.update(stage="done", done=rec["total"] or rec["done"], total=rec["total"] or rec["done"])
            return self._public(rec)

    def cancel(self, job_id):
        with self._lock:
            rec = self._find(job_id)
            if rec is None:
                return None
            if rec["state"] in (QUEUED, RUNNING, FAILED):        # a failed job is cancelled to remove it (I4.6)
                rec.update(state=CANCELLED, reason=CANCEL_REASON, ended=self._clock())
            return self._public(rec)

    def retry(self, job_id):
        with self._lock:
            rec = self._find(job_id)
            if rec is None:
                return None
            if rec["state"] in (FAILED, CANCELLED):
                rec.update(state=QUEUED, stage="", done=0, total=0, reason="", started=None, ended=None,
                           queued=self._clock(), result=None)
            return self._public(rec)

    def fail_running(self, reason):
        with self._lock:
            out = []
            for rec in self._jobs:
                if rec["state"] == RUNNING:
                    rec.update(state=FAILED, reason=reason, ended=self._clock())
                    out.append(self._public(rec))
            return out

    def result(self, job_id):
        with self._lock:
            rec = self._find(job_id)
            return rec["result"] if rec else None

    def release(self):
        pass


class JobRunner:
    """One thread that runs the store's queued jobs, one at a time, oldest first.

    `resolve(job)` gives the ImportStore the job's blobs and meshes go to (it may raise: the job fails with the
    message); `on_change(job)` is called from the runner's thread with the job's dict after every state change and
    after progress, at most every PROGRESS_INTERVAL_S; `budget_mb` is the memory budget of each job. The job runs as
    `ImportJob(...).wait()` in this thread; a cancel (`cancel(id)` on this process, or `store.cancel` from another
    host, seen within CANCEL_WATCH_S) stops it. `poll` is how long the thread sleeps with nothing queued (`wake()`
    cuts it short). `land(job, result)` (I4.4, optional) is called from this thread when a job's child ended done,
    with the result the store will keep; it returns None when the import landed, else the reason the job fails."""

    def __init__(self, store, resolve, on_change=None, budget_mb=None, poll=1.0, clock=time.monotonic,
                 job_class=None, land=None):
        self.store = store
        self._resolve = resolve
        self._on_change = on_change or (lambda _job: None)
        self.budget_mb = budget_mb
        self._poll = poll
        self._clock = clock
        self._job_class = job_class or ImportJob
        self._land = land
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._thread = None
        self._running = {}               # job id -> ImportJob, while it runs here
        self._cancel_asked = set()
        self._lock = threading.Lock()

    def start(self):
        if self._thread is None:
            self._thread = threading.Thread(target=self._loop, name="freeshape-import-runner", daemon=True)
            self._thread.start()
        return self

    def wake(self):
        self._wake.set()

    def stop(self, wait=10.0):
        """Stop taking jobs and kill the one running (it is left `running`: the next start-up fails it)."""
        self._stop.set()
        self._wake.set()
        with self._lock:
            running = list(self._running.values())
        for ij in running:
            ij.cancel()
        if self._thread is not None:
            self._thread.join(wait)

    def cancel(self, job_id):
        """Stop job `job_id` if it runs in this process (the store's own cancel has been made by the caller)."""
        with self._lock:
            self._cancel_asked.add(job_id)
            ij = self._running.get(job_id)
        if ij is not None:
            ij.cancel()

    def _emit(self, job):
        if job is not None:
            try:
                self._on_change(job)
            except Exception:  # noqa: BLE001 -- a listener that fails never stops the queue
                pass

    def _loop(self):
        while not self._stop.is_set():
            try:
                job = self.store.claim()
            except Exception:  # noqa: BLE001 -- the store is unreachable for now: look again
                job = None
            if job is None:
                self._wake.wait(self._poll)
                self._wake.clear()
                continue
            try:
                self._run(job)
            except Exception as e:  # noqa: BLE001 -- the job fails with the reason; the queue goes on
                self._fail_stuck(job, f"the import stopped: {type(e).__name__}: {e}")
            finally:
                try:
                    self.store.release()
                except Exception:  # noqa: BLE001
                    pass

    def _fail_stuck(self, job, reason):
        """`_run` raised: end the job failed with `reason` (a few tries, the store may be briefly unreachable) rather
        than leave it running with nothing to end it."""
        for _ in range(3):
            try:
                self._emit(self.store.finish(job["id"], FAILED, reason[:500]))
                return
            except Exception:  # noqa: BLE001
                if self._stop.wait(1.0):
                    return

    def _run(self, job):
        job_id = job["id"]
        self._emit(job)
        last_emit = self._clock()
        seen = {"stage": "", "done": 0, "total": 0}
        try:
            istore = self._resolve(job)
            ij = self._job_class(job["blob"], istore, self.budget_mb, filename=job["name"])
        except Exception as e:  # noqa: BLE001 -- no stores, or a file that cannot be named
            self._emit(self.store.finish(job_id, FAILED, f"the import could not start: {e}"))
            return

        def report(line):
            nonlocal last_emit
            seen.update(stage=line["stage"], done=line.get("done", 0), total=line.get("total", 0))
            now = self._clock()
            if now - last_emit >= PROGRESS_INTERVAL_S:
                last_emit = now
                self._emit(self.store.progress(job_id, seen["stage"], seen["done"], seen["total"]))

        ij.report = report
        with self._lock:
            self._running[job_id] = ij
        watching = threading.Event()

        def watch():                         # a cancel another host made shows in the store
            while not watching.wait(CANCEL_WATCH_S):
                try:
                    now = self.store.get(job_id)
                except Exception:  # noqa: BLE001
                    continue
                if now is not None and now["state"] != RUNNING:
                    ij.cancel()
                    self._emit(now)
                    return
        threading.Thread(target=watch, name="freeshape-import-cancel-watch", daemon=True).start()
        try:
            ij.start()
            if job_id in self._cancel_asked or self._stop.is_set():
                ij.cancel()                  # asked while the file was being staged, before the child ran
            res = ij.wait()
        except Exception as e:  # noqa: BLE001 -- anything the job did not expect
            ij.cancel()
            res = ImportResult(FAILED, error=f"the import stopped: {type(e).__name__}: {e}")
        finally:
            watching.set()
            with self._lock:
                self._running.pop(job_id, None)
                self._cancel_asked.discard(job_id)
        if self._stop.is_set() and res.state == CANCELLED:
            return                           # serve is stopping: the job stays running, the next start fails it
        if res.state == DONE:
            keep = {"entry": res.entry, "meshes": res.meshes, "model_diag": res.model_diag,
                    "written": [list(w) for w in res.written]}
            reason = self._land_result(job, keep)
            if reason is _STOPPED:
                return                       # serve is stopping: the job stays running, the next start fails it
            if reason is _NOT_RUNNING:
                self._emit(self.store.get(job_id))
                return
            if reason:
                self._emit(self.store.finish(job_id, FAILED, reason))
                return
            self._emit(self.store.finish(job_id, DONE, "", keep))
        else:
            self._emit(self.store.finish(job_id, res.state if res.state in (FAILED, CANCELLED) else FAILED,
                                         res.error))

    def _land_result(self, job, keep):
        """I4.4: wait out the test delay, then land the job: None (landed, or no `land`), a reason it failed,
        _STOPPED when serve is stopping, _NOT_RUNNING when the job was cancelled meanwhile (nothing is landed)."""
        delay = job_delay()
        if delay and self._stop.wait(delay):
            return _STOPPED
        try:
            now = self.store.get(job["id"])
        except Exception:  # noqa: BLE001 -- the store is unreachable: land anyway; finish() checks the state again
            now = job
        if now is not None and now["state"] != RUNNING:
            return _NOT_RUNNING
        if self._land is None:
            return None
        try:
            return self._land(job, keep) or None
        except Exception as e:  # noqa: BLE001 -- anything landing did not expect fails the job, never the queue
            return f"the import could not be added: {type(e).__name__}: {e}"


_STOPPED, _NOT_RUNNING = object(), object()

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
        peak = rss_mb(os.getpid(), peak=True)
        if peak is not None:
            out.write(json.dumps({"peak_mb": peak}) + "\n")
            out.flush()
    except Exception as e:  # noqa: BLE001 -- the parent shows the message as the job's failure
        out.write(json.dumps({"stage": "failed", "error": f"{type(e).__name__}: {e}"}) + "\n")
        out.flush()
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
