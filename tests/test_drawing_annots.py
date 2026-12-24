"""I4.9: the drawing edits `add_note`, `add_balloon`, `auto_balloons` and `add_bom` over the engine's submit_edit /
outputs contract. A drawing of the Bracket's part (a note, a balloon, a parts list) and of the hinge Assembly (the parts
list holds every part and auto_balloons numbers them as the list does)."""
import os

import pytest

from conftest import EXAMPLES_DIR
from freeshape.engine import EngineError, InProcessEngine
from freeshape.engine.wire import from_wire, to_wire

BRACKET = os.path.join(EXAMPLES_DIR, "documents", "bracket", "bracket.fshape")
HINGE_ASM = os.path.join(EXAMPLES_DIR, "hinge.fasm")
HINGE_STUDIO = os.path.join(EXAMPLES_DIR, "hinge_parts.fshape")
FRONT = ([0, -1, 0], [0, 0, 1])


def _drawing(e, source, views=1):
    dwg = e.new_tab("drawing", "Drawing 1")
    e.submit_edit(dwg, {"op": "set_source", "source": source})
    e.submit_edit(dwg, {"op": "set_sheet", "size": "A3", "orientation": "landscape", "scale": 1})
    for k in range(views):
        e.submit_edit(dwg, {"op": "add_base_view", "direction": [1, -1, 1] if views > 1 else FRONT[0],
                            "up": FRONT[1], "centre": [150 + 10 * k, 120]})
    out = e.outputs(dwg)
    assert not out.errors, out.errors
    return dwg, out


@pytest.fixture
def bracket():
    e = InProcessEngine()
    e.use_document("doc-bracket")
    with open(BRACKET, "rb") as fh:
        studio = e.open_tab_data("studio", fh.read(), tab="T1", name="bracket")
    part = e.outputs(studio).parts[0].id
    dwg, out = _drawing(e, {"kind": "studio", "tab": studio, "part": part, "studio_name": "bracket"})
    yield e, dwg, out.views[0]["id"]
    e.close()


@pytest.fixture
def hinge():
    e = InProcessEngine()
    e.use_document("doc-hinge")
    e.open_tab(HINGE_STUDIO, tab="hinge-parts")
    asm = e.open_tab(HINGE_ASM, tab="hinge")
    dwg, out = _drawing(e, {"kind": "assembly", "tab": asm, "name": "hinge"}, views=2)
    yield e, dwg, [v["id"] for v in out.views]
    e.close()


def _kinds(e, dwg):
    return [a["type"] for a in e.outputs(dwg).annots]


def _owner_texts(out, owner):
    group = next(g for g in out.items if g["owner"] == owner)
    return [it[4] for it in group["items"] if it[0] == "text"]


def _on_part(e, dwg, view):
    """A paper point on the part in the view: the first grid point of the drawn box that the engine finds a part at."""
    t = e._tabs[dwg]
    x0, y0, x1, y1 = t.doc.view_box(t.doc.view(view))
    for fy in (0.1, 0.05, 0.5, 0.9):
        for fx in (0.5, 0.1, 0.9):
            at = [x0 + (x1 - x0) * fx, y0 + (y1 - y0) * fy]
            if t.doc.part_at(t.doc.view(view), at) is not None:
                return at
    raise AssertionError("no part found in the view")


def test_a_note_is_added_in_one_undo_step_and_its_text_is_on_the_sheet(bracket):
    e, dwg, _view = bracket
    rev = e.outputs(dwg).revision
    e.submit_edit(dwg, {"op": "add_note", "text": "BREAK EDGES\nR0.5 MAX", "pos": [30, 40]})
    out = e.outputs(dwg)
    assert out.revision == rev + 1 and _kinds(e, dwg) == ["note"]
    assert out.annots[0]["pos"] == [30.0, 40.0] and out.annots[0]["height"] == 3.5
    assert _owner_texts(out, out.annots[0]["id"]) == ["BREAK EDGES", "R0.5 MAX"]
    e.submit_edit(dwg, {"op": "undo"})
    assert _kinds(e, dwg) == []


def test_a_bad_note_is_refused_and_changes_nothing(bracket):
    e, dwg, _view = bracket
    rev = e.outputs(dwg).revision
    for bad in ({"text": "  ", "pos": [1, 1]}, {"text": 5, "pos": [1, 1]}, {"text": "a"}, {"text": "a", "pos": [1]},
                {"text": "a", "pos": [1, 1], "height": 0}):
        with pytest.raises(EngineError):
            e.submit_edit(dwg, dict(bad, op="add_note"))
    assert e.outputs(dwg).revision == rev and _kinds(e, dwg) == []


def test_a_balloon_points_at_the_part_under_a_paper_point(bracket):
    e, dwg, view = bracket
    at = _on_part(e, dwg, view)
    e.submit_edit(dwg, {"op": "add_balloon", "view": view, "at": at, "pos": [220, 170]})
    out = e.outputs(dwg)
    (b,) = [a for a in out.annots if a["type"] == "balloon"]
    assert b["item"] == 1 and b["view"] == view and b["pos"] == [220.0, 170.0] and len(b["anchor"]) == 3
    assert _owner_texts(out, b["id"]) == ["1"]
    e.submit_edit(dwg, {"op": "undo"})
    assert _kinds(e, dwg) == []
    # the same balloon from an item and a model point
    e.submit_edit(dwg, {"op": "add_balloon", "view": view, "item": 1, "anchor": b["anchor"], "pos": [220, 170]})
    assert _kinds(e, dwg) == ["balloon"]


def test_a_balloon_off_the_part_or_for_a_missing_item_is_refused(bracket):
    e, dwg, view = bracket
    rev = e.outputs(dwg).revision
    for bad in ({"view": view, "at": [1, 1], "pos": [5, 5]}, {"view": view, "item": 9, "anchor": [0, 0, 0], "pos": [5, 5]},
                {"view": "V99", "at": _on_part(e, dwg, view), "pos": [5, 5]}, {"view": view, "pos": [5, 5]}):
        with pytest.raises(EngineError):
            e.submit_edit(dwg, dict(bad, op="add_balloon"))
    assert e.outputs(dwg).revision == rev and _kinds(e, dwg) == []


def test_a_bom_is_added_once_in_one_undo_step(bracket):
    e, dwg, _view = bracket
    e.submit_edit(dwg, {"op": "add_bom", "pos": [400, 60]})
    out = e.outputs(dwg)
    (b,) = [a for a in out.annots if a["type"] == "bom"]
    assert b["pos"] == [400.0, 60.0]
    assert "ITEM" in _owner_texts(out, b["id"])
    rev = out.revision
    with pytest.raises(EngineError):
        e.submit_edit(dwg, {"op": "add_bom"})
    assert e.outputs(dwg).revision == rev
    e.submit_edit(dwg, {"op": "undo"})
    assert _kinds(e, dwg) == []
    e.submit_edit(dwg, {"op": "add_bom"})          # no pos: on the title block
    assert _kinds(e, dwg) == ["bom"]


def test_the_hinge_bom_lists_every_part_and_auto_balloons_number_them_as_it_does(hinge):
    e, dwg, views = hinge
    e.submit_edit(dwg, {"op": "add_bom"})
    out = e.outputs(dwg)
    bom = next(a for a in out.annots if a["type"] == "bom")
    texts = _owner_texts(out, bom["id"])
    asm = e.outputs("hinge")
    names = {i.name.split(" <")[0] for i in asm.instances if not i.hidden}
    assert names and all(any(n in t for t in texts) for n in names), (names, texts)
    rows = e._tabs[dwg].doc.bom             # the desktop's own rows, to number against
    assert [r["name"] for r in rows] == sorted(names, key=[r["name"] for r in rows].index) and len(rows) == len(names)
    assert [r["item"] for r in rows] == list(range(1, len(rows) + 1))
    rev = out.revision
    e.submit_edit(dwg, {"op": "auto_balloons", "view": views[1]})
    out = e.outputs(dwg)
    balloons = [a for a in out.annots if a["type"] == "balloon"]
    assert out.revision == rev + 1
    assert sorted(b["item"] for b in balloons) == sorted(set(b["item"] for b in balloons))     # one each
    assert {b["item"] for b in balloons} <= {r["item"] for r in rows} and balloons
    assert all(b["view"] == views[1] for b in balloons)
    for b in balloons:
        assert _owner_texts(out, b["id"]) == [str(b["item"])]
    with pytest.raises(EngineError):          # every part in that view has one now
        e.submit_edit(dwg, {"op": "auto_balloons", "view": views[1]})
    assert e.outputs(dwg).revision == rev + 1
    e.submit_edit(dwg, {"op": "undo"})
    assert not [a for a in e.outputs(dwg).annots if a["type"] == "balloon"]


def test_the_ops_travel_the_wire_as_plain_data(bracket):
    e, dwg, view = bracket
    edit = from_wire(to_wire({"op": "add_balloon", "view": view, "at": _on_part(e, dwg, view), "pos": [220.0, 170.0]}))
    e.submit_edit(dwg, edit)
    assert _kinds(e, dwg) == ["balloon"]
