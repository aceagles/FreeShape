"""Edits at the person's rollback bar (I5.8): under `serve --hosted` an `add_feature` without an index goes in at the
adding person's own rollback bar (the end when they have none), and their bar moves past it, as the desktop's does.
A new-feature dialog's base and preview, and a new sketch's frame, are built on that person's rollback model, not on
the shared one. Nobody else's bar moves."""
import asyncio
import json
import os
import time

import aiohttp
import pytest

from freeshape.engine import InProcessEngine
from freeshape.engine import wire
from freeshape.hosted import db
from test_serve_hosted import CLIENT, _next, hosted  # noqa: F401  (hosted is a fixture)

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BRACKET_FILE = os.path.join(ROOT, "examples", "documents", "bracket", "bracket.fshape")
B_EMAIL = "b@example.test"
B = {"X-Dev-Person": B_EMAIL}
A_DIALOG = {"X-Client-Id": CLIENT}
TOP = {"kind": "std", "name": "Top"}


def _url(doc, tail):
    return f"/documents/{doc}/tabs/T1/{tail}"


def _outputs(h, doc, headers=None):
    status, body = h.request("GET", _url(doc, "outputs"), headers)
    assert status == 200, body
    return wire.from_wire(body)


def _edit(h, doc, edit, headers=None):
    status, body = h.request("POST", _url(doc, "edit"), headers, edit)
    assert status == 200, body
    return json.loads(body)


def _post(h, doc, tail, body=None, headers=A_DIALOG, expect=200):
    status, got = h.request("POST", _url(doc, tail), headers, body)
    assert status == expect, (tail, status, got)
    return json.loads(got)


def _setup(hosted):
    """Open the Bracket (8 features: F1 sketch, F2 extrude, F3 fillet, then the hole, the slot and a chamfer) as a
    Document A (dev default) owns and B may edit."""
    hosted.grant(B_EMAIL, "edit")
    hosted.start()
    doc = str(hosted.document)
    assert hosted.request("POST", f"/documents/{doc}/open")[0] == 200
    return doc


def _rollbacks(h):
    """{email: the person's stored rollback} of every person_view row of the Document."""
    with db.connect(h.dsn) as conn:
        rows = conn.execute("SELECT p.email, v.rollback FROM person_view v JOIN person p ON p.id = v.person "
                            "WHERE v.document = %s", (h.document,)).fetchall()
    return {email: rollback for email, rollback in rows}


def _bracket_feature(fid):
    with open(BRACKET_FILE) as fh:
        return next(f for f in json.load(fh)["features"] if f["id"] == fid)


@pytest.fixture(scope="module")
def reference():
    """What the Bracket built in this process gives at bar 3: the part hashes of outputs_at(tab, 3) and the number
    of model edges a new sketch on Top lists there, and with every feature."""
    eng = InProcessEngine()
    try:
        tab = eng.open_tab(BRACKET_FILE)
        at3 = [p.hash for p in eng.outputs_at(tab, 3).parts]
        full = [p.hash for p in eng.outputs(tab).parts]
        edges_full = len(eng.sketch_frame(tab, TOP)["edges"])
        edges_at3 = len(eng.sketch_frame(tab, TOP, at=3)["edges"])
    finally:
        eng.close()
    assert at3 != full and edges_at3 != edges_full
    return {"at3": at3, "full": full, "edges_at3": edges_at3, "edges_full": edges_full}


def _wait_preview(h, doc, did, timeout=120):
    """The dialog's preview (decoded), once the engine has answered."""
    end = time.monotonic() + timeout
    while True:
        status, body = h.request("GET", _url(doc, f"dialog/{did}/preview"), A_DIALOG)
        if status == 200:
            return wire.from_wire(body)
        assert time.monotonic() < end, ("no preview", status, body)
        time.sleep(0.2)


def test_a_rolled_back_to_3_adds_a_fillet_at_3_built_on_its_own_model(hosted, reference):
    doc = _setup(hosted)
    _edit(hosted, doc, {"op": "set_rollback", "index": 3})
    a = _outputs(hosted, doc)
    assert a.rollback == 3 and [p.hash for p in a.parts] == reference["at3"]
    b_before = _outputs(hosted, doc, B)
    assert b_before.rollback == 8
    pid = a.parts[0].id

    # the new-feature dialog picks, bases and previews on A's model at 3, not the shared one
    got = _post(hosted, doc, "features/dialog", {"type": "fillet",
                                                 "picks": [{"part": pid, "kind": "edge", "index": 1}]}, expect=201)
    did = got["dialog"]
    assert [e["kind"] for e in got["fields"]["edges"]] == ["edge"]
    status, body = hosted.request("GET", _url(doc, f"dialog/{did}/base"), A_DIALOG)
    assert status == 200, body
    base = wire.from_wire(body)
    assert [p.hash for p in base.parts] == reference["at3"], "the base is outputs_at(tab, 3)"

    _post(hosted, doc, f"dialog/{did}/update", {"values": {"radius": 0.5}})
    preview = _wait_preview(hosted, doc, did)
    assert preview.parts and [p.hash for p in preview.parts] != reference["at3"], "the preview has the fillet"

    before = hosted.microversions()
    _post(hosted, doc, f"dialog/{did}/accept", {})
    assert hosted.microversions() == before + 1

    a = _outputs(hosted, doc)
    assert len(a.features) == 9 and a.features[3].type == "fillet" and a.features[3].id not in \
        {f.id for f in b_before.features}, "the fillet lands at index 3"
    assert a.rollback == 4, "A's bar moves past the new feature"
    assert [p.hash for p in a.parts] == [p.hash for p in preview.parts], "the preview was built on A's model at 3"
    assert list(_rollbacks(hosted).values()) == [4], "A's stored bar is 4; nobody else has a row"

    b = _outputs(hosted, doc, B)
    assert B_EMAIL not in _rollbacks(hosted), "B's view is unchanged: no bar of B's own"
    assert b.rollback == 9 and [f.id for f in b.features] == [f.id for f in a.features]
    assert [f.id for f in b.features][4:] == [f.id for f in b_before.features][3:], "the rest follow the fillet"


def test_b_not_rolled_back_adds_a_feature_at_the_end_and_a_keeps_its_bar(hosted):
    doc = _setup(hosted)
    _edit(hosted, doc, {"op": "set_rollback", "index": 3})
    feature = {k: v for k, v in _bracket_feature("F6").items() if k not in ("id", "folder")}
    feature["name"] = "Slot again"

    _edit(hosted, doc, {"op": "add_feature", "feature": feature}, B)

    b = _outputs(hosted, doc, B)
    assert len(b.features) == 9 and b.features[-1].name == "Slot again", "B's feature lands at the end"
    assert b.rollback == 9
    assert list(_rollbacks(hosted).values()) == [3], "A's bar stays at 3; B has none"
    a = _outputs(hosted, doc)
    assert a.rollback == 3 and [f.id for f in a.features] == [f.id for f in b.features]

    # an add by A with no bar of its own also goes at the end, and leaves A without one
    _edit(hosted, doc, {"op": "set_rollback", "index": None})
    feature["name"] = "Slot thrice"
    _edit(hosted, doc, {"op": "add_feature", "feature": feature})
    a = _outputs(hosted, doc)
    assert a.features[-1].name == "Slot thrice" and a.rollback == 10
    assert list(_rollbacks(hosted).values()) == [None]


def test_a_new_sketch_on_a_plane_lists_the_edges_of_the_persons_rollback_model(hosted, reference):
    doc = _setup(hosted)
    _edit(hosted, doc, {"op": "set_rollback", "index": 3})

    async def go():
        base = f"http://127.0.0.1:{hosted.port}/ws?document={doc}"
        async with aiohttp.ClientSession() as s, \
                s.ws_connect(f"{base}&client={CLIENT}") as on_a, \
                s.ws_connect(f"{base}&client=bbbbbbb12", headers=B) as on_b:
            await _next(on_a, "hello")
            await _next(on_b, "hello")
            opened = {}
            for name, ws in (("a", on_a), ("b", on_b)):
                await ws.send_json({"type": "sketch.open", "id": 1, "document": doc, "tab": "T1", "plane": TOP})
                opened[name] = await _next(ws, "sketch.opened")
                await ws.send_json({"type": "sketch.cancel", "id": 2})
            return opened
    opened = asyncio.run(asyncio.wait_for(go(), 120))
    assert len(opened["a"]["edges"]) == reference["edges_at3"]
    assert len(opened["b"]["edges"]) == reference["edges_full"]
