"""I4.3: the Import job queue under `serve --hosted`: jobs are rows of `import_job`, one runs at a time per host under a
Postgres advisory lock, every change goes to the Document's sockets (progress at most twice a second), a viewer may
list but not start or cancel, and a job running when serve is killed is failed at the next start and retried from the
blob it kept. Runs serve in dev identity mode on the Hosted fixture of test_serve_hosted."""
import asyncio
import json
import time
import uuid

import aiohttp
import pytest

from freeshape import importjob as J
from freeshape.hosted import db
from freeshape.hosted.jobs import PgJobStore
from test_hosted_uploads import OCTET, VIEWER, _call, _open
from test_serve_hosted import CLIENT, hosted  # noqa: F401  (hosted is a fixture)
from tests.fixtures import repeated_parts as RP

EDITOR = "editor@example.test"


@pytest.fixture(scope="module")
def step_bytes(tmp_path_factory):
    with open(RP.build(tmp_path_factory.mktemp("fixture") / "repeated.step"), "rb") as fh:
        return fh.read()


def _json(h, method, path, body=None, who=None):
    data = json.dumps(body if body is not None else {}).encode() if method == "POST" else None
    return _call(h, method, path, data, "application/json" if data is not None else None, who)


def _upload(h, doc, data, name="repeated.step"):
    status, out = _json(h, "POST", f"/documents/{doc}/uploads", {"name": name, "size": len(data)})
    assert status == 200, out
    cb = out["chunk_bytes"]
    for n in range(-(-len(data) // cb)):
        assert _call(h, "PUT", f"/documents/{doc}/uploads/{out['upload']}/{n}", data[n * cb:(n + 1) * cb], OCTET)[0] == 200
    status, done = _json(h, "POST", f"/documents/{doc}/uploads/{out['upload']}/complete", {})
    assert status == 200, done
    return done["blob"]


def _post_job(h, doc, blob, name="repeated.step", who=None, expect=200):
    status, out = _json(h, "POST", f"/documents/{doc}/tabs/T1/import-jobs", {"blob": blob, "name": name}, who)
    assert status == expect, (status, out)
    return out


def _jobs(h, doc, who=None):
    status, out = _json(h, "GET", f"/documents/{doc}/import-jobs", who=who)
    assert status == 200, out
    return {j["id"]: j for j in out["jobs"]}


def _wait(h, doc, ids, states, timeout=240):
    deadline, seen = time.monotonic() + timeout, []
    while time.monotonic() < deadline:
        jobs = _jobs(h, doc)
        seen.append(jobs)
        if all(jobs[i]["state"] in states for i in ids):
            return jobs, seen
        time.sleep(0.2)
    raise AssertionError(f"jobs not in {states} in time: {[(j['state'], j['stage']) for j in jobs.values()]}")


def test_two_jobs_posted_together_one_runs_and_one_waits_and_the_second_starts_after_the_first_ends(hosted, step_bytes):
    hosted.start()
    doc = _open(hosted)
    blob = _upload(hosted, doc, step_bytes)
    first = _post_job(hosted, doc, blob)
    second = _post_job(hosted, doc, blob, name="again.step")
    assert first["document"] == doc and first["tab"] == "T1" and first["blob"] == blob and first["created"]
    assert first["person"] == str(hosted.person)
    jobs, seen = _wait(hosted, doc, [first["id"], second["id"]], ("done",))
    for sample in seen:
        assert sum(j["state"] == "running" for j in sample.values()) <= 1
    assert any(s[first["id"]]["state"] == "running" and s[second["id"]]["state"] == "queued" for s in seen)
    a, b = jobs[first["id"]], jobs[second["id"]]
    assert a["started"] <= a["ended"] <= b["started"] <= b["ended"]
    assert a["stage"] == "done" and a["done"] == a["total"] > 0
    store = PgJobStore(lambda: db.connect(hosted.dsn), "any")
    result = store.result(a["id"])                                 # kept in the row, for I4.4 to apply
    assert result["meshes"] and result["entry"]["parts"] and result["model_diag"] > 0
    assert all(k in result for k in ("entry", "meshes", "model_diag", "written"))


def test_a_websocket_client_gets_import_job_events_ending_in_done_at_most_twice_a_second(hosted, step_bytes):
    hosted.start()
    doc = _open(hosted)
    blob = _upload(hosted, doc, step_bytes)

    async def go():
        events = []
        async with aiohttp.ClientSession() as s, \
                s.ws_connect(f"http://127.0.0.1:{hosted.port}/ws?client={CLIENT}&document={doc}") as ws:
            await asyncio.wait_for(ws.receive(), 30)
            job = await asyncio.get_running_loop().run_in_executor(None, _post_job, hosted, doc, blob)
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
    assert states[-1] == "done" and states[0] in ("queued", "running") and states.count("done") == 1
    running = [t for t, d in events if d["job"]["state"] == "running"]
    assert len(running) >= 2
    assert all(sum(t <= u < t + 1.0 for u in running) <= 2 for t in running), running


def test_cancel_a_queued_and_a_running_job_and_a_viewer_is_refused(hosted, step_bytes):
    hosted.start()
    doc = _open(hosted)
    hosted.grant(VIEWER, "view")
    hosted.grant(EDITOR, "edit")
    blob = _upload(hosted, doc, step_bytes)
    first, second, third = (_post_job(hosted, doc, blob, name=f"{n}.step") for n in "abc")
    _wait(hosted, doc, [first["id"]], ("running",))
    # a viewer sees the jobs but cannot queue, cancel or retry one
    assert first["id"] in _jobs(hosted, doc, VIEWER)
    assert _post_job(hosted, doc, blob, who=VIEWER, expect=403)
    for verb in ("cancel", "retry"):
        status, out = _json(hosted, "POST", f"/documents/{doc}/import-jobs/{third['id']}/{verb}", who=VIEWER)
        assert status == 403, (verb, out)
    assert _jobs(hosted, doc)[third["id"]]["state"] == "queued"
    # another editor may cancel a job they did not start
    status, out = _json(hosted, "POST", f"/documents/{doc}/import-jobs/{third['id']}/cancel", who=EDITOR)
    assert status == 200 and out["state"] == "cancelled" and out["ended"], out
    status, out = _json(hosted, "POST", f"/documents/{doc}/import-jobs/{first['id']}/cancel")
    assert status == 200 and out["state"] == "cancelled", out
    _wait(hosted, doc, [second["id"]], ("done",))
    jobs = _jobs(hosted, doc)
    assert jobs[first["id"]]["state"] == "cancelled" and jobs[third["id"]]["state"] == "cancelled"
    store = PgJobStore(lambda: db.connect(hosted.dsn), "any")
    assert store.result(first["id"]) is None and store.result(second["id"])["meshes"]


def test_a_job_running_when_serve_is_killed_is_failed_at_the_next_start_and_retry_runs_it_to_done(hosted, step_bytes):
    proc = hosted.start()
    doc = _open(hosted)
    blob = _upload(hosted, doc, step_bytes)
    job = _post_job(hosted, doc, blob)
    other = _post_job(hosted, doc, blob, name="waits.step")
    _wait(hosted, doc, [job["id"]], ("running",))
    proc.kill()
    proc.wait()
    # the table still says running (nothing has failed it yet) and the second job still waits
    assert {j["id"]: j["state"] for j in _list_db(hosted).values()} == {job["id"]: "running", other["id"]: "queued"}
    hosted.start()
    doc = _open(hosted)
    jobs = _jobs(hosted, doc)
    failed = jobs[job["id"]]
    assert failed["state"] == "failed" and failed["reason"] == J.RESTART_REASON and failed["ended"], failed
    assert failed["blob"] == blob                                   # the upload is still there
    # the job that was only queued runs by itself once serve is up; the failed one only when it is retried
    _wait(hosted, doc, [other["id"]], ("done",))
    status, out = _json(hosted, "POST", f"/documents/{doc}/import-jobs/{job['id']}/retry")
    assert status == 200 and out["state"] in ("queued", "running") and out["reason"] == "" and not out["ended"], out
    jobs, _ = _wait(hosted, doc, [job["id"]], ("done",))
    assert jobs[job["id"]]["done"] == jobs[job["id"]]["total"] > 0
    assert PgJobStore(lambda: db.connect(hosted.dsn), "any").result(job["id"])["meshes"]
    assert _json(hosted, "POST", f"/documents/{doc}/import-jobs/{job['id']}/retry")[0] == 409     # done: not again


def _list_db(h):
    with db.connect(h.dsn) as conn:
        return {str(r[0]): {"id": str(r[0]), "state": r[1]} for r in
                conn.execute("SELECT id, state FROM import_job ORDER BY created").fetchall()}


def test_the_host_advisory_lock_lets_one_import_run_per_host_and_a_dead_connection_frees_it(pg_dsn):
    with db.connect(pg_dsn) as conn:
        db.migrate(conn)
        person, doc = uuid.uuid4(), uuid.uuid4()
        conn.execute("INSERT INTO person (id, email, name) VALUES (%s, 'a@b.c', 'A')", (person,))
        conn.execute("INSERT INTO document (id, name, owner) VALUES (%s, 'd', %s)", (doc, person))
        conn.commit()
    one = PgJobStore(lambda: db.connect(pg_dsn), "host-a")
    twin = PgJobStore(lambda: db.connect(pg_dsn), "host-a")        # a second serve process of the same host
    other = PgJobStore(lambda: db.connect(pg_dsn), "host-b")
    a, b, c = (one.add(doc, "T1", "p", f"{n}.step", "k" * 64) for n in "abc")
    assert one.claim()["id"] == a["id"]
    assert twin.claim() is None                                    # host-a is busy, though jobs are queued
    assert other.claim()["id"] == b["id"]                          # another host is not
    one.finish(a["id"], J.DONE, "", {"x": 1})
    one.release()
    assert twin.claim()["id"] == c["id"]
    twin._lock_conn.close()                                        # the process died: the lock goes with its connection
    twin._lock_conn = None
    assert one.claim() is None                                     # nothing queued
    assert [j["state"] for j in one.fail_running("restart")] == ["failed"]    # host-a's running job, c; not host-b's
    assert one.get(b["id"])["state"] == "running" and other.fail_running("r")[0]["id"] == b["id"]
    assert one.retry(c["id"])["state"] == "queued" and one.cancel(c["id"])["state"] == "cancelled"
    other.release()


def test_cancel_of_a_failed_job_makes_it_cancelled_for_everyone_and_retry_still_runs_it(hosted):
    hosted.start()
    doc = _open(hosted)
    blob = _upload(hosted, doc, b"ISO-10303-21;\nHEADER;\nENDSEC;\nEND-ISO-10303-21;\n", name="empty.step")
    job = _post_job(hosted, doc, blob, name="empty.step")
    _wait(hosted, doc, [job["id"]], ("failed",))
    status, out = _json(hosted, "POST", f"/documents/{doc}/import-jobs/{job['id']}/cancel")
    assert status == 200 and out["state"] == "cancelled", out
    assert _list_db(hosted)[job["id"]]["state"] == "cancelled"     # in the table: gone for everyone on reload
    status, out = _json(hosted, "POST", f"/documents/{doc}/import-jobs/{job['id']}/retry")
    assert status == 200 and out["state"] in ("queued", "running"), out
    jobs, _ = _wait(hosted, doc, [job["id"]], ("failed", "cancelled"))
    assert jobs[job["id"]]["state"] == "failed"
    store = PgJobStore(lambda: db.connect(hosted.dsn), "any")
    assert store.cancel(job["id"])["state"] == "cancelled" and store.retry(job["id"])["state"] == "queued"
