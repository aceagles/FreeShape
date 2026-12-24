"""I7.5: an edit the server acknowledged survives a host restart. serve --hosted runs as a subprocess; an edit is
acknowledged over the socket and over HTTP, serve is killed with SIGKILL (no shutdown, no flush), and a new serve
over the same database and blobs shows the edit."""
import asyncio
import json

import aiohttp

from tests.test_serve_hosted import CLIENT, EDIT, Hosted, _next, hosted  # noqa: F401  (hosted is a fixture)

SECOND = {"op": "set_param", "feature": "F2", "key": "depth", "value": 17}


def _depth(hosted):
    """F2's depth in the newest Microversion's tab content, read from the database."""
    from freeshape.hosted import db
    with db.connect(hosted.dsn) as conn:
        row = conn.execute(
            "SELECT c.data FROM workspace w JOIN microversion m ON m.id = w.head "
            "JOIN tab_content c ON c.hash = (m.tabs ->> 'T1') WHERE w.document = %s", (hosted.document,)).fetchone()
    tab = json.loads(row[0])
    return next(f for f in tab["features"] if f["id"] == "F2")["params"]["depth"]


def test_an_acknowledged_edit_survives_sigkill_and_a_restart(hosted):
    proc = hosted.start()
    doc = str(hosted.document)
    assert hosted.request("POST", f"/documents/{doc}/open")[0] == 200
    before = hosted.microversions()

    async def go():
        async with aiohttp.ClientSession() as s, \
                s.ws_connect(f"http://127.0.0.1:{hosted.port}/ws?client={CLIENT}&document={doc}") as ws:
            await _next(ws, "hello")
            await ws.send_json({"type": "edit", "id": 1, "document": doc, "tab": "T1", "edit": EDIT})
            assert (await _next(ws, "edited"))["id"] == 1        # acknowledged: it must be durable now
    asyncio.run(asyncio.wait_for(go(), 120))
    status, body = hosted.request("POST", f"/documents/{doc}/tabs/T1/edit",
                                  {"X-Client-Id": CLIENT}, SECOND)                  # and one over HTTP
    assert status == 200, body

    proc.kill()                                                  # SIGKILL: nothing is flushed on the way out
    proc.wait(60)
    assert proc.returncode == -9
    assert hosted.microversions() == before + 2

    hosted.start()
    status, body = hosted.request("POST", f"/documents/{doc}/open")
    assert status == 200, body
    assert [t["id"] for t in json.loads(body)["tabs"]] == ["T1"]
    assert hosted.request("GET", f"/documents/{doc}/tabs/T1/outputs")[0] == 200     # the new serve rebuilds it
    assert _depth(hosted) == SECOND["value"]                     # the edit the old serve acknowledged is the head


def test_a_restart_with_no_edit_shows_the_import_alone(hosted):
    proc = hosted.start()
    before = hosted.microversions()
    proc.kill()
    proc.wait(60)
    hosted.start()
    assert hosted.request("POST", f"/documents/{hosted.document}/open")[0] == 200
    assert hosted.microversions() == before
