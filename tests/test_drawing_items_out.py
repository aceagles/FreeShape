"""I4.2: a Drawing tab's outputs carry the sheet's picture, DrawingDoc.items() as plain data grouped by owner as
items_by_owner groups them, so a client can draw the sheet and replace one owner's items. On the Bracket Document,
laid out on an A3 sheet with the four standard views."""
import json
import os

import numpy as np
import pytest

from conftest import EXAMPLES_DIR
from freeshape.engine import InProcessEngine
from freeshape.engine.wire import from_wire, to_wire

BRACKET = os.path.join(EXAMPLES_DIR, "documents", "bracket", "bracket.fshape")


@pytest.fixture
def bracket_a3():
    e = InProcessEngine()
    e.use_document("doc-bracket")
    with open(BRACKET, "rb") as fh:
        studio = e.open_tab_data("studio", fh.read(), tab="T1", name="bracket")
    dwg = e.new_tab("drawing", "Drawing 1", tab="T2")
    part = e.outputs(studio).parts[0].id
    e.submit_edit(dwg, {"op": "set_source", "source": {"kind": "studio", "tab": studio, "part": part,
                                                       "studio_name": "bracket"}})
    e.submit_edit(dwg, {"op": "set_sheet", "size": "A3", "orientation": "landscape"})
    e.submit_edit(dwg, {"op": "auto_layout"})
    yield e, dwg
    e.close()


def _as_lists(x):
    """An item tuple with every tuple and array as a list and every number a Python one."""
    if isinstance(x, (tuple, list, np.ndarray)):
        return [_as_lists(v) for v in x]
    return x.item() if isinstance(x, np.generic) else x


def _is_json(x):
    if x is None or isinstance(x, (bool, int, float, str)):
        return not isinstance(x, np.generic)
    if isinstance(x, list):
        return all(_is_json(v) for v in x)
    if isinstance(x, dict):
        return all(isinstance(k, str) and _is_json(v) for k, v in x.items())
    return False


def test_items_are_the_drawings_items_grouped_by_owner(bracket_a3):
    e, dwg = bracket_a3
    out = e.outputs(dwg)
    doc = e._tabs[dwg].doc
    by = doc.items_by_owner()
    assert [g["owner"] for g in out.items] == list(by)
    for g in out.items:
        assert g["items"] == [_as_lists(it) for it in by[g["owner"]]]
        assert all(it[2] == g["owner"] for it in g["items"])
    assert [it for g in out.items for it in g["items"]] == [_as_lists(it) for it in doc.items()]
    assert len(out.views) == 4 and {v["id"] for v in out.views} <= {g["owner"] for g in out.items}
    assert {it[0] for g in out.items for it in g["items"]} >= {"line", "text"}


def test_border_and_title_block_are_owner_none(bracket_a3):
    e, dwg = bracket_a3
    out = e.outputs(dwg)
    assert out.paper == [420.0, 297.0]
    groups = out.items
    assert groups[0]["owner"] is None
    border = groups[0]["items"]
    layers = {it[1] for it in border}
    assert {"TRIM", "BORDER"} <= layers and any(layer.startswith("TITLE") for layer in layers)
    assert sum(1 for g in groups if g["owner"] is None) == 1


def test_items_are_plain_data_and_survive_the_wire(bracket_a3):
    e, dwg = bracket_a3
    out = e.outputs(dwg)
    assert _is_json(out.items)
    json.dumps(out.items, allow_nan=False)
    assert from_wire(to_wire(out)).items == out.items


def test_moving_a_view_changes_only_that_owners_items(bracket_a3):
    e, dwg = bracket_a3
    before = {g["owner"]: g["items"] for g in e.outputs(dwg).items}
    doc = e._tabs[dwg].doc
    v = doc.views[0]
    v["o"] = [v["o"][0] + 10.0, v["o"][1]]
    doc.changed()
    after = {g["owner"]: g["items"] for g in e.outputs(dwg).items}
    assert after.keys() == before.keys()
    assert after[v["id"]] != before[v["id"]]
    assert after[None] == before[None]
