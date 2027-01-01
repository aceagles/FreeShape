"""Per-person undo of Drawing edits (freeshape/hosted/drawing_inverse.py, PRD 2 I3.5).

The round trips draw the Bracket in an InProcessEngine: setup edits, one edit, `inverse_ops` of the tab data before
and after, the inverse applied (through JSON, as stored), and the sheet is as before. Every op of DRAWING_OPS has a
case. The other tests are two people, A and B, on a Drawing tab of the hosted Bracket."""
import json
import os
import sys
import uuid

import pytest

from conftest import EXAMPLES_DIR
from freeshape.engine import EngineError, InProcessEngine
from freeshape.engine.contract import DRAWING_OPS
from freeshape.hosted.inverse import RULES, inverse_ops, missing_rules
from freeshape.hosted.undo import redo, undo

sys.path.insert(0, os.path.dirname(__file__))
from test_hosted_microversions import env  # noqa: E402,F401  (env is a fixture)

BRACKET = os.path.join(EXAMPLES_DIR, "documents", "bracket", "bracket.fshape")
FRONT = {"op": "add_base_view", "direction": [0, -1, 0], "up": [0, 0, 1], "centre": [120.0, 120.0]}
SOURCE = {"kind": "studio", "tab": "T1", "part": "*", "studio_name": "bracket"}


def _round(x):
    if isinstance(x, float):
        return round(x, 6) + 0.0
    if isinstance(x, dict):
        return {k: _round(v) for k, v in x.items()}
    return [_round(v) for v in x] if isinstance(x, list) else x


def _sheet(data):
    """What an inverse puts back: the sheet, without what follows the model (the parts list, the saved shape)."""
    source = data.get("source") and {k: v for k, v in data["source"].items() if k != "relpath"}
    return _round({"source": source, **{k: data[k] for k in ("sheet", "title", "views", "annots")}})


@pytest.fixture
def drawing():
    e = InProcessEngine(meshes=False)
    e.use_document("doc-bracket")
    with open(BRACKET, "rb") as fh:
        e.open_tab_data("studio", fh.read(), tab="T1", name="bracket")
    e.new_tab("drawing", "Drawing 1", tab="T2")
    e.submit_edit("T2", {"op": "set_source", "source": SOURCE})
    yield e
    e.close()


class _Blobs:
    """A blob lookup that drops what it is given: the saved shape is not what these tests compare."""

    def put(self, data):
        pass

    def get(self, key):
        raise KeyError(key)


def _data(e):
    return json.loads(e.tab_data("T2", blobs=_Blobs()))


def _view(e, i=0):
    return _data(e)["views"][i]


def _at(e, dx, dy, i=0):
    """A paper point beside view `i`'s centre."""
    o = e.outputs("T2").snap[_view(e, i)["id"]]["points"]
    return [sum(p[0] for p in o) / len(o) + dx, sum(p[1] for p in o) / len(o) + dy]


def _projected(e):
    return {"op": "add_projected_view", "parent": _view(e)["id"], "point": _at(e, 90, 0)}


def _dimension(e):
    view = _view(e)["id"]
    pts = e.outputs("T2").snap[view]["points"]
    lo, hi = (f(range(len(pts)), key=lambda k: (pts[k][0], pts[k][1])) for f in (min, max))
    return {"op": "add_dimension", "dimension": {"type": "lin", "view": view, "pos": _at(e, 0, 45),
                                                 "a": {"point": lo}, "b": {"point": hi}, "orient": "h"}}


def _last(e):
    return _data(e)["annots"][-1]["id"]


def _section(e):
    return {"op": "add_section_view", "parent": _view(e)["id"], "a": _at(e, 0, -40), "b": _at(e, 0, 40),
            "place": _at(e, 100, 0)}


def _detail(e):
    return {"op": "add_detail_view", "parent": _view(e)["id"], "centre": _at(e, 0, 0), "radius": 8,
            "place": _at(e, 110, 60)}


NOTE = {"op": "add_note", "text": "Break edges", "pos": [40.0, 40.0]}


def _balloon(e):
    return {"op": "add_balloon", "view": _view(e)["id"], "item": 1, "anchor": [0.0, 0.0, 0.0], "pos": [60.0, 200.0]}


BASE = [FRONT]
FULL = [FRONT, _projected, _dimension, NOTE]
CASES = {   # op: (setup edits, the edit); an edit may be a function of the engine
    "set_source": (FULL, {"op": "set_source", "source": {**SOURCE, "part": None, "flat": False}}),
    "set_sheet": (BASE, {"op": "set_sheet", "size": "A1", "orientation": "portrait", "scale": 0.5,
                         "projection": "third"}),
    "add_base_view": ([], FRONT),
    "add_projected_view": (BASE, _projected),
    "add_section_view": (BASE, _section),
    "add_detail_view": (BASE, _detail),
    "move_view": (FULL, lambda e: {"op": "move_view", "view": _view(e)["id"], "delta": [13.7, -8.1]}),
    "delete_items": (FULL, lambda e: {"op": "delete_items", "ids": [_view(e)["id"]]}),
    "set_title": (BASE, {"op": "set_title", "fields": {"title": "Bracket", "rev": "B"}}),
    "set_view": (FULL, lambda e: {"op": "set_view", "view": _view(e)["id"], "scale": 2, "hidden": False}),
    "add_dimension": (BASE, _dimension),
    "set_dimension": (BASE + [_dimension], lambda e: {"op": "set_dimension", "id": _last(e), "pos": [30.0, 30.0],
                                                      "dp": 3, "text": "REF"}),
    "add_note": (BASE, NOTE),
    "add_balloon": (BASE, _balloon),
    "auto_balloons": (BASE, lambda e: {"op": "auto_balloons", "view": _view(e)["id"]}),
    "add_bom": (BASE, {"op": "add_bom"}),
    "auto_layout": (FULL, {"op": "auto_layout"}),
    "refresh": (FULL, {"op": "refresh"}),
    "move_item": (BASE + [NOTE], lambda e: {"op": "move_item", "item": _last(e), "delta": [5.5, 7.25]}),
    "set_value": (BASE + [NOTE], lambda e: {"op": "set_value", "item": _last(e), "key": ["text"], "value": "Deburr"}),
    "add_item": (BASE, {"op": "add_item", "list": "annots",
                        "item": {"id": "N20", "type": "note", "text": "x", "pos": [1.0, 2.0], "height": 3.5}}),
    "remove_items": (BASE + [NOTE], lambda e: {"op": "remove_items", "list": "annots", "ids": [_last(e)]}),
    "undo": (FULL, {"op": "undo"}),
    "redo": (FULL + [{"op": "undo"}], {"op": "redo"}),
    "save": (BASE, None),
}


def _submit(e, edit):
    e.submit_edit("T2", edit(e) if callable(edit) else edit)


def _invert(e, before, after):
    inv = inverse_ops(before, after, "drawing")
    for op in json.loads(json.dumps(inv)):
        e.submit_edit("T2", op)
    return inv


@pytest.mark.parametrize("op", sorted(CASES))
def test_the_inverse_puts_the_drawing_back(op, drawing, tmp_path):
    setup, edit = CASES[op]
    for step in setup:
        _submit(drawing, step)
    before = _data(drawing)
    _submit(drawing, edit or {"op": "save", "path": str(tmp_path / "d.fdwg")})
    after = _data(drawing)
    assert bool(_invert(drawing, before, after)) == (op not in ("refresh", "save"))
    assert _sheet(_data(drawing)) == _sheet(before)


def test_every_drawing_op_has_a_rule_and_a_round_trip():
    assert set(CASES) == set(DRAWING_OPS) and set(DRAWING_OPS) <= set(RULES["drawing"])
    assert missing_rules() == []


def test_a_restore_edit_that_does_not_fit_is_refused(drawing):
    for step in BASE + [_projected, NOTE]:
        _submit(drawing, step)
    before = _data(drawing)
    base, note = before["views"][0]["id"], before["annots"][0]["id"]
    for edit in ({"op": "remove_items", "list": "views", "ids": [base]},          # the projected view is on it
                 {"op": "move_item", "item": note, "delta": [1, 1], "expect": [0, 0]},
                 {"op": "set_value", "item": note, "key": ["text"], "value": "y", "expect": "z"},
                 {"op": "add_item", "list": "annots", "item": before["annots"][0]},
                 {"op": "set_value", "item": None, "key": ["source"],
                  "value": {**SOURCE, "document": "doc-other"}}):
        with pytest.raises(EngineError):
            drawing.submit_edit("T2", edit)
    assert _sheet(_data(drawing)) == _sheet(before)


# --------------------------------------------------------------------------- two people, hosted

class Two:
    """A and B on a new Drawing tab of the hosted Bracket, its source set by the seed's person."""

    def __init__(self, env):
        self.env = env
        self.a, self.b = uuid.uuid4(), uuid.uuid4()
        for pid, name in ((self.a, "A"), (self.b, "B")):
            env.sql("INSERT INTO person (id, email, name) VALUES (%s, %s, %s) RETURNING id",
                    (pid, f"{name.lower()}@example.test", name))
        self.s = env.session()
        self.s.person = env.person
        self.tab = self.s.add_tab("drawing", "Sheet")
        self.edit({"op": "set_source", "source": {**SOURCE, "tab": "T1"}}, env.person)

    def edit(self, edit, person):
        self.s.submit_edit(self.tab, edit, person)

    def data(self):
        return json.loads(self.env.store().read_tab(self.tab))

    def views(self):
        return {v["id"]: v for v in self.data()["views"]}

    def notes(self):
        return {a["id"]: a for a in self.data()["annots"]}


def _rel(views, child, parent):
    return _round([views[child]["o"][k] - views[parent]["o"][k] for k in (0, 1)])


def test_a_undoes_their_projected_view_and_b_s_move_of_the_base_view_stays(env):
    t = Two(env)
    t.edit(FRONT, t.b)
    (base,) = t.views()
    t.edit({"op": "add_projected_view", "parent": base, "point": [260.0, 120.0]}, t.a)
    (added,) = set(t.views()) - {base}
    offset = _rel(t.views(), added, base)
    t.edit({"op": "move_view", "view": base, "delta": [11.5, 7.0]}, t.b)
    moved = t.views()[base]["o"]
    out = undo(t.s, t.a)
    assert out["skipped"] == [] and [x["feature"] for x in out["applied"]] == [[added]]
    assert list(t.views()) == [base] and t.views()[base]["o"] == moved
    redo(t.s, t.a)                                       # it comes back lined up with where the base view is now
    assert _rel(t.views(), added, base) == offset


def test_a_s_move_of_a_note_b_moved_since_is_skipped_and_reported(env):
    t = Two(env)
    t.edit(NOTE, t.a)
    (note,) = t.notes()
    t.edit({"op": "move_item", "item": note, "delta": [10.0, 0.0]}, t.a)
    t.edit({"op": "move_item", "item": note, "delta": [0.0, 20.0]}, t.b)
    out = undo(t.s, t.a)
    assert out["applied"] == []
    assert out["skipped"] == [{"tab": t.tab, "feature": note, "key": ["pos"], "reason": "changed", "by": "B"}]
    assert t.notes()[note]["pos"] == [50.0, 60.0]


def test_a_s_undo_of_a_delete_brings_the_view_back_where_its_parent_is_now(env):
    t = Two(env)
    t.edit(FRONT, t.b)
    (base,) = t.views()
    t.edit({"op": "add_projected_view", "parent": base, "point": [260.0, 120.0]}, t.b)
    (child,) = set(t.views()) - {base}
    offset = _rel(t.views(), child, base)
    t.edit({"op": "delete_items", "ids": [child]}, t.a)
    t.edit({"op": "move_view", "view": base, "delta": [-9.0, 4.0]}, t.b)
    assert undo(t.s, t.a)["skipped"] == []
    assert _rel(t.views(), child, base) == offset


def test_a_deleted_item_is_gone_and_a_view_b_built_on_stays(env):
    t = Two(env)
    t.edit(NOTE, t.a)
    (note,) = t.notes()
    t.edit({"op": "move_item", "item": note, "delta": [10.0, 0.0]}, t.a)
    t.edit({"op": "delete_items", "ids": [note]}, t.b)
    (skip,) = undo(t.s, t.a)["skipped"]
    assert (skip["feature"], skip["reason"], skip["by"]) == (note, "gone", "B")
    t.edit(FRONT, t.a)
    (base,) = t.views()
    t.edit({"op": "add_projected_view", "parent": base, "point": [260.0, 120.0]}, t.b)
    (skip,) = undo(t.s, t.a)["skipped"]
    assert (skip["feature"], skip["reason"], skip["by"]) == (base, "clash", "B")
    assert len(t.views()) == 2
