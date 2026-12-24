"""Inverse ops for Assembly and Variable Studio edits (freeshape/hosted/inverse.py, I5.3).

Each case opens the hinge Document (Part Studio T1, Assembly T2) or a Variable Studio in an InProcessEngine, runs the
case's setup edits, applies one edit, takes `inverse_ops` of the tab data before and after, applies the inverse
(through JSON, as stored) and expects the tab data from before. Every op of ASSEMBLY_OPS and VARIABLES_OPS has a case.
The rule table names the inverse of every op of STUDIO_OPS, ASSEMBLY_OPS and VARIABLES_OPS."""
import base64
import copy
import json
import os
import shutil
import sys

import pytest

from freeshape import kernel as K
from freeshape.engine import EngineError, InProcessEngine
from freeshape.engine.contract import ASSEMBLY_OPS, STUDIO_OPS, VARIABLES_OPS
from freeshape.hosted import inverse as INV
from freeshape.hosted.inverse import RULES, inverse_ops, item_hash, missing_rules

sys.path.insert(0, os.path.dirname(__file__))
from test_hosted_microversions import env  # noqa: E402,F401 -- a fixture

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HINGE = os.path.join(ROOT, "examples", "documents", "hinge")
ASM, VARS = "T2", "T9"
EYE = [[1.0, 0, 0, 0], [0, 1.0, 0, 0], [0, 0, 1.0, 0], [0, 0, 0, 1.0]]
SHIFT = [[1.0, 0, 0, 5.0], [0, 1.0, 0, 0], [0, 0, 1.0, 0], [0, 0, 0, 1.0]]
ID_OPS = {"insert", "insert_step", "add_origin_connector"}      # take a fresh id: `id_counter` is not put back (I6.1)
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


RENAME = {"op": "rename", "id": "I2", "name": "Lid"}
ASSEMBLY_CASES = [   # (op, setup edits, the edit or a function (engine, tmp_path) giving it)
    ("move_instance", [], {"op": "move_instance", "instance": "I2", "T": SHIFT}),
    ("set_hidden", [], {"op": "set_hidden", "instance": "I3", "value": True}),
    ("set_fixed", [], {"op": "set_fixed", "instance": "I2", "value": True}),
    ("set_suppressed", [], {"op": "set_suppressed", "mate": "M5", "value": True}),
    ("insert", [], {"op": "insert", "tab": "T1", "part": "F4/1"}),
    ("insert_step", [], lambda eng, tmp: {"op": "insert_step", "data": _step_data(tmp), "filename": "box.step"}),
    ("add_origin_connector", [], {"op": "add_origin_connector", "instance": "I2"}),
    ("rename", [], RENAME),
    ("delete_instances", [], {"op": "delete_instances", "ids": ["I3"]}),
    ("delete_mates", [], {"op": "delete_mates", "ids": ["M4"]}),
    ("solve", [{"op": "move_instance", "instance": "I3", "T": SHIFT, "solve": False}], {"op": "solve"}),
    ("refresh", [], {"op": "refresh"}),
    ("move_begin", [], {"op": "move_begin", "instance": "I2"}),
    ("move_to", [{"op": "move_begin", "instance": "I2"}], {"op": "move_to", "T": SHIFT}),
    ("move_end", [{"op": "move_begin", "instance": "I2"}, {"op": "move_to", "T": SHIFT}], {"op": "move_end"}),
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
        eng.submit_edit(ASM, e)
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
    for kind, ops in (("studio", STUDIO_OPS), ("assembly", ASSEMBLY_OPS), ("variables", VARIABLES_OPS)):
        assert set(ops) <= set(RULES[kind]), kind
        assert all(isinstance(RULES[kind][op], str) and RULES[kind][op] for op in ops)


@pytest.mark.parametrize("kind", ["studio", "assembly", "variables"])
def test_a_new_contract_op_without_a_rule_fails_the_check(kind):
    contract = {k: dict(v) for k, v in INV.CONTRACT.items()}
    contract[kind]["frobnicate"] = "a fake op"
    assert missing_rules(contract) == [(kind, "frobnicate")]


def test_a_drawing_has_no_inverse_yet():
    with pytest.raises(ValueError):
        inverse_ops({}, {}, "drawing")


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
