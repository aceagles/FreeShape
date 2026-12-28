"""Per-person rollback reads (I5.7): under `serve --hosted`, `set_rollback` writes the person's `person_view.rollback`,
makes no Microversion and reaches nobody else. That person's outputs and mesh JSON are the tab built from
features[:index] (engine `outputs_at`); everyone else reads the shared outputs. An edit by someone else still sends
`changed` to everyone, and the rolled-back person's next read is still at their bar."""
import asyncio
import json
import os

import aiohttp
import pytest

from freeshape.engine import InProcessEngine
from freeshape.engine import wire
from freeshape.hosted import db
from test_serve_hosted import CLIENT, _next, hosted  # noqa: F401  (hosted is a fixture)

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BRACKET_FILE = os.path.join(ROOT, "examples", "documents", "bracket", "bracket.fshape")
B = {"X-Dev-Person": "b@example.test"}
EDIT_URL = "/documents/{}/tabs/T1/edit"


def _outputs(h, doc, headers=None):
    status, body = h.request("GET", f"/documents/{doc}/tabs/T1/outputs", headers)
    assert status == 200, body
    return wire.from_wire(body)


def _mesh(h, doc, headers=None):
    status, body = h.request("GET", f"/documents/{doc}/tabs/T1/mesh.json", headers)
    assert status == 200, body
    return json.loads(body)


def _edit(h, doc, edit, headers=None):
    status, body = h.request("POST", EDIT_URL.format(doc), headers, edit)
    assert status == 200, body
    return json.loads(body)


def _setup(hosted):
    """Open the Bracket (8 features, F5 the hole) as a Document A (dev default) owns and B may edit."""
    hosted.grant("b@example.test", "edit")
    hosted.start()
    doc = str(hosted.document)
    assert hosted.request("POST", f"/documents/{doc}/open")[0] == 200
    return doc


@pytest.fixture(scope="module")
def reference():
    """{index: [part hash]} of the Bracket built in this process at bar 3 and with every feature: the parts a read
    at that bar must hold."""
    eng = InProcessEngine()
    try:
        tab = eng.open_tab(BRACKET_FILE)
        full = [p.hash for p in eng.outputs(tab).parts]
        at3 = [p.hash for p in eng.outputs_at(tab, 3).parts]
    finally:
        eng.close()
    assert full != at3
    return {3: at3, 8: full}


def _rollback(h, doc):
    with db.connect(h.dsn) as conn:
        rows = conn.execute("SELECT rollback FROM person_view WHERE document = %s", (h.document,)).fetchall()
    return [r[0] for r in rows]


def test_a_rollback_is_the_persons_own_and_makes_no_microversion(hosted, reference):
    doc = _setup(hosted)
    before = hosted.microversions()

    reply = _edit(hosted, doc, {"op": "set_rollback", "index": 3})
    assert reply["rebuilt"] == []
    assert hosted.microversions() == before, "a rollback is a view setting: no Microversion"
    assert _rollback(hosted, doc) == [3]

    a, b = _outputs(hosted, doc), _outputs(hosted, doc, B)
    assert a.rollback == 3 and [p.hash for p in a.parts] == reference[3]
    assert b.rollback == 8 and [p.hash for p in b.parts] == reference[8]
    assert [f.id for f in a.features] == [f.id for f in b.features], "the whole feature list, rolled back after 3"
    assert a.revision == b.revision

    am, bm = _mesh(hosted, doc), _mesh(hosted, doc, B)
    assert [m["id"] for m in am["meshes"]] == [p.id for p in a.parts]
    assert am != bm

    # the person's hidden items still lie over a rollback read
    shared = {f.id: f.hidden for f in b.features}["F1"]
    _edit(hosted, doc, {"op": "set_features_hidden", "ids": ["F1"], "value": not shared})
    a = _outputs(hosted, doc)
    assert a.rollback == 3 and {f.id: f.hidden for f in a.features}["F1"] is (not shared)
    assert {f.id: f.hidden for f in _outputs(hosted, doc, B).features}["F1"] is shared
    assert hosted.microversions() == before


def test_an_edit_by_b_sends_changed_to_a_and_a_stays_at_its_bar(hosted, reference):
    doc = _setup(hosted)
    _edit(hosted, doc, {"op": "set_rollback", "index": 3})
    before = hosted.microversions()
    b_before = _outputs(hosted, doc, B)

    async def go():
        base = f"http://127.0.0.1:{hosted.port}/ws?document={doc}"
        async with aiohttp.ClientSession() as s, \
                s.ws_connect(f"{base}&client=bbbbbbb12", headers=B) as on_b, \
                s.ws_connect(f"{base}&client={CLIENT}") as on_a:
            await _next(on_b, "hello")
            await _next(on_a, "hello")
            await on_b.send_json({"type": "edit", "id": 1, "document": doc, "tab": "T1",
                                  "edit": {"op": "set_param", "feature": "F5", "key": "diameter", "value": 8.0}})
            assert "T1" in (await _next(on_b, "edited"))["rebuilt"]
            heard = await _next(on_a, "changed")
            assert "T1" in heard["rebuilt"] and heard["client"] == "bbbbbbb12"
    asyncio.run(asyncio.wait_for(go(), 120))

    assert hosted.microversions() == before + 1
    a, b = _outputs(hosted, doc), _outputs(hosted, doc, B)
    assert b.revision != b_before.revision and a.revision == b.revision, "A reads the new revision"
    assert a.rollback == 3 and [p.hash for p in a.parts] == reference[3], "still at A's bar: the hole is after it"
    assert b.rollback == 8 and [p.hash for p in b.parts] != reference[8], "B sees the wider hole"


def test_a_rollback_is_kept_after_a_reopen_and_the_end_or_null_clears_it(hosted, reference):
    doc = _setup(hosted)
    before = hosted.microversions()
    _edit(hosted, doc, {"op": "set_rollback", "index": 3})
    assert hosted.request("POST", f"/documents/{doc}/close")[0] == 200
    assert hosted.request("POST", f"/documents/{doc}/open")[0] == 200
    assert [p.hash for p in _outputs(hosted, doc).parts] == reference[3]

    for index in (8, 99, None):                   # at or past the end is no bar of one's own, as Document.set_rollback
        _edit(hosted, doc, {"op": "set_rollback", "index": 3})
        _edit(hosted, doc, {"op": "set_rollback", "index": index})
        assert _rollback(hosted, doc) == [None], index
        a = _outputs(hosted, doc)
        assert a.rollback == 8 and [p.hash for p in a.parts] == reference[8]

    for bad in (-1, "3", True, 2.5):
        status, body = hosted.request("POST", EDIT_URL.format(doc), None, {"op": "set_rollback", "index": bad})
        assert status == 400, (bad, status, body)
    # in a batch with a model edit it would move the shared bar: refused, nothing applied
    status, body = hosted.request("POST", EDIT_URL.format(doc), None,
                                  [{"op": "set_rollback", "index": 2},
                                   {"op": "set_param", "feature": "F5", "key": "diameter", "value": 8.0}])
    assert status == 400, body
    assert hosted.microversions() == before
    assert _outputs(hosted, doc, B).rollback == 8
