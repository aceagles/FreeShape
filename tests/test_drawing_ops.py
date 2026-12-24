"""I4.1: the drawing edits `set_source` and `set_sheet` on a Drawing tab of the Bracket Document, over the engine's
`submit_edit` / `outputs` contract. A source is a part of this Document's Part Studios; another Document's is refused."""
import os

import pytest

from conftest import EXAMPLES_DIR
from freeshape.engine import EngineError, InProcessEngine

BRACKET = os.path.join(EXAMPLES_DIR, "documents", "bracket", "bracket.fshape")


@pytest.fixture
def bracket_drawing():
    e = InProcessEngine()
    e.use_document("doc-bracket")
    with open(BRACKET, "rb") as fh:
        studio = e.open_tab_data("studio", fh.read(), tab="T1", name="bracket")
    dwg = e.new_tab("drawing", "Drawing 1", tab="T2")
    parts = [p.id for p in e.outputs(studio).parts]
    yield e, studio, dwg, parts
    e.close()


def _source(studio, part):
    return {"kind": "studio", "tab": studio, "part": part, "studio_name": "bracket"}


def test_set_source_and_set_sheet_change_the_outputs(bracket_drawing):
    e, studio, dwg, parts = bracket_drawing
    assert parts
    e.submit_edit(dwg, {"op": "set_source", "source": _source(studio, parts[0])})
    e.submit_edit(dwg, {"op": "set_sheet", "size": "A3", "orientation": "landscape"})
    e.submit_edit(dwg, {"op": "auto_layout"})
    out = e.outputs(dwg)
    assert not out.errors and out.consumes == (studio,)
    assert out.source["tab"] == studio and out.source["part"] == parts[0]
    assert out.sheet["size"] == "A3" and out.sheet["portrait"] is False
    assert out.views
    e.submit_edit(dwg, {"op": "set_sheet", "size": "A2", "orientation": "portrait", "projection": "third"})
    sheet = e.outputs(dwg).sheet
    assert (sheet["size"], sheet["portrait"], sheet["projection"]) == ("A2", True, "third")


def test_undo_reverses_set_sheet(bracket_drawing):
    e, _studio, dwg, _parts = bracket_drawing
    before = dict(e.outputs(dwg).sheet)
    e.submit_edit(dwg, {"op": "set_sheet", "size": "A1", "orientation": "portrait", "scale": 0.5})
    assert e.outputs(dwg).sheet != before
    e.submit_edit(dwg, {"op": "undo"})
    assert e.outputs(dwg).sheet == before
    e.submit_edit(dwg, {"op": "redo"})
    assert e.outputs(dwg).sheet["size"] == "A1"


@pytest.mark.parametrize("edit", [
    {"size": "A9"}, {"size": "letter"}, {"orientation": "square"}, {"scale": 0}, {"scale": "1:2"},
    {"projection": "second"}, {}])
def test_a_bad_sheet_is_refused(bracket_drawing, edit):
    e, _studio, dwg, _parts = bracket_drawing
    before = dict(e.outputs(dwg).sheet)
    with pytest.raises(EngineError):
        e.submit_edit(dwg, dict(edit, op="set_sheet"))
    assert e.outputs(dwg).sheet == before
    e.submit_edit(dwg, {"op": "undo"})        # a refused edit left no undo step
    assert e.outputs(dwg).sheet == before


def test_a_source_of_another_document_is_refused(bracket_drawing):
    e, studio, dwg, parts = bracket_drawing
    with pytest.raises(EngineError, match="another Document"):
        e.submit_edit(dwg, {"op": "set_source", "source": dict(_source(studio, parts[0]), document="doc-other")})
    assert e.outputs(dwg).source in (None, {})


FRONT = ([0, -1, 0], [0, 0, 1])


def _empty_drawing(bracket_drawing):
    e, studio, dwg, parts = bracket_drawing
    e.submit_edit(dwg, {"op": "set_source", "source": _source(studio, parts[0])})
    e.submit_edit(dwg, {"op": "set_sheet", "size": "A3", "orientation": "landscape", "scale": 1.0})
    e.submit_edit(dwg, {"op": "auto_layout"})
    # start from a bare sheet: the views come from the ops
    for _ in e.outputs(dwg).views:
        e.submit_edit(dwg, {"op": "undo"})
    return e, dwg


def _letters(e, dwg):
    return [(v["type"], v.get("letter")) for v in e.outputs(dwg).views]


def test_views_get_the_desktop_letters_and_undo_removes_the_last(bracket_drawing):
    e, dwg = _empty_drawing(bracket_drawing)
    e.submit_edit(dwg, {"op": "set_sheet", "scale": 1.0})
    e.submit_edit(dwg, {"op": "add_base_view", "direction": FRONT[0], "up": FRONT[1], "centre": [120, 150]})
    base = e.outputs(dwg).views[0]["id"]
    e.submit_edit(dwg, {"op": "add_projected_view", "parent": base, "point": [120, 280]})
    e.submit_edit(dwg, {"op": "add_projected_view", "parent": base, "point": [280, 150]})
    e.submit_edit(dwg, {"op": "add_section_view", "parent": base, "a": [100, 120], "b": [100, 180],
                        "place": [330, 60]})
    e.submit_edit(dwg, {"op": "add_detail_view", "parent": base, "centre": [120, 150], "radius": 10,
                        "place": [330, 220], "factor": 3})
    views = e.outputs(dwg).views
    assert len(views) == 5
    assert [v["type"] for v in views] == ["base", "projected", "projected", "section", "detail"]
    assert [v.get("letter") for v in views[3:]] == ["A", "B"]
    assert views[1]["parent"] == views[2]["parent"] == base
    e.submit_edit(dwg, {"op": "undo"})
    assert [v["type"] for v in e.outputs(dwg).views] == ["base", "projected", "projected", "section"]
    e.submit_edit(dwg, {"op": "undo"})
    assert len(e.outputs(dwg).views) == 3


@pytest.mark.parametrize("edit", [
    {"op": "add_projected_view", "parent": "V99", "point": [200, 150]},
    {"op": "add_section_view", "parent": "V99", "a": [0, 0], "b": [0, 10], "place": [50, 50]},
    {"op": "add_detail_view", "parent": "V99", "centre": [0, 0], "radius": 5, "place": [50, 50]},
    {"op": "add_base_view", "direction": [0, 0, 0], "up": [0, 0, 1], "centre": [1, 1]},
    {"op": "add_base_view", "direction": [0, 1, 0], "up": [0, 1, 0], "centre": [1, 1]},
    {"op": "add_base_view", "direction": [0, 1, 0], "up": [0, 0, 1], "centre": [1, 1], "scale": 0},
    {"op": "add_detail_view", "parent": "@base", "centre": [0, 0], "radius": 0, "place": [50, 50]},
    {"op": "add_section_view", "parent": "@base", "a": [5, 5], "b": [5, 5], "place": [50, 50]},
    {"op": "add_projected_view", "parent": "@base", "point": [1]},
])
def test_a_bad_view_is_refused_and_changes_nothing(bracket_drawing, edit):
    e, dwg = _empty_drawing(bracket_drawing)
    e.submit_edit(dwg, {"op": "add_base_view", "direction": FRONT[0], "up": FRONT[1], "centre": [120, 150]})
    before = e.outputs(dwg).views
    if edit.get("parent") == "@base":
        edit = dict(edit, parent=before[0]["id"])
    with pytest.raises(EngineError):
        e.submit_edit(dwg, edit)
    assert e.outputs(dwg).views == before
    e.submit_edit(dwg, {"op": "undo"})        # a refused edit left no undo step: this removes the base view
    assert e.outputs(dwg).views == []


# ----------------------------------------------------------------------------- I4.4: edits

def _three_views(bracket_drawing):
    """A base view with a right-hand projected view and one above it; returns (e, dwg, base, right, top)."""
    e, dwg = _empty_drawing(bracket_drawing)
    e.submit_edit(dwg, {"op": "add_base_view", "direction": FRONT[0], "up": FRONT[1], "centre": [120, 150]})
    base = e.outputs(dwg).views[0]["id"]
    e.submit_edit(dwg, {"op": "add_projected_view", "parent": base, "point": [280, 150]})
    e.submit_edit(dwg, {"op": "add_projected_view", "parent": base, "point": [120, 280]})
    ids = [v["id"] for v in e.outputs(dwg).views]
    return e, dwg, ids[0], ids[1], ids[2]


def _origins(e, dwg):
    return {v["id"]: list(v["o"]) for v in e.outputs(dwg).views}


def test_moving_a_base_view_moves_its_projected_views_in_line(bracket_drawing):
    e, dwg, base, right, top = _three_views(bracket_drawing)
    before = _origins(e, dwg)
    e.submit_edit(dwg, {"op": "move_view", "view": base, "delta": [10, -5]})
    after = _origins(e, dwg)
    for vid in (base, right, top):
        assert after[vid] == pytest.approx([before[vid][0] + 10, before[vid][1] - 5])
    e.submit_edit(dwg, {"op": "undo"})
    assert _origins(e, dwg) == before


def test_moving_a_projected_view_slides_along_its_line(bracket_drawing):
    e, dwg, base, right, top = _three_views(bracket_drawing)
    before = _origins(e, dwg)
    e.submit_edit(dwg, {"op": "move_view", "view": right, "delta": [12, 30]})
    after = _origins(e, dwg)
    assert after[right][0] == pytest.approx(before[right][0] + 12) and after[right][1] == pytest.approx(before[right][1])
    assert after[base] == before[base] and after[top] == before[top]
    e.submit_edit(dwg, {"op": "undo"})
    assert _origins(e, dwg) == before


def test_deleting_a_parent_view_deletes_its_children(bracket_drawing):
    e, dwg, base, right, top = _three_views(bracket_drawing)
    e.submit_edit(dwg, {"op": "delete_items", "ids": [right]})
    assert [v["id"] for v in e.outputs(dwg).views] == [base, top]
    e.submit_edit(dwg, {"op": "delete_items", "ids": [base]})
    assert e.outputs(dwg).views == []
    e.submit_edit(dwg, {"op": "undo"})
    assert [v["id"] for v in e.outputs(dwg).views] == [base, top]
    e.submit_edit(dwg, {"op": "undo"})
    assert [v["id"] for v in e.outputs(dwg).views] == [base, right, top]


def test_set_title_changes_the_title_cell_text_in_the_items(bracket_drawing):
    e, dwg = _empty_drawing(bracket_drawing)
    e.submit_edit(dwg, {"op": "set_title", "fields": {"title": "  Bracket plate ", "rev": "C", "company": "Acme"}})
    title = e.outputs(dwg).title
    assert (title["title"], title["rev"], title["company"]) == ("Bracket plate", "C", "Acme")
    texts = [it[4] for it in e._get(dwg).doc.items() if it[0] == "text"]
    assert "Bracket plate" in texts and "Acme" in texts
    e.submit_edit(dwg, {"op": "undo"})
    after = e.outputs(dwg).title
    assert after["rev"] == "A" and after["title"] == "" and after["company"] == ""
    texts = [it[4] for it in e._get(dwg).doc.items() if it[0] == "text"]
    assert "Bracket plate" not in texts and "Acme" not in texts


def test_set_view_changes_scale_hidden_and_tangent_and_undoes(bracket_drawing):
    e, dwg, base, right, top = _three_views(bracket_drawing)
    before = e.outputs(dwg).views
    e.submit_edit(dwg, {"op": "set_view", "view": base, "scale": 2.0, "hidden": False, "tangent": True})
    views = {v["id"]: v for v in e.outputs(dwg).views}
    assert views[base]["scale"] == 2.0 and views[base]["hidden"] is False and views[base]["tangent"] is True
    assert views[right]["scale"] == 2.0 and views[top]["scale"] == 2.0       # the projected views follow
    assert views[right]["o"][1] == pytest.approx(views[base]["o"][1])        # and stay in line
    e.submit_edit(dwg, {"op": "undo"})
    assert e.outputs(dwg).views == before
    e.submit_edit(dwg, {"op": "set_view", "view": base, "scale": None})
    assert e.outputs(dwg).views[0]["scale"] is None


@pytest.mark.parametrize("edit", [
    {"op": "move_view", "view": "V99", "delta": [1, 1]},
    {"op": "move_view", "view": "@base", "delta": [1]},
    {"op": "move_view", "view": "@base", "delta": [float("nan"), 0]},
    {"op": "delete_items", "ids": []},
    {"op": "delete_items", "ids": ["V99"]},
    {"op": "delete_items", "ids": ["@base", "V99"]},
    {"op": "delete_items", "ids": "@base"},
    {"op": "set_title", "fields": {}},
    {"op": "set_title", "fields": {"nonsense": "x"}},
    {"op": "set_title", "fields": {"scale": "9:1"}},
    {"op": "set_title", "fields": {"title": 3}},
    {"op": "set_view", "view": "V99", "scale": 2},
    {"op": "set_view", "view": "@base"},
    {"op": "set_view", "view": "@base", "scale": 0},
    {"op": "set_view", "view": "@base", "hidden": "yes"},
])
def test_a_bad_edit_is_refused_and_changes_nothing(bracket_drawing, edit):
    e, dwg, base, _right, _top = _three_views(bracket_drawing)
    edit = {k: (base if v == "@base" else [base if i == "@base" else i for i in v] if isinstance(v, list) else v)
            for k, v in edit.items()}
    out = e.outputs(dwg)
    before = (out.views, out.title)
    with pytest.raises(EngineError):
        e.submit_edit(dwg, edit)
    out = e.outputs(dwg)
    assert (out.views, out.title) == before
    e.submit_edit(dwg, {"op": "undo"})        # a refused edit left no undo step: this removes the last view
    assert len(e.outputs(dwg).views) == 2
