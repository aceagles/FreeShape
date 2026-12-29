"""Import jobs and the idle close, under `serve --hosted` (found benchmarking the large-assembly import on the hosted
test bed). A Document with an Import job queued or running is not closed by the idle timer: a person polling the job
over HTTP holds no socket on it. A job whose results cannot be stored (the bed's object store stopped placing writes,
so the job sat "running" at the child's last progress for ever) fails within the commit limit with a reason, and the
job list answers for a closed Document, so a poller sees it end.

FS_IMPORT_JOB_DELAY holds a done job before it lands; FS_IMPORT_COMMIT_DELAY slows each blob the job stores, as a
store that is slow to place writes would (both FREESHAPE_TEST=1 only); FS_IMPORT_COMMIT_TIMEOUT is the commit limit."""
import asyncio
import time

import aiohttp
import pytest

from test_hosted_import_jobs import _json, _upload, _jobs
from test_hosted_import_land import _head_tabs, _imports, _listed_open, _until
from test_hosted_uploads import _open
from test_serve_hosted import hosted  # noqa: F401  (hosted is a fixture)
from tests.fixtures import repeated_parts as RP

VIEWER = "viewer@example.test"
STRANGER = "stranger@example.test"


@pytest.fixture(scope="module")
def step_bytes(tmp_path_factory):
    with open(RP.build(tmp_path_factory.mktemp("fixture") / "repeated.step"), "rb") as fh:
        return fh.read()


async def _watched(h, doc, fn):
    """`fn()` (off the loop) while a socket is subscribed to `doc`, so the idle timer does not run meanwhile."""
    async with aiohttp.ClientSession() as s, \
            s.ws_connect(f"http://127.0.0.1:{h.port}/ws?client=client-idle0001&document={doc}") as ws:
        while (await ws.receive_json()).get("type") != "hello":
            pass
        return await asyncio.to_thread(fn)


def _post_job(h, doc, blob):
    status, out = _json(h, "POST", f"/documents/{doc}/tabs/T1/import-jobs", {"blob": blob, "name": "repeated.step"})
    assert status == 200, out
    return out


def test_the_idle_timer_leaves_a_document_with_a_running_job_open_and_closes_it_after_the_job_lands(
        hosted, step_bytes, monkeypatch):
    monkeypatch.setenv("FS_IMPORT_JOB_DELAY", "12")
    hosted.start("--client-expiry", "3")
    doc = _open(hosted)
    blob = asyncio.run(_watched(hosted, doc, lambda: _upload(hosted, doc, step_bytes)))   # an upload is slow here
    job = _post_job(hosted, doc, blob)                       # the socket has gone: the idle timer runs from now
    deadline, states = time.monotonic() + 240, []
    while time.monotonic() < deadline:
        assert _listed_open(hosted, doc), states             # the timer ran out several times meanwhile
        state = _jobs(hosted, doc)[job["id"]]["state"]
        states.append(state)
        if state not in ("queued", "running"):
            break
        time.sleep(0.3)
    assert state == "done", _jobs(hosted, doc)[job["id"]]
    assert len(states) > 30                                   # over 9 s of samples: three idle expiries at least
    assert len(_imports(_head_tabs(hosted)["T1"])) == 1
    _until(lambda: not _listed_open(hosted, doc), "the idle timer closed the Document after the job", timeout=30)


def test_a_job_whose_results_cannot_be_stored_fails_with_a_reason_after_a_close_and_a_reopen(
        hosted, step_bytes, monkeypatch):
    """The bed: the Document closed while the job ran, a script reopened it, and the job stayed "running" with no
    child process, because storing its results never ended. Here each blob takes 5 s (24 blobs: 2 minutes) and the
    limit is 8 s."""
    monkeypatch.setenv("FS_IMPORT_COMMIT_DELAY", "5")
    monkeypatch.setenv("FS_IMPORT_COMMIT_TIMEOUT", "8")
    hosted.start()
    doc = _open(hosted)
    blob = _upload(hosted, doc, step_bytes)
    job = _post_job(hosted, doc, blob)
    _until(lambda: _jobs(hosted, doc)[job["id"]]["stage"] == "storing", "the job stores its results")
    assert _json(hosted, "POST", f"/documents/{doc}/close", {})[0] == 200
    assert not _listed_open(hosted, doc)
    now = _jobs(hosted, doc)[job["id"]]                     # listed although the Document is closed
    assert now["state"] == "running" and now["stage"] == "storing" and now["total"] == 24, now
    assert _json(hosted, "POST", f"/documents/{doc}/open", {})[0] == 200
    t0 = time.monotonic()
    _until(lambda: _jobs(hosted, doc)[job["id"]]["state"] != "running", "the job ended", timeout=60)
    ended = _jobs(hosted, doc)[job["id"]]
    assert ended["state"] == "failed", ended
    assert "could not be stored" in ended["reason"] and "longer than 8 s" in ended["reason"], ended
    assert time.monotonic() - t0 < 60
    assert not _imports(_head_tabs(hosted)["T1"])
    assert _listed_open(hosted, doc)                         # the reopen keeps it open


def test_the_job_list_answers_for_a_closed_document_to_a_viewer_and_is_404_to_a_stranger(hosted, step_bytes):
    hosted.start()
    doc = _open(hosted)
    job = _post_job(hosted, doc, _upload(hosted, doc, step_bytes))
    _until(lambda: _jobs(hosted, doc)[job["id"]]["state"] == "done", "the job landed", timeout=240)
    assert _json(hosted, "POST", f"/documents/{doc}/close", {})[0] == 200
    assert not _listed_open(hosted, doc)
    hosted.grant(VIEWER, "view")
    assert _jobs(hosted, doc, VIEWER)[job["id"]]["state"] == "done"
    assert _json(hosted, "GET", f"/documents/{doc}/import-jobs", who=STRANGER)[0] == 404
    assert not _listed_open(hosted, doc)                     # listing does not open it
