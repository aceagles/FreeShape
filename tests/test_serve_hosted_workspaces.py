"""Open sessions keyed by (Document, Workspace) under `serve --hosted` (I1.10): two Workspaces of one Document open as
two sessions, an edit in one changes its outputs and not the other's, and a socket hears only the Workspace it
subscribed to. No route makes a Workspace yet (PRD 2 S2), so `add_workspace` inserts the row at main's head."""
import asyncio
import json
import time
import uuid

import aiohttp

from freeshape.hosted import db
from test_serve_hosted import CLIENT, EDIT, _next, hosted  # noqa: F401  (hosted is a fixture)


def add_workspace(h, name):
    """A Workspace row of the Bracket Document at the current head of main."""
    with db.connect(h.dsn) as conn:
        head = conn.execute("SELECT head FROM workspace WHERE document = %s AND name = 'main'",
                            (h.document,)).fetchone()[0]
        conn.execute("INSERT INTO workspace (id, document, name, head) VALUES (%s, %s, %s, %s)",
                     (uuid.uuid4(), h.document, name, head))
        conn.commit()


def _open(h, doc, workspace=None):
    q = "" if workspace is None else f"?workspace={workspace}"
    status, body = h.request("POST", f"/documents/{doc}/open{q}")
    assert status == 200, body
    _loaded(h, doc, q)
    return json.loads(body)


def _loaded(h, doc, q, timeout=120):
    """Wait until no tab of the session is "loading" (I3.2: the tabs load after the open, and push `tabs` when ready)."""
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        status, body = h.request("GET", f"/documents/{doc}/tabs{q}")
        assert status == 200, body
        if all(t["state"] != "loading" for t in json.loads(body)["tabs"]):
            return
        time.sleep(0.1)
    raise AssertionError(f"still loading after {timeout} s")


def _outputs(h, doc, workspace):
    status, body = h.request("GET", f"/documents/{doc}/tabs/T1/outputs?workspace={workspace}")
    assert status == 200, body
    return body


def test_two_workspaces_open_as_two_sessions_and_an_edit_in_b_leaves_main_alone(hosted):
    add_workspace(hosted, "b")
    hosted.start()
    doc = str(hosted.document)
    assert _open(hosted, doc)["workspace"] == "main"
    assert _open(hosted, doc, "b")["workspace"] == "b"
    main_before, b_before = _outputs(hosted, doc, "main"), _outputs(hosted, doc, "b")
    assert main_before == b_before

    async def go():
        base = f"http://127.0.0.1:{hosted.port}/ws?client={CLIENT}&document={doc}"
        async with aiohttp.ClientSession() as s, s.ws_connect(base + "&workspace=b") as ws:
            hello = await _next(ws, "hello")
            assert hello["document"]["id"] == doc and hello["workspace"] == "b"
            await ws.send_json({"type": "edit", "id": 1, "document": doc, "workspace": "b", "tab": "T1", "edit": EDIT})
            changed = await _next(ws, "changed")
            assert changed["workspace"] == "b" and changed["rebuilt"] == ["T1"]
            edited = await _next(ws, "edited")
            assert edited["id"] == 1 and edited["workspace"] == "b"
    asyncio.run(asyncio.wait_for(go(), 120))
    assert _outputs(hosted, doc, "b") != b_before
    assert _outputs(hosted, doc, "main") == main_before                 # and the default is main
    status, body = hosted.request("GET", f"/documents/{doc}/tabs/T1/outputs")
    assert status == 200 and body == main_before
    with db.connect(hosted.dsn) as conn:
        heads = dict(conn.execute("SELECT name, head FROM workspace WHERE document = %s", (hosted.document,)))
    assert heads["main"] != heads["b"]


def test_a_socket_on_main_hears_nothing_of_an_edit_in_b_and_every_push_names_its_workspace(hosted):
    add_workspace(hosted, "b")
    hosted.start()
    doc = str(hosted.document)
    _open(hosted, doc)
    _open(hosted, doc, "b")

    async def go():
        base = f"http://127.0.0.1:{hosted.port}/ws?document={doc}"
        async with aiohttp.ClientSession() as s, s.ws_connect(f"{base}&client=mainmain1") as on_main, \
                s.ws_connect(f"{base}&workspace=b&client=bbbbbbb12") as on_b:
            assert (await _next(on_main, "hello"))["workspace"] == "main"
            assert (await _next(on_b, "hello"))["workspace"] == "b"
            await on_b.send_json({"type": "edit", "id": 1, "document": doc, "workspace": "b", "tab": "T1",
                                  "edit": EDIT})
            seen_b = []
            while True:
                msg = json.loads((await asyncio.wait_for(on_b.receive(), 60)).data)
                seen_b.append(msg)
                if msg["type"] == "edited":
                    break
            assert {m["type"] for m in seen_b} >= {"changed", "edited"}
            assert all(m["workspace"] == "b" and m["document"] == doc for m in seen_b), seen_b
            # main's socket was subscribed first and the edit is done: an edit in main now is the first thing it hears
            await on_main.send_json({"type": "edit", "id": 2, "document": doc, "tab": "T1",
                                     "edit": {**EDIT, "value": 14}})
            first = json.loads((await asyncio.wait_for(on_main.receive(), 60)).data)
            while first["type"] == "presence":                   # I3.5: its own join; it names main and no one in b
                assert first["workspace"] == "main" and len(first["people"]) == 1
                first = json.loads((await asyncio.wait_for(on_main.receive(), 60)).data)
            assert first["type"] == "changed" and first["workspace"] == "main"
            assert (await _next(on_main, "edited"))["workspace"] == "main"
            await on_main.send_json({"type": "ping", "t": 1})
            assert (await _next(on_main, "pong"))["t"] == 1
    asyncio.run(asyncio.wait_for(go(), 120))


def test_an_unknown_or_malformed_workspace_is_refused_and_close_and_listing_follow_the_workspace(hosted):
    add_workspace(hosted, "b")
    hosted.start()
    doc = str(hosted.document)
    assert hosted.request("POST", f"/documents/{doc}/open?workspace=nope")[0] == 404
    assert hosted.request("POST", f"/documents/{doc}/open?workspace=a%40b")[0] == 400
    assert hosted.request("POST", f"/documents/{doc}/open?workspace=b&workspace=main")[0] == 400
    assert hosted.request("GET", f"/documents/{doc}/tabs?workspace=b")[0] == 409      # known, not open
    _open(hosted, doc, "b")
    assert hosted.request("GET", f"/documents/{doc}/tabs?workspace=b")[0] == 200
    assert hosted.request("GET", f"/documents/{doc}/tabs")[0] == 409                  # main is not open
    status, body = hosted.request("GET", "/documents")
    assert [d["open"] for d in json.loads(body)["documents"]] == [True]
    assert hosted.request("POST", f"/documents/{doc}/close?workspace=b")[0] == 200
    assert hosted.request("GET", f"/documents/{doc}/tabs?workspace=b")[0] == 409
