"""I4.2: the Import job runs in its own process (python -m freeshape.importjob), reports progress, keeps to a memory
budget and can be cancelled. On the repeated-parts fixture (240 parts, 12 distinct geometries) it writes an Import
feature's stored build and one display mesh per geometry, named as a tab of the import's own size asks for them."""
import os
import shutil
import threading
import time

import pytest

from freeshape import blobstore
from freeshape import display as D
from freeshape import importjob as J
from freeshape import kernel as K
from freeshape.document import PartStudioDoc
from freeshape.engine.encode import Encoder
from tests.fixtures import repeated_parts as RP

FILENAME = "repeated.step"


def _doc_folder(root, step):
    """A tab folder holding the fixture as an uploaded blob: (folder, ImportStore, STEP blob key)."""
    os.makedirs(root, exist_ok=True)
    blobs = blobstore.BlobStore(os.path.join(root, "blobs"))
    with open(step, "rb") as fh:
        key = blobs.put(fh.read())
    return root, J.ImportStore(blobs, blobstore.BlobStore(os.path.join(root, "display-cache"))), key


def _children():
    """pids of this process's live child processes running the import job."""
    out = []
    for name in os.listdir("/proc"):
        if not name.isdigit():
            continue
        try:
            with open(f"/proc/{name}/status") as fh:
                status = fh.read()
            with open(f"/proc/{name}/cmdline", "rb") as fh:
                cmd = fh.read()
        except OSError:
            continue
        ppid = next((int(ln.split()[1]) for ln in status.splitlines() if ln.startswith("PPid:")), None)
        zombie = "\nState:\tZ" in status
        if b"freeshape.importjob" in cmd and not zombie and ppid == os.getpid():
            out.append(int(name))
    return out


def _gone(pid):
    return not os.path.exists(f"/proc/{pid}") or "\nState:\tZ" in open(f"/proc/{pid}/status").read()


@pytest.fixture(scope="module")
def step(tmp_path_factory):
    return str(RP.build(tmp_path_factory.mktemp("fixture") / FILENAME))


@pytest.fixture(scope="module")
def done(step, tmp_path_factory):
    """The job run to its end on the fixture: (folder, store, STEP key, result, progress lines)."""
    folder, store, key = _doc_folder(str(tmp_path_factory.mktemp("doc")), step)
    lines = []
    res = J.run(key, store, budget_mb=2500, report=lines.append, filename=FILENAME)
    return folder, store, key, res, lines


def test_the_job_ends_done_and_its_build_opens_without_the_step_file(done, monkeypatch):
    folder, store, key, res, _lines = done
    assert res.state == "done", res.error
    assert not _children()
    assert len(res.entry["parts"]) == 240 and len(res.entry["bases"]) == 12
    assert all(store.blobs.has(k) for k in res.entry["bases"])
    os.remove(os.path.join(folder, "blobs", key))                  # the STEP file is gone
    reads = []
    for name in ("import_step_with_colors", "_import_step_with_colors", "import_step"):
        real = getattr(K, name)
        monkeypatch.setattr(K, name, lambda *a, _r=real, **k: reads.append(a) or _r(*a, **k))
    doc = PartStudioDoc()
    doc.path = os.path.join(folder, "s.fshape")                     # its blobs are the job's store
    f = doc.make_feature("import")
    f["params"] = {"blob": key, "filename": FILENAME}
    doc.python_builds[f["id"]] = res.entry                          # what set_stored_build hands a feature
    doc.add_feature(f)
    assert not doc.errors, doc.errors
    assert not reads
    parts = list(doc.state.parts.values())
    assert len(parts) == 240
    assert len({blobstore.geometry_key(p.shape.Located(K.TopLoc_Location())) for p in parts}) == 12


def test_one_mesh_block_per_geometry_under_the_keys_a_tab_of_the_imports_size_asks_for(done):
    folder, store, key, res, _lines = done
    doc = PartStudioDoc()
    doc.path = os.path.join(folder, "s2.fshape")
    f = doc.make_feature("import")
    f["params"] = {"blob": key, "filename": FILENAME}
    doc.python_builds[f["id"]] = res.entry
    doc.add_feature(f)
    parts = list(doc.state.parts.values())
    enc = Encoder()
    enc.set_model([p.shape for p in parts])                         # as StudioTab.outputs does for an empty tab
    want = set()
    for p in parts:
        dp, _block = enc.display_part(p, known=want)
        want.add(dp.mesh)
    assert len(want) == 12
    assert res.model_diag == enc.model_diag
    assert set(res.meshes) == want
    for k in want:
        m = D.decode_mesh(store.display.get(k, verify=False))
        assert len(m.tris) > 0


def test_progress_arrives_in_stage_order_and_ends_with_done_equal_to_total(done):
    _folder, _store, _key, res, lines = done
    child = [ln for ln in lines if ln["stage"] != J.STORING]
    stages = [ln["stage"] for ln in child]
    order = [J.STAGES.index(s) for s in stages]
    assert order == sorted(order) and set(stages) == set(J.STAGES)
    assert child[-1]["stage"] == "done" and child[-1]["done"] == child[-1]["total"] == 240
    assert all(0 <= ln["done"] <= ln["total"] for ln in lines)
    # then the parent stores the blobs, one progress line per blob: 12 BREPs and 12 meshes
    storing = lines[len(child):]
    assert storing and all(ln["stage"] == J.STORING for ln in storing)
    assert [ln["done"] for ln in storing] == list(range(25)) and {ln["total"] for ln in storing} == {24}


def test_a_store_that_stops_answering_fails_the_job_within_the_commit_timeout(step, tmp_path, monkeypatch):
    """The hosted test bed: the object store could not place writes, so each put took minutes and the job stayed
    "running" at the child's last progress for ever. The commit now has a time limit and says how far it got; the
    blobs it put are removed once the stuck put returns, and a cancel meanwhile does not wait for the put."""
    monkeypatch.setattr(J, "COMMIT_TIMEOUT_S", 3.0)
    _folder, store, key = _doc_folder(str(tmp_path), step)
    before = (store.blobs.keys(), store.display.keys())
    real, release, stuck = store.display.put, threading.Event(), threading.Event()

    def put(data, key=None):
        if len(store.display.keys()) >= 2:          # two meshes go in, then the store stops answering
            stuck.set()
            release.wait(120)
        return real(data, key=key)
    store.display.put = put
    lines = []
    job = J.ImportJob(key, store, budget_mb=2500, filename=FILENAME, report=lines.append).start()
    got = []
    waiter = threading.Thread(target=lambda: got.append(job.wait()))
    t0 = time.monotonic()
    waiter.start()
    assert stuck.wait(120), "the commit never reached the stuck put"
    t1 = time.monotonic()
    job.cancel()                                     # returns at once although a put is in progress
    assert time.monotonic() - t1 < 1.0
    waiter.join(30)
    assert got, "wait() did not return while the store was stuck"
    res = got[0]
    assert res.state == "cancelled"                  # the cancel came first
    release.set()
    _until(lambda: (store.blobs.keys(), store.display.keys()) == before, "the blobs the job put were removed")
    assert not _children() and time.monotonic() - t0 < 150

    # and without a cancel: failed, past the limit, with the reason naming how far it got
    release.clear()
    stuck.clear()
    job = J.ImportJob(key, store, budget_mb=2500, filename=FILENAME, report=lines.append).start()
    t0 = time.monotonic()
    waiter = threading.Thread(target=lambda: got.append(job.wait()))
    waiter.start()
    assert stuck.wait(120)
    waiter.join(30)
    res = got[-1]
    assert res.state == "failed", res
    assert "could not be stored" in res.error and "longer than 3 s" in res.error and "14 of 24 blobs" in res.error, res.error
    release.set()
    _until(lambda: (store.blobs.keys(), store.display.keys()) == before, "the blobs the job put were removed")
    _until(lambda: not os.path.exists(job._staging), "the staging folder was removed")


def _until(fn, what, timeout=30):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if fn():
            return
        time.sleep(0.1)
    raise AssertionError(f"not in time: {what}")


def test_the_runner_fails_a_job_whose_run_raised_and_keeps_taking_jobs():
    store = J.MemoryJobStore()
    runner = J.JobRunner(store, lambda job: None, poll=0.05)
    real, calls = runner._run, []

    def run(job):
        calls.append(job["id"])
        if len(calls) == 1:
            raise RuntimeError("the store went away")
        store.finish(job["id"], J.DONE)
    runner._run = run
    runner.start()
    try:
        first = store.add("doc", "T1", "me", "a.step", "0" * 64)
        _until(lambda: store.get(first["id"])["state"] == J.FAILED, "the first job failed")
        assert "the store went away" in store.get(first["id"])["reason"]
        second = store.add("doc", "T1", "me", "b.step", "0" * 64)
        _until(lambda: store.get(second["id"])["state"] == J.DONE, "the runner took the next job")
    finally:
        runner.stop()


def test_over_budget_the_job_fails_with_the_budget_message_and_leaves_no_child(step, tmp_path):
    _folder, store, key = _doc_folder(str(tmp_path), step)
    before = (store.blobs.keys(), store.display.keys())
    t0 = time.monotonic()
    job = J.ImportJob(key, store, budget_mb=50, filename=FILENAME).start()
    res = job.wait()
    took = time.monotonic() - t0
    assert res.state == "failed" and res.error == "this import needs more than 50 MB of memory"
    assert took < 5, took                       # it passed 50 MB after it started, so within 5 s of passing it
    assert res.peak_mb > 50
    assert _gone(job.pid) and not _children()
    assert (store.blobs.keys(), store.display.keys()) == before


def test_peak_between_samples_still_fails_the_job_and_stores_nothing(step, tmp_path, monkeypatch):
    # One sample at start, then none before the child exits: only the child's own reported peak can catch this.
    monkeypatch.setattr(J, "WATCH_INTERVAL_S", 600)
    _folder, store, key = _doc_folder(str(tmp_path), step)
    before = (store.blobs.keys(), store.display.keys())
    job = J.ImportJob(key, store, budget_mb=50, filename=FILENAME).start()
    res = job.wait()
    assert res.state == "failed" and res.error == "this import needs more than 50 MB of memory"
    assert res.peak_mb > 50
    assert _gone(job.pid) and not _children()
    assert (store.blobs.keys(), store.display.keys()) == before


def test_cancel_mid_run_leaves_no_child_and_no_new_blob(step, tmp_path):
    _folder, store, key = _doc_folder(str(tmp_path), step)
    before = (store.blobs.keys(), store.display.keys())
    started = threading.Event()
    job = J.ImportJob(key, store, budget_mb=2500, filename=FILENAME,
                      report=lambda ln: ln["stage"] != "reading" and started.set())
    job.start()
    got = []
    waiter = threading.Thread(target=lambda: got.append(job.wait()))
    waiter.start()
    assert started.wait(120), "the job never got past reading"
    job.cancel()
    waiter.join(30)
    assert got and got[0].state == "cancelled"
    assert _gone(job.pid) and not _children()
    assert (store.blobs.keys(), store.display.keys()) == before


def test_cancel_while_results_are_stored_removes_what_the_job_put(step, tmp_path):
    _folder, store, key = _doc_folder(str(tmp_path), step)
    before = (store.blobs.keys(), store.display.keys())
    job = J.ImportJob(key, store, budget_mb=2500, filename=FILENAME)
    real = store.display.put
    puts = []

    def put(data, key=None):
        out = real(data, key=key)
        puts.append(key)
        if len(puts) == 3:
            threading.Thread(target=job.cancel).start()       # cancel() waits for this put, then removes them
            time.sleep(0.5)
        return out
    store.display.put = put
    res = job.start().wait()
    assert res.state == "cancelled"
    assert len(puts) == 3
    assert (store.blobs.keys(), store.display.keys()) == before
    assert not _children()


def test_a_blob_shared_with_something_else_is_kept_on_cancel(step, tmp_path):
    """A BREP blob that was in the store before the job (another tab's import of the same file) is not the job's
    to remove."""
    folder, store, key = _doc_folder(str(tmp_path / "a"), step)
    res = J.run(key, store, budget_mb=2500, filename=FILENAME)
    assert res.state == "done"
    other = str(tmp_path / "b")
    shutil.copytree(folder, other)
    shutil.rmtree(os.path.join(other, "display-cache"))
    store2 = J.ImportStore(blobstore.BlobStore(os.path.join(other, "blobs")),
                           blobstore.BlobStore(os.path.join(other, "display-cache")))
    job = J.ImportJob(key, store2, budget_mb=2500, filename=FILENAME)
    real = store2.display.put
    store2.display.put = lambda data, key=None: (real(data, key=key), job.cancel())[0]
    assert job.start().wait().state == "cancelled"
    assert all(store2.blobs.has(k) for k in res.entry["bases"])     # there before: kept
    assert store2.display.keys() == []


def test_a_missing_blob_fails_without_starting_a_child(tmp_path):
    store = J.ImportStore(blobstore.BlobStore(str(tmp_path / "blobs")), blobstore.BlobStore(str(tmp_path / "d")))
    res = J.run("0" * 64, store, budget_mb=100)
    assert res.state == "failed" and "cannot be read" in res.error
    assert not _children()


def test_the_budget_comes_from_config_import_memory_mb(tmp_path):
    from freeshape.hosted import config as C
    path = tmp_path / "hosted.toml"
    path.write_text("")
    assert C.load(path).import_memory_mb == J.IMPORT_MEMORY_MB == 3000
    path.write_text("import_memory_mb = 1200\n")
    assert C.load(path).import_memory_mb == 1200
    path.write_text("import_memory_mb = 0\n")
    with pytest.raises(C.ConfigError, match="import_memory_mb"):
        C.load(path)


def test_set_stored_build_reads_the_entry_from_a_build_blob_and_the_import_then_builds_without_the_step(done, monkeypatch):
    """I4.4: the landing's set_stored_build names the entry by blob (`build_blob`), so the edit stays small; sent
    before the add_feature, the Import builds from it. A key that is not a blob of the tab is refused."""
    import json
    from freeshape.engine import EngineError, InProcessEngine
    _folder, store, key, res, _lines = done
    entry_key = store.blobs.put(json.dumps(res.entry).encode("utf-8"))
    reads = []
    for name in ("import_step_with_colors", "_import_step_with_colors", "import_step"):
        real = getattr(K, name)
        monkeypatch.setattr(K, name, lambda *a, _r=real, **k: reads.append(a) or _r(*a, **k))
    eng = InProcessEngine(meshes=False)
    tab = eng.new_tab("studio", blobs=store.blobs)
    with pytest.raises(EngineError, match="build_blob"):
        eng.submit_edit(tab, {"op": "set_stored_build", "feature": "F1-abcd", "build_blob": "f" * 64})
    with pytest.raises(EngineError, match="build_blob"):
        eng.submit_edit(tab, {"op": "set_stored_build", "feature": "F1-abcd", "build_blob": "not a key"})
    eng.submit_edit(tab, {"op": "set_stored_build", "feature": "F1-abcd", "build_blob": entry_key})
    eng.submit_edit(tab, {"op": "add_feature", "feature": {"id": "F1-abcd", "type": "import", "name": "Import",
                                                           "suppressed": False,
                                                           "params": {"blob": key, "filename": FILENAME}}})
    out = eng.outputs(tab)
    assert [f.id for f in out.features] == ["F1-abcd"] and out.features[0].error is None
    assert len(out.parts) == 240 and not reads
