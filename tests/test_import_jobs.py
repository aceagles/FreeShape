"""I4.3: the Import job queue (freeshape/importjob.py: MemoryJobStore, JobRunner; the /import-jobs routes of serve),
folder mode: a list in memory, one job at a time, oldest first, progress and state sent to the Document's sockets,
cancel of a queued and of a running job. Jobs run for real (a child process, on the generated repeated-parts file).
The hosted twin, with the table, the advisory lock and a restart, is tests/test_hosted_import_jobs.py."""
import asyncio
import http.client
import json
import os
import time

import aiohttp
import pytest

from freeshape import importjob as J
from test_serve_import import OCTET, _open, _outputs, root  # noqa: F401  (root is a fixture)
from tests.fixtures import repeated_parts as RP

CLIENT = "client-aaaa1111"
NO_SOLID = b"ISO-10303-21;\nHEADER;\nENDSEC;\nEND-ISO-10303-21;\n"     # a STEP file the job fails on


@pytest.fixture(scope="module")
def step_bytes(tmp_path_factory):
    with open(RP.build(tmp_path_factory.mktemp("fixture") / "repeated.step"), "rb") as fh:
        return fh.read()


def _call(r, method, path, body=None, data=None, ctype=None):
    c = http.client.HTTPConnection("127.0.0.1", r.port, timeout=120)
    try:
        payload = json.dumps(body).encode() if body is not None else data
        c.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
        c.putheader("Host", f"127.0.0.1:{r.port}")
        c.putheader("X-Client-Id", CLIENT)
        if ctype or body is not None:
            c.putheader("Content-Type", ctype or "application/json")
        if payload is not None:
            c.putheader("Content-Length", str(len(payload)))
        c.endheaders(payload)
        resp = c.getresponse()
        raw = resp.read()
        return resp.status, (json.loads(raw) if raw and resp.getheader("Content-Type", "").startswith("application/json")
                             else raw)
    finally:
        c.close()


def _upload(r, doc, data, name="repeated.step"):
    status, out = _call(r, "POST", f"/documents/{doc}/uploads", {"name": name, "size": len(data)})
    assert status == 200, out
    cb = out["chunk_bytes"]
    for n in range(-(-len(data) // cb)):
        assert _call(r, "PUT", f"/documents/{doc}/uploads/{out['upload']}/{n}", data=data[n * cb:(n + 1) * cb],
                     ctype=OCTET)[0] == 200
    status, done = _call(r, "POST", f"/documents/{doc}/uploads/{out['upload']}/complete", {})
    assert status == 200, done
    return done["blob"]


def _post_job(r, doc, blob, name="repeated.step", tab="T1", expect=200):
    status, out = _call(r, "POST", f"/documents/{doc}/tabs/{tab}/import-jobs", {"blob": blob, "name": name})
    assert status == expect, (status, out)
    return out


def _jobs(r, doc):
    status, out = _call(r, "GET", f"/documents/{doc}/import-jobs")
    assert status == 200, out
    return {j["id"]: j for j in out["jobs"]}


def _wait(r, doc, ids, states, timeout=240):
    """Poll until every job in `ids` is in one of `states`; the sampled lists, to check one runs at a time."""
    deadline, seen = time.monotonic() + timeout, []
    while time.monotonic() < deadline:
        jobs = _jobs(r, doc)
        seen.append(jobs)
        if all(jobs[i]["state"] in states for i in ids):
            return jobs, seen
        time.sleep(0.2)
    raise AssertionError(f"jobs not in {states} in time: {[(j['state'], j['stage']) for j in jobs.values()]}")


# ------------------------------------------------------------------------------------------ the store, no server

def test_the_store_takes_the_oldest_queued_job_and_a_retry_goes_to_the_back():
    clock = iter(range(1, 1000))
    s = J.MemoryJobStore(clock=lambda: next(clock))
    a, b, c = (s.add("d", "T1", "me", f"{n}.step", "k" * 64) for n in "abc")
    assert [j["state"] for j in s.list("d")] == ["queued"] * 3 and s.list("other") == []
    assert s.claim()["id"] == a["id"] and s.get(a["id"])["state"] == "running" and s.get(a["id"])["started"]
    assert s.cancel(b["id"])["state"] == "cancelled"
    assert s.finish(a["id"], J.FAILED, "boom")["reason"] == "boom"
    assert s.finish(a["id"], J.DONE) is None                       # only a running job finishes
    assert s.retry(a["id"])["state"] == "queued"
    assert s.claim()["id"] == c["id"]                              # c was queued before a's retry
    assert s.claim()["id"] == a["id"] and s.claim() is None
    assert s.fail_running("restart")[0]["state"] == "failed" and s.retry(c["id"])["state"] == "queued"
    assert s.retry(c["id"])["state"] == "queued" and s.retry("nope") is None


def test_progress_is_shown_at_most_twice_a_second_and_a_state_change_at_once():
    s = J.MemoryJobStore()
    now = [0.0]
    seen = []

    class Fake:
        def __init__(self, blob, store, budget, filename=None):
            self.report = None

        def start(self):
            return self

        def cancel(self):
            pass

        def wait(self):
            for i in range(100):                                   # 100 lines over 5 s of the fake clock
                now[0] += 0.05
                self.report({"stage": "meshes", "done": i + 1, "total": 100})
            return J.ImportResult("done", entry={"parts": []}, meshes=["m"], model_diag=1.0)

    runner = J.JobRunner(s, lambda job: None, seen.append, clock=lambda: now[0], job_class=Fake)
    job = s.add("d", "T1", "me", "a.step", "k" * 64)
    runner._run(s.claim())
    states = [(j["state"], j["done"]) for j in seen]
    assert states[0][0] == "running" and states[-1] == ("done", 100)
    shown = [j for j in seen if j["state"] == "running" and j["stage"]]
    assert 9 <= len(shown) <= 10                                   # 5 s of lines, one shown per 0.5 s
    assert s.result(job["id"]) == {"entry": {"parts": []}, "meshes": ["m"], "model_diag": 1.0, "written": []}


# ------------------------------------------------------------------------------------------ the routes

def test_two_jobs_posted_together_run_one_after_the_other(root, step_bytes):
    r, doc, _ = _open(root)
    blob = _upload(r, doc, step_bytes)
    first = _post_job(r, doc, blob)
    second = _post_job(r, doc, blob, name="again.step")
    assert first["state"] in ("queued", "running") and first["tab"] == "T1" and first["blob"] == blob
    assert first["name"] == "repeated.step" and first["person"] == "local" and first["document"] == doc
    jobs, seen = _wait(r, doc, [first["id"], second["id"]], ("done",))
    for sample in seen:                                            # never two running; the second waits for the first
        assert sum(j["state"] == "running" for j in sample.values()) <= 1
    assert any(s[first["id"]]["state"] == "running" and s[second["id"]]["state"] == "queued" for s in seen)
    a, b = jobs[first["id"]], jobs[second["id"]]
    assert a["started"] <= a["ended"] <= b["started"] <= b["ended"]
    assert a["stage"] == "done" and a["done"] == a["total"] > 0
    result = r.server._jobs.result(a["id"])
    assert result["meshes"] and result["entry"]["parts"] and result["model_diag"] > 0     # kept for I4.4


def test_a_websocket_client_gets_import_job_events_ending_in_done_at_most_twice_a_second(root, step_bytes):
    r, doc, _ = _open(root)
    blob = _upload(r, doc, step_bytes)

    async def go():
        events = []
        async with aiohttp.ClientSession() as s, \
                s.ws_connect(f"http://127.0.0.1:{r.port}/ws?client={CLIENT}&document={doc}") as ws:
            await asyncio.wait_for(ws.receive(), 30)                                # hello
            job = await asyncio.get_running_loop().run_in_executor(None, _post_job, r, doc, blob)
            while True:
                msg = await asyncio.wait_for(ws.receive(), 240)
                data = json.loads(msg.data)
                if data.get("type") == "import_job":
                    events.append((time.monotonic(), data))
                    if data["job"]["state"] == "done":
                        return job, events
    job, events = asyncio.run(go())
    assert {d["job"]["id"] for _, d in events} == {job["id"]} and events[-1][1]["document"] == doc
    states = [d["job"]["state"] for _, d in events]
    assert states[-1] == "done" and "running" in states and states.count("done") == 1
    running = [t for t, d in events if d["job"]["state"] == "running"]
    assert len(running) >= 2
    assert all(sum(t <= u < t + 1.0 for u in running) <= 2 for t in running), running


def test_cancel_a_queued_and_a_running_job(root, step_bytes):
    r, doc, _ = _open(root)
    blob = _upload(r, doc, step_bytes)
    first, second, third = (_post_job(r, doc, blob, name=f"{n}.step") for n in "abc")
    _wait(r, doc, [first["id"]], ("running",))
    status, out = _call(r, "POST", f"/documents/{doc}/import-jobs/{third['id']}/cancel", {})
    assert status == 200 and out["state"] == "cancelled" and out["ended"], out        # queued
    status, out = _call(r, "POST", f"/documents/{doc}/import-jobs/{first['id']}/cancel", {})
    assert status == 200 and out["state"] == "cancelled", out                          # running
    jobs, _ = _wait(r, doc, [second["id"]], ("running", "done"))                       # the queue moved on
    _wait(r, doc, [second["id"]], ("done",))
    assert jobs[first["id"]]["state"] == "cancelled" == _jobs(r, doc)[third["id"]]["state"]
    assert r.server._jobs.result(first["id"]) is None
    status, out = _call(r, "POST", f"/documents/{doc}/import-jobs/{second['id']}/cancel", {})
    assert status == 200 and out["state"] == "done"                                    # an ended job is left as it is
    assert _call(r, "POST", f"/documents/{doc}/import-jobs/{'0' * 16}/cancel", {})[0] == 404


def test_a_cancelled_job_is_retried_from_the_blob_it_kept_and_a_running_one_is_not(root, step_bytes):
    r, doc, _ = _open(root)
    blob = _upload(r, doc, step_bytes)
    job = _post_job(r, doc, blob)
    _wait(r, doc, [job["id"]], ("running",))
    assert _call(r, "POST", f"/documents/{doc}/import-jobs/{job['id']}/retry", {})[0] == 409
    _call(r, "POST", f"/documents/{doc}/import-jobs/{job['id']}/cancel", {})
    _wait(r, doc, [job["id"]], ("cancelled",))
    status, out = _call(r, "POST", f"/documents/{doc}/import-jobs/{job['id']}/retry", {})
    assert status == 200 and out["state"] in ("queued", "running") and out["blob"] == blob and not out["ended"]
    jobs, _ = _wait(r, doc, [job["id"]], ("done",))
    assert jobs[job["id"]]["reason"] == ""


def test_a_blob_the_document_does_not_hold_and_a_bad_body_are_refused(root):
    r, doc, _ = _open(root)
    assert _post_job(r, doc, "ab" * 32, expect=400)
    assert _post_job(r, doc, "nothex", expect=400)
    assert _call(r, "POST", f"/documents/{doc}/tabs/T1/import-jobs", {"blob": "ab" * 32})[0] == 400
    assert _call(r, "POST", f"/documents/{doc}/tabs/NOPE/import-jobs", {"blob": "ab" * 32, "name": "a.step"})[0] == 404
    assert _jobs(r, doc) == {}


# ------------------------------------------------------------------------------------------ cancel of a failed job (I4.6)

def test_the_store_cancels_a_failed_job_and_a_retry_from_cancelled_queues_it_again():
    s = J.MemoryJobStore()
    a = s.add("d", "T1", "me", "a.step", "k" * 64)
    s.claim()
    s.finish(a["id"], J.FAILED, "boom")
    out = s.cancel(a["id"])
    assert out["state"] == "cancelled" and out["reason"] == J.CANCEL_REASON and out["ended"]
    assert s.retry(a["id"])["state"] == "queued"
    b = s.add("d", "T1", "me", "b.step", "k" * 64)
    assert s.claim()["id"] == a["id"]
    s.finish(a["id"], J.DONE, "", {"entry": {}})
    assert s.cancel(a["id"])["state"] == "done"                     # done and cancelled are left as they are
    assert s.cancel(b["id"])["state"] == "cancelled" and s.cancel(b["id"])["state"] == "cancelled"


def test_cancel_of_a_failed_job_makes_it_cancelled_and_retry_still_runs_it(root):
    r, doc, _ = _open(root)
    blob = _upload(r, doc, NO_SOLID, name="empty.step")
    job = _post_job(r, doc, blob, name="empty.step")
    jobs, _ = _wait(r, doc, [job["id"]], ("failed",))
    status, out = _call(r, "POST", f"/documents/{doc}/import-jobs/{job['id']}/cancel", {})
    assert status == 200 and out["state"] == "cancelled", out
    assert _jobs(r, doc)[job["id"]]["state"] == "cancelled"
    status, out = _call(r, "POST", f"/documents/{doc}/import-jobs/{job['id']}/retry", {})
    assert status == 200 and out["state"] in ("queued", "running"), out
    jobs, _ = _wait(r, doc, [job["id"]], ("failed", "cancelled"))
    assert jobs[job["id"]]["state"] == "failed"                     # it ran again: the cancel did not stick to it


# ------------------------------------------------------------------------------------------ landing (I4.4)

def test_a_done_job_lands_as_an_import_feature_that_builds_without_reading_the_step_and_undo_removes_it(root, step_bytes):
    r, doc, _ = _open(root)
    blob = _upload(r, doc, step_bytes)
    before = _outputs(r, doc)
    job = _post_job(r, doc, blob)
    jobs, _ = _wait(r, doc, [job["id"]], ("done", "failed"))
    assert jobs[job["id"]]["state"] == "done", jobs[job["id"]]
    after = _outputs(r, doc)
    assert len(after.features) == len(before.features) + 1
    made = after.features[-1]
    assert made.type == "import" and made.error is None, made
    assert sum(p.id.startswith(made.id + "/") for p in after.parts) == 240
    assert r.server._test_counters()["documents"][doc]["step_reads"] == 0
    status, out = _call(r, "POST", f"/documents/{doc}/tabs/T1/edit", {"op": "undo"})
    assert status == 200, out
    assert [f.id for f in _outputs(r, doc).features] == [f.id for f in before.features]


# ------------------------------------------------------------------------------ a landing closes what it had to open

def _is_open(r, doc):
    status, out = _call(r, "GET", "/documents")
    assert status == 200, out
    rows = out["documents"] if isinstance(out, dict) else out
    return next(x for x in rows if x["id"] == doc)["open"]


def _wait_done(r, doc, job, timeout=240):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        now = next(j for j in r.server._jobs.list(doc) if j["id"] == job)
        if now["state"] in ("done", "failed"):
            return now
        time.sleep(0.2)
    raise AssertionError("the job did not finish in time")


def test_a_job_that_lands_into_a_closed_document_closes_it_again_with_the_import_saved(root, step_bytes, monkeypatch):
    monkeypatch.setenv("FREESHAPE_TEST", "1")
    monkeypatch.setenv("FS_IMPORT_JOB_DELAY", "4")          # the close is made before the job lands
    r, doc, _ = _open(root)
    before = [f.id for f in _outputs(r, doc).features]
    blob = _upload(r, doc, step_bytes)
    job = _post_job(r, doc, blob)
    assert _call(r, "POST", f"/documents/{doc}/close", {})[0] == 200
    assert not _is_open(r, doc)
    assert _wait_done(r, doc, job["id"])["state"] == "done"
    assert not _is_open(r, doc)                         # it opened the Document to land, and closed it again
    r.ok("POST", f"/documents/{doc}/open")
    assert r.server.wait_loaded(doc)
    after = _outputs(r, doc).features
    assert [f.type for f in after[len(before):]] == ["import"] and after[-1].error is None


def test_a_job_that_lands_while_the_document_is_open_leaves_it_open(root, step_bytes):
    r, doc, _ = _open(root)
    job = _post_job(r, doc, _upload(r, doc, step_bytes))
    assert _wait_done(r, doc, job["id"])["state"] == "done"
    assert _is_open(r, doc)
    assert _outputs(r, doc).features[-1].type == "import"


def test_an_idle_close_after_a_job_lands_keeps_the_import_in_the_document_a_reopen_reads(root, step_bytes):
    """Folder mode: a job that lands into a Document with nothing unsaved saves it, so "done" means a reopen shows the
    import. The idle close only autosaves; before this the import was left in the autosave and a reopen lost it."""
    r, doc, _ = _open(root)
    job = _post_job(r, doc, _upload(r, doc, step_bytes))
    assert _wait_done(r, doc, job["id"])["state"] == "done"
    r.server.expire_idle_now()                              # the idle timer runs out straight after the landing
    assert not _is_open(r, doc)
    opened = r.ok("POST", f"/documents/{doc}/open")
    assert r.server.wait_loaded(doc)
    assert _outputs(r, doc).features[-1].type == "import"
    assert opened["autosave"] is None                       # saved: nothing left to recover


def test_a_job_that_lands_into_a_document_with_unsaved_edits_does_not_save_them(root, step_bytes):
    """A landing saves only a Document with nothing unsaved: someone's unsaved edit is never written for them. The
    import joins it in the session, as a client's edit would (the idle close autosaves both when serve has a data
    directory; this bed has none)."""
    r, doc, folder = _open(root)

    def files():
        return {n: open(os.path.join(folder, n), "rb").read() for n in sorted(os.listdir(folder))
                if n.endswith(".fshape") or n == "document.json"}
    before = files()
    r.ok("POST", f"/documents/{doc}/tabs/T1/edit", {"op": "set_param", "feature": "F2", "key": "depth", "value": 30.0})
    job = _post_job(r, doc, _upload(r, doc, step_bytes))
    assert _wait_done(r, doc, job["id"])["state"] == "done"
    assert _outputs(r, doc).features[-1].type == "import"   # landed in the session
    r.server.expire_idle_now()
    assert not _is_open(r, doc)
    assert files() == before                                # neither the edit nor the import was saved


# ------------------------------------------------------------------------------ the idle close and a slow store

def _open_short_idle(root, ttl):
    """A served Bracket whose idle timer runs out after `ttl` seconds: (r, doc)."""
    r = root()
    r.server.clients.ttl = ttl
    doc, _ = r.bracket()
    r.ok("POST", f"/documents/{doc}/open")
    assert r.server.wait_loaded(doc)
    return r, doc


def test_the_idle_timer_leaves_a_document_with_a_running_job_open_and_closes_it_after_the_job_lands(
        root, step_bytes, monkeypatch):
    monkeypatch.setenv("FREESHAPE_TEST", "1")
    monkeypatch.setenv("FS_IMPORT_JOB_DELAY", "6")
    r, doc = _open_short_idle(root, 1.5)
    blob = _upload(r, doc, step_bytes)
    r.ok("POST", f"/documents/{doc}/open")                  # opening again starts the idle timer again
    job = _post_job(r, doc, blob)
    deadline, samples = time.monotonic() + 240, 0
    while time.monotonic() < deadline:
        assert _is_open(r, doc), samples                    # the timer ran out several times meanwhile
        now = _jobs(r, doc)[job["id"]]
        samples += 1
        if now["state"] not in ("queued", "running"):
            break
        time.sleep(0.2)
    assert now["state"] == "done", now
    assert samples > 20
    # The short idle timer may have closed the Document since the job landed: reopen before reading it.
    r.ok("POST", f"/documents/{doc}/open")
    assert r.server.wait_loaded(doc)
    assert _outputs(r, doc).features[-1].type == "import"
    deadline = time.monotonic() + 30
    while _is_open(r, doc) and time.monotonic() < deadline:
        time.sleep(0.2)
    assert not _is_open(r, doc)                             # the timer closes it once the job has landed


def test_a_job_whose_results_cannot_be_stored_fails_with_a_reason_after_a_close_and_a_reopen(
        root, step_bytes, monkeypatch):
    """The hosted bed's hang, in folder mode: storing the results takes 2 minutes (24 blobs, 5 s each) and the limit is
    6 s; the Document is closed while the job stores and opened again."""
    monkeypatch.setenv("FREESHAPE_TEST", "1")
    monkeypatch.setenv("FS_IMPORT_COMMIT_DELAY", "5")
    monkeypatch.setenv("FS_IMPORT_COMMIT_TIMEOUT", "6")
    r, doc, _ = _open(root)
    before = [f.id for f in _outputs(r, doc).features]
    job = _post_job(r, doc, _upload(r, doc, step_bytes))
    deadline = time.monotonic() + 240
    while _jobs(r, doc)[job["id"]]["stage"] != "storing" and time.monotonic() < deadline:
        time.sleep(0.1)
    assert _call(r, "POST", f"/documents/{doc}/close", {})[0] == 200
    now = _jobs(r, doc)[job["id"]]                          # listed although the Document is closed
    assert now["state"] == "running" and now["stage"] == "storing" and now["total"] == 24, now
    r.ok("POST", f"/documents/{doc}/open")
    assert r.server.wait_loaded(doc)
    ended = _wait_done(r, doc, job["id"], timeout=60)
    assert ended["state"] == "failed" and "could not be stored" in ended["reason"], ended
    assert "longer than 6 s" in ended["reason"], ended
    assert [f.id for f in _outputs(r, doc).features] == before


def test_the_job_list_answers_for_a_closed_document_and_404_for_an_unknown_one(root, step_bytes):
    r, doc, _ = _open(root)
    job = _post_job(r, doc, _upload(r, doc, step_bytes))
    assert _wait_done(r, doc, job["id"])["state"] == "done"
    assert _call(r, "POST", f"/documents/{doc}/close", {})[0] == 200
    assert not _is_open(r, doc)
    assert _jobs(r, doc)[job["id"]]["state"] == "done"
    assert not _is_open(r, doc)                             # listing does not open it
    assert _call(r, "GET", "/documents/nosuchdocument/import-jobs")[0] == 404
