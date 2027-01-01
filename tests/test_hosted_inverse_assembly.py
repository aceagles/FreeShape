"""Inverse ops for Assembly and Variable Studio edits (freeshape/hosted/inverse.py, I5.3).

Each case opens the hinge Document (Part Studio T1, Assembly T2) or a Variable Studio in an InProcessEngine, runs the
case's setup edits, applies one edit, takes `inverse_ops` of the tab data before and after, applies the inverse
(through JSON, as stored) and expects the tab data from before. Every op of ASSEMBLY_OPS and VARIABLES_OPS has a case.
The rule table names the inverse of every op of STUDIO_OPS, ASSEMBLY_OPS, DRAWING_OPS and
VARIABLES_OPS (the Drawing's cases are in test_hosted_drawing_undo.py)."""
import base64
import copy
import json
import os
import shutil
import sys

import pytest

from freeshape import kernel as K
from freeshape.engine import EngineError, InProcessEngine
from freeshape.engine.contract import ASSEMBLY_OPS, DRAWING_OPS, STUDIO_OPS, VARIABLES_OPS
from freeshape.hosted import inverse as INV
from freeshape.hosted.inverse import RULES, inverse_ops, item_hash, missing_rules

sys.path.insert(0, os.path.dirname(__file__))
from scripts.smoke import mates_common as MC  # noqa: E402
from test_hosted_microversions import env  # noqa: E402,F401 -- a fixture
from test_standard_ops import SCREW, Project, _picks  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HINGE = os.path.join(ROOT, "examples", "documents", "hinge")
ASM, VARS = "T2", "T9"
EYE = [[1.0, 0, 0, 0], [0, 1.0, 0, 0], [0, 0, 1.0, 0], [0, 0, 0, 1.0]]
SHIFT = [[1.0, 0, 0, 5.0], [0, 1.0, 0, 0], [0, 0, 1.0, 0], [0, 0, 0, 1.0]]
M5X16 = {"size": "M5", "length": 16}
# 30 degrees about the hinge pin (z through (15, 20, 13)): a drag's T. FS-78's move_to slides for a T that only
# translates, and the hinge's arm cannot slide, so SHIFT would leave it where it is.
_C, _S = 0.8660254037844387, 0.5
TURN_T = [[_C, -_S, 0, 15.0 - (_C * 15.0 - _S * 20.0)], [_S, _C, 0, 20.0 - (_S * 15.0 + _C * 20.0)], [0, 0, 1.0, 0],
          [0, 0, 0, 1.0]]
# take a fresh id: `id_counter` is not put back (I6.1)
ID_OPS = {"insert", "insert_step", "add_origin_connector", "insert_standard"}
NO_CHANGE = {"move_begin", "move_end", "save", "refresh"}       # leave the hinge's data as it was: no inverse


def _hinge(tmp_path):
    folder = str(tmp_path / "Hinge")
    shutil.copytree(HINGE, folder)
    eng = InProcessEngine(meshes=False)
    eng.open_tab(os.path.join(folder, "hinge_parts.fshape"), tab="T1")
    eng.open_tab(os.path.join(folder, "hinge.fasm"), tab=ASM)
    return eng


def _data(eng, tab=ASM):
    return json.loads(eng.tab_data(tab))


def _item(eng, lst, iid):
    return next(x for x in _data(eng)[lst] if x["id"] == iid)


def _step_data(tmp_path):
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
    from OCP.gp import gp_Pnt
    path = str(tmp_path / "box.step")
    K.export_step([BRepPrimAPI_MakeBox(gp_Pnt(0, 40, 0), 10.0, 10.0, 10.0).Shape()], path)
    with open(path, "rb") as fh:
        return base64.b64encode(fh.read()).decode("ascii")


def _new_mate(eng, tmp_path):
    m = copy.deepcopy(_item(eng, "mates", "M5"))
    m.update(id="M9", name="Revolute 2")
    m.pop("values", None)
    return {"op": "add_mate", "mate": m}


def _edited_mate(eng, tmp_path):
    m = copy.deepcopy(_item(eng, "mates", "M5"))
    m["name"], m["offset"] = "Hinge pin", 2.0
    return {"op": "replace_mate", "mate": m}


def _set_name(eng, tmp_path):
    return {"op": "set_value", "item": "I2", "key": ["name"], "value": "Lid",
            "expect": _item(eng, "instances", "I2")["name"]}


def _add_group(eng, tmp_path):
    return {"op": "add_item", "list": "groups", "item": {"id": "G20", "name": "Group 1", "instances": ["I2", "I3"]}}


def _remove_mate(eng, tmp_path):
    return {"op": "remove_items", "list": "mates", "ids": ["M5"]}


def _replace_instance(eng, tmp_path):
    i = copy.deepcopy(_item(eng, "instances", "I3"))
    i["name"], i["color"] = "Pin <2>", [0.2, 0.4, 0.6]
    return {"op": "replace_item", "list": "instances", "item": i}


def _save(eng, tmp_path):
    return {"op": "save", "path": str(tmp_path / "Hinge" / "hinge.fasm")}


def _standard_ids(eng, tab=ASM):
    return [i["id"] for i in _data(eng, tab)["instances"] if i["source"].get("kind") == "standard"]


def _longer_screws(eng, tmp_path):
    return {"op": "set_standard_params", "ids": _standard_ids(eng), "params": {"length": 25}}


def _relation(rid, a, b, rtype="gear", dof="rz", **kw):
    return {"id": rid, "type": rtype, "name": f"Relation {rid}", "a": {"mate": a, "dof": dof},
            "b": {"mate": b, "dof": dof}, "ratio": 1.0, "reverse": False, "suppressed": False, **kw}


RENAME = {"op": "rename", "id": "I2", "name": "Lid"}
FREE_SCREWS = {"op": "insert_standard", "type": SCREW, "params": M5X16, "quantity": 2}
GEAR = {"op": "add_relation", "relation": _relation("R20", "M5", "M9")}     # M9: the second revolute _new_mate adds
GEARED = [_new_mate, GEAR]
ASSEMBLY_CASES = [   # (op, setup edits, the edit; an edit may be a function (engine, tmp_path) giving it)
    ("move_instance", [], {"op": "move_instance", "instance": "I2", "T": SHIFT}),
    ("set_hidden", [], {"op": "set_hidden", "instance": "I3", "value": True}),
    ("set_fixed", [], {"op": "set_fixed", "instance": "I2", "value": True}),
    ("set_suppressed", [], {"op": "set_suppressed", "mate": "M5", "value": True}),
    ("insert", [], {"op": "insert", "tab": "T1", "part": "F4/1"}),
    ("insert_step", [], lambda eng, tmp: {"op": "insert_step", "data": _step_data(tmp), "filename": "box.step"}),
    ("add_origin_connector", [], {"op": "add_origin_connector", "instance": "I2"}),
    ("insert_standard", [], FREE_SCREWS),
    ("set_standard_params", [FREE_SCREWS], _longer_screws),
    ("rename", [], RENAME),
    ("delete_instances", [], {"op": "delete_instances", "ids": ["I3"]}),
    ("delete_mates", [], {"op": "delete_mates", "ids": ["M4"]}),
    ("solve", [{"op": "move_instance", "instance": "I3", "T": SHIFT, "solve": False}], {"op": "solve"}),
    ("refresh", [], {"op": "refresh"}),
    ("move_begin", [], {"op": "move_begin", "instance": "I2"}),
    ("move_to", [{"op": "move_begin", "instance": "I2"}], {"op": "move_to", "T": TURN_T}),
    ("move_end", [{"op": "move_begin", "instance": "I2"}, {"op": "move_to", "T": TURN_T}], {"op": "move_end"}),
    ("add_relation", [_new_mate], GEAR),
    ("replace_relation", GEARED, {"op": "replace_relation", "relation": _relation("R20", "M5", "M9", ratio=3.0,
                                                                                  reverse=True)}),
    ("set_relation_suppressed", GEARED, {"op": "set_relation_suppressed", "relation": "R20", "value": True}),
    ("delete_relation", GEARED, {"op": "delete_relation", "relation": "R20"}),
    ("add_mate", [], _new_mate),
    ("replace_mate", [], _edited_mate),
    ("undo", [RENAME], {"op": "undo"}),
    ("redo", [RENAME, {"op": "undo"}], {"op": "redo"}),
    ("save", [], _save),
    ("set_value", [], _set_name),
    ("add_item", [], _add_group),
    ("remove_items", [], _remove_mate),
    ("replace_item", [], _replace_instance),
]


def test_every_assembly_and_variables_op_has_a_case():
    assert sorted(c[0] for c in ASSEMBLY_CASES) == sorted(ASSEMBLY_OPS)
    assert sorted(c[0] for c in VARIABLES_CASES) == sorted(VARIABLES_OPS)


@pytest.mark.parametrize("op,setup,edit", ASSEMBLY_CASES, ids=[c[0] for c in ASSEMBLY_CASES])
def test_the_inverse_puts_the_assembly_back(op, setup, edit, tmp_path):
    eng = _hinge(tmp_path)
    for e in setup:
        eng.submit_edit(ASM, e(eng, tmp_path) if callable(e) else e)
    before = _data(eng)
    eng.submit_edit(ASM, edit(eng, tmp_path) if callable(edit) else edit)
    after = _data(eng)
    inv = inverse_ops(before, after, "assembly")
    assert bool(inv) == (after != before) == (op not in NO_CHANGE)
    for o in json.loads(json.dumps(inv)):          # as stored: through JSON
        eng.submit_edit(ASM, o)
    restored = _data(eng)
    if op in ID_OPS:                                # the fresh id stays used
        assert restored.pop("id_counter") > before.get("id_counter", 0)
    assert restored == before


def test_insert_step_naming_a_blob_and_its_inverse_put_the_assembly_back(tmp_path):
    """insert_step with `blob` (hosted mode: the file is in the tab's blobs, the edit names its key) inserts as
    `data` does, and the same rule undoes it; the edit and its inverse never carry the file."""
    from freeshape import blobstore
    eng = _hinge(tmp_path)
    raw = base64.b64decode(_step_data(tmp_path))
    key = blobstore.store_for(str(tmp_path / "Hinge" / "hinge.fasm")).put(raw)
    before = _data(eng)
    eng.submit_edit(ASM, {"op": "insert_step", "blob": key, "filename": "box.step"})
    after = _data(eng)
    new = [i for i in after["instances"] if i["id"] not in {j["id"] for j in before["instances"]}]
    assert [i["source"]["blob"] for i in new] == [key]
    inv = inverse_ops(before, after, "assembly")
    assert len(json.dumps(inv)) < 4096
    for o in json.loads(json.dumps(inv)):
        eng.submit_edit(ASM, o)
    restored = _data(eng)
    assert restored.pop("id_counter") > before.get("id_counter", 0)
    assert restored == before
    for bad in ({"blob": "0" * 64}, {"blob": key, "data": _step_data(tmp_path)}, {}):
        with pytest.raises(EngineError, match="insert_step"):
            eng.submit_edit(ASM, {"op": "insert_step", "filename": "x.step", **bad})
    assert _data(eng)["instances"] == before["instances"]


# FS-78 (browser-client): the drag ops' newer forms. move_begin may carry the first move, move_to may be a point, a
# typed turn or a typed slide, and move_end may cancel the drag; each changes the data, and the diff puts it back.
# The hinge's I2 turns about z through (15, 20, 13) and cannot slide, so a slide or a point may move nothing.
BEGIN = {"op": "move_begin", "instance": "I2"}
TURN = {"axis": [0.0, 0.0, 1.0], "origin": [15.0, 20.0, 13.0], "angle": 30.0}
DRAG_FORMS = [   # (case, setup edits, the edit, must it change the data)
    ("move_begin with T", [], {**BEGIN, "T": TURN_T}, True),
    ("move_begin with turn", [], {**BEGIN, "turn": TURN}, True),
    ("move_to turn", [BEGIN], {"op": "move_to", "turn": TURN}, True),
    ("move_to slide", [BEGIN], {"op": "move_to", "slide": {"axis": [1.0, 0.0, 0.0], "distance": 4.0}}, None),
    ("move_to point", [BEGIN], {"op": "move_to", "point": {"local": [0.0, 0.0, 0.0], "target": [40.0, 40.0, 13.0]},
                                "exact": True}, None),
    ("move_end cancel", [BEGIN, {"op": "move_to", "turn": TURN}], {"op": "move_end", "cancel": True}, True),
]


@pytest.mark.parametrize("case,setup,edit,changes", DRAG_FORMS, ids=[c[0] for c in DRAG_FORMS])
def test_the_inverse_puts_back_each_newer_form_of_a_drag(case, setup, edit, changes, tmp_path):
    eng = _hinge(tmp_path)
    for e in setup:
        eng.submit_edit(ASM, e)
    before = _data(eng)
    eng.submit_edit(ASM, edit)
    after = _data(eng)
    inv = inverse_ops(before, after, "assembly")
    assert bool(inv) == (after != before)
    if changes is not None:
        assert (after != before) is changes, case
    for o in json.loads(json.dumps(inv)):
        eng.submit_edit(ASM, o)
    assert _data(eng) == before

def test_an_added_or_removed_instance_is_one_whole_item_op(tmp_path):
    eng = _hinge(tmp_path)
    before = _data(eng)
    eng.submit_edit(ASM, {"op": "delete_instances", "ids": ["I3"]})
    inv = inverse_ops(before, _data(eng), "assembly")
    adds = [o for o in inv if o["op"] == "add_item"]
    assert {(o["list"], o["item"]["id"]) for o in adds} >= {("instances", "I3")}
    assert next(o for o in adds if o["list"] == "instances") == {
        "op": "add_item", "list": "instances", "item": before["instances"][2], "index": 2}
    before = _data(eng)
    eng.submit_edit(ASM, {"op": "insert", "tab": "T1", "part": "F4/1"})
    after = _data(eng)
    (rm,) = [o for o in inverse_ops(before, after, "assembly") if o["op"] == "remove_items"]
    new = after["instances"][-1]
    assert rm == {"op": "remove_items", "list": "instances", "ids": [new["id"]],
                  "expect_hashes": {new["id"]: item_hash(new)}}


def test_a_value_inside_an_item_is_a_key_path_with_expect(tmp_path):
    eng = _hinge(tmp_path)
    before = _data(eng)
    eng.submit_edit(ASM, {"op": "set_hidden", "instance": "I3", "value": True})
    assert inverse_ops(before, _data(eng), "assembly") == [
        {"op": "set_value", "item": "I3", "key": ["hidden"], "value": False, "expect": True}]


def test_an_inverse_whose_target_changed_since_is_refused(tmp_path):
    eng = _hinge(tmp_path)
    before = _data(eng)
    eng.submit_edit(ASM, RENAME)
    (op,) = inverse_ops(before, _data(eng), "assembly")
    eng.submit_edit(ASM, {"op": "rename", "id": "I2", "name": "Lid 2"})
    moved = _data(eng)
    with pytest.raises(EngineError, match="changed since"):
        eng.submit_edit(ASM, op)
    eng.submit_edit(ASM, {"op": "insert", "tab": "T1", "part": "F4/1"})
    after = _data(eng)
    rm = next(o for o in inverse_ops(moved, after, "assembly") if o["op"] == "remove_items")
    eng.submit_edit(ASM, {"op": "rename", "id": after["instances"][-1]["id"], "name": "Other"})
    with pytest.raises(EngineError, match="changed since"):
        eng.submit_edit(ASM, rm)


# =========================================================================== Standard parts and relations

def _undo(eng, tab, before, after):
    """Apply inverse_ops(before, after) to `tab` as stored (through JSON). Returns (the inverse, the tab data then)."""
    inv = inverse_ops(before, after, "assembly")
    for o in json.loads(json.dumps(inv)):
        eng.submit_edit(tab, o)
    return inv, _data(eng, tab)


def _plate(tmp_path):
    """test_standard_ops's Document: a plate with two M5 clearance holes, fixed in an Assembly. Returns (engine, the
    Assembly tab, a hole-rim pick per hole)."""
    eng = InProcessEngine(meshes=False)
    _, asm = Project(tmp_path).open(eng)
    return eng, asm, _picks(eng, asm)[1]


def test_a_standard_part_on_each_hole_goes_with_its_mate(tmp_path):
    eng, asm, picks = _plate(tmp_path)
    before = _data(eng, asm)
    eng.submit_edit(asm, {"op": "insert_standard", "type": SCREW, "params": M5X16, "picks": picks})
    after = _data(eng, asm)
    screws, mates = after["instances"][1:], after["mates"]
    assert len(screws) == len(mates) == 2 and not before["mates"]
    assert {m["b"]["inst"] for m in mates} == {i["id"] for i in screws}
    inv, restored = _undo(eng, asm, before, after)
    assert inv == [          # each Mate before the instance it holds
        {"op": "remove_items", "list": "mates", "ids": [m["id"] for m in mates],
         "expect_hashes": {m["id"]: item_hash(m) for m in mates}},
        {"op": "remove_items", "list": "instances", "ids": [i["id"] for i in screws],
         "expect_hashes": {i["id"]: item_hash(i) for i in screws}}]
    assert restored.pop("id_counter") > before.get("id_counter", 0)
    assert restored == before
    # the other way: deleting a seated screw takes its Mate, and the inverse brings both back where they were
    eng.submit_edit(asm, {"op": "insert_standard", "type": SCREW, "params": M5X16, "picks": picks})
    before = _data(eng, asm)
    eng.submit_edit(asm, {"op": "delete_instances", "ids": [before["instances"][1]["id"]]})
    inv, restored = _undo(eng, asm, before, _data(eng, asm))
    assert [(o["op"], o["list"], o["item"]["id"], o["index"]) for o in inv] == [
        ("add_item", "instances", before["instances"][1]["id"], 1), ("add_item", "mates", before["mates"][0]["id"], 0)]
    assert restored == before


def test_changed_standard_params_go_back_as_the_whole_old_instance(tmp_path):
    """A screw seated by its tip: a longer screw changes its params, its part name, the Mate's connector frame (the
    tip is at -length) and where the solve leaves it. The re-read after each restore edit re-derives the name and the
    frame from the params, so the instances go back whole and last."""
    eng, asm, picks = _plate(tmp_path)
    eng.submit_edit(asm, {"op": "insert_standard", "type": SCREW, "params": M5X16, "picks": picks})
    mate = copy.deepcopy(_data(eng, asm)["mates"][0])
    mate["b"] = {"inst": mate["b"]["inst"], "kind": "named", "name": "tip",
                 "frame": {"o": [0.0, 0.0, -16.0], "z": [0.0, 0.0, -1.0], "x": [1.0, 0.0, 0.0], "what": "tip"}}
    eng.submit_edit(asm, {"op": "replace_mate", "mate": mate})
    before = _data(eng, asm)
    ids = _standard_ids(eng, asm)
    eng.submit_edit(asm, {"op": "set_standard_params", "ids": ids, "params": {"length": 25}})
    after = _data(eng, asm)
    old, new = ({i["id"]: i for i in d["instances"]} for d in (before, after))
    assert [new[i]["source"]["params"]["length"] for i in ids] == [25, 25]
    assert new[ids[0]]["part_name"] != old[ids[0]]["part_name"]
    assert after["mates"][0]["b"]["frame"]["o"] == [0.0, 0.0, -25.0] != before["mates"][0]["b"]["frame"]["o"]
    assert new[ids[0]]["T"] != old[ids[0]]["T"]                        # the solve moved the tip-seated screw
    inv, restored = _undo(eng, asm, before, after)
    assert inv[-2:] == [{"op": "replace_item", "list": "instances", "item": old[i], "expect_hash": item_hash(new[i])}
                        for i in ids]
    assert all(o["op"] == "set_value" and o["item"] not in ids for o in inv[:-2]) and inv[:-2]
    assert restored == before
    # refused when the instance has changed since
    eng.submit_edit(asm, {"op": "set_standard_params", "ids": ids[:1], "params": {"length": 25}})
    (op,) = inverse_ops(before, _data(eng, asm), "assembly")[-1:]
    eng.submit_edit(asm, {"op": "rename", "id": ids[0], "name": "Long screw"})
    with pytest.raises(EngineError, match="changed since"):
        eng.submit_edit(asm, op)


def test_a_relation_comes_back_with_its_id_place_and_suppressed_flag(tmp_path):
    """Three relations on test_relation_ops's kind of scene (two revolutes, two sliders), the middle one suppressed."""
    a, mates = MC.mated_blocks("revolute", "revolute", "slider", "slider")
    path = str(tmp_path / "rel.fasm")
    a.save(path)
    r1, r2, s1, s2 = (m["id"] for m in mates)
    eng = InProcessEngine(meshes=False)
    tab = eng.open_tab(path)
    for r in (_relation("R1", r1, r2, ratio=2.0), _relation("R2", s1, s2, "linear", "tz", suppressed=True),
              _relation("R3", r2, r1)):
        eng.submit_edit(tab, {"op": "add_relation", "relation": r})
    before = _data(eng, tab)
    assert [(r["id"], r["suppressed"]) for r in before["relations"]] == [("R1", False), ("R2", True), ("R3", False)]

    def undone(edit):
        eng.submit_edit(tab, edit)
        after = _data(eng, tab)
        assert after != before
        inv, restored = _undo(eng, tab, before, after)
        assert restored == before
        return inv

    assert undone({"op": "delete_relation", "relation": "R2"}) == [
        {"op": "add_item", "list": "relations", "item": before["relations"][1], "index": 1}]
    assert undone({"op": "set_relation_suppressed", "relation": "R1", "value": True}) == [
        {"op": "set_value", "item": "R1", "key": ["suppressed"], "value": False, "expect": True}]
    assert undone({"op": "set_relation_suppressed", "relation": "R2", "value": False})[0] == {
        "op": "set_value", "item": "R2", "key": ["suppressed"], "value": True, "expect": False}
    assert undone({"op": "replace_relation", "relation": _relation("R1", r1, r2, ratio=3.0, reverse=True)}) == [
        {"op": "set_value", "item": "R1", "key": ["ratio"], "value": 2.0, "expect": 3.0},
        {"op": "set_value", "item": "R1", "key": ["reverse"], "value": False, "expect": True}]
    eng.submit_edit(tab, {"op": "add_relation", "relation": _relation("R4", s2, s1, "linear", "tz")})
    after = _data(eng, tab)
    inv, restored = _undo(eng, tab, before, after)
    assert inv == [{"op": "remove_items", "list": "relations", "ids": ["R4"],
                    "expect_hashes": {"R4": item_hash(after["relations"][-1])}}]
    assert restored == before


# =========================================================================== Variable Studio

ROWS = [("w", "20 mm"), ("h", "#w * 2"), ("d", "5 mm")]
VARIABLES_CASES = [
    ("add_row", {"op": "add_row", "name": "t", "expression": "1 mm", "index": 1}),
    ("set_row", {"op": "set_row", "index": 1, "expression": "#w * 3"}),
    ("remove_row", {"op": "remove_row", "index": 0}),
    ("save", None),
]


def _variables(tmp_path):
    eng = InProcessEngine(meshes=False)
    eng.new_tab("variables", name="Sizes", tab=VARS)
    for name, expr in ROWS:
        eng.submit_edit(VARS, {"op": "add_row", "name": name, "expression": expr})
    return eng


@pytest.mark.parametrize("op,edit", VARIABLES_CASES, ids=[c[0] for c in VARIABLES_CASES])
def test_the_inverse_puts_the_variable_studio_back(op, edit, tmp_path):
    eng = _variables(tmp_path)
    before = _data(eng, VARS)
    eng.submit_edit(VARS, edit or {"op": "save", "path": str(tmp_path / "sizes.fvars")})
    after = _data(eng, VARS)
    inv = inverse_ops(before, after, "variables")
    assert bool(inv) == (after != before) == (op != "save")
    for o in json.loads(json.dumps(inv)):
        eng.submit_edit(VARS, o)
    assert _data(eng, VARS) == before


def test_variable_row_inverses_carry_the_old_row_and_expect_the_new():
    before = {"rows": [{"name": n, "expression": e} for n, e in ROWS]}
    after = copy.deepcopy(before)
    after["rows"][1]["expression"] = "#w * 3"
    assert inverse_ops(before, after, "variables") == [
        {"op": "set_row", "index": 1, "expression": "#w * 2", "expect": {"name": "h", "expression": "#w * 3"}}]
    gone = {"rows": before["rows"][1:]}
    assert inverse_ops(before, gone, "variables") == [{"op": "add_row", "name": "w", "expression": "20 mm", "index": 0}]
    assert inverse_ops(gone, before, "variables") == [
        {"op": "remove_row", "index": 0, "expect": {"name": "w", "expression": "20 mm"}}]


def test_a_variable_row_inverse_is_refused_when_the_row_changed_since(tmp_path):
    eng = _variables(tmp_path)
    with pytest.raises(EngineError, match="is not"):
        eng.submit_edit(VARS, {"op": "set_row", "index": 1, "expression": "1",
                               "expect": {"name": "h", "expression": "x"}})
    assert _data(eng, VARS)["rows"][1]["expression"] == "#w * 2"


# =========================================================================== the rule table

def test_every_contract_op_has_an_inverse_rule():
    assert missing_rules() == []
    for kind, ops in (("studio", STUDIO_OPS), ("assembly", ASSEMBLY_OPS), ("variables", VARIABLES_OPS),
                      ("drawing", DRAWING_OPS)):
        assert set(ops) <= set(RULES[kind]), kind
        assert all(isinstance(RULES[kind][op], str) and RULES[kind][op] for op in ops)


@pytest.mark.parametrize("kind", ["studio", "assembly", "variables", "drawing"])
def test_a_new_contract_op_without_a_rule_fails_the_check(kind):
    contract = {k: dict(v) for k, v in INV.CONTRACT.items()}
    contract[kind]["frobnicate"] = "a fake op"
    assert missing_rules(contract) == [(kind, "frobnicate")]


def test_an_unknown_tab_kind_has_no_inverse():
    with pytest.raises(ValueError):
        inverse_ops({}, {}, "spreadsheet")


# =========================================================================== a hosted session stores the inverse

def test_a_hosted_variable_studio_edit_stores_its_inverse(env):
    """A Variable Studio tab committed beside the Bracket, edited through a HostedSession: its Microversion row holds
    the inverse, and submitting that inverse puts the rows back."""
    from freeshape.hosted.microversions import OP_FORMAT_VERSION
    from freeshape.variable_studio import VariableStudioDoc
    doc = VariableStudioDoc()
    doc.name = "Sizes"
    for name, expr in ROWS[:2]:
        doc.add_row(name, expr)
    store = env.store()
    manifest = json.loads(store.read_manifest())
    manifest["tabs"].append({"id": VARS, "kind": "variables", "file": "sizes.fvars", "name": "Sizes"})
    store.write_manifest(json.dumps(manifest).encode("utf-8"))
    store.place_tab(VARS, "sizes.fvars")
    store.write_tab(VARS, doc.to_data())
    store.commit([{"op": "add_tab"}], env.person, "add a Variable Studio", OP_FORMAT_VERSION)
    s = env.session()
    rows = json.loads(env.store().read_tab(VARS))["rows"]
    s.submit_edit(VARS, {"op": "set_row", "index": 1, "expression": "#w * 3"})
    (inverse,) = env.sql("SELECT inverse FROM microversion WHERE id = %s", (env.head(),))[0]
    assert inverse == [{"op": "set_row", "index": 1, "expression": "#w * 2",
                        "expect": {"name": "h", "expression": "#w * 3"}}]
    s.submit_edits(VARS, inverse)
    assert json.loads(env.store().read_tab(VARS))["rows"] == rows
