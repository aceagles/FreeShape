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
