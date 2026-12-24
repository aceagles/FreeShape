"""Inverse ops for Part Studio edits (freeshape/hosted/inverse.py, I5.2).

Each case applies one edit to the Bracket in an InProcessEngine, takes `inverse_ops` of the tab data before and
after, applies the inverse and expects the tab data from before, byte for byte as JSON. The last test commits edits
through a HostedSession and reads `microversion.inverse` back from Postgres."""
import copy
import json
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))

import pytest  # noqa: E402

from freeshape import history as H  # noqa: E402
from freeshape.engine.executor import InProcessEngine  # noqa: E402
from freeshape.hosted.inverse import feature_hash, inverse_ops  # noqa: E402
from test_hosted_microversions import env, BRACKET, TAB  # noqa: E402,F401 -- env is a fixture

MIRROR = {"id": "M1", "type": "mirror", "name": "Mirror 1", "suppressed": False,
          "params": {"parts": [], "plane": {"kind": "std", "name": "Right"}, "op": "add"}}


def _studio():
    """An engine holding the Bracket plus a Mirror (whose `plane` param is a dict, for a nested key)."""
    eng = InProcessEngine(meshes=False)
    with open(os.path.join(BRACKET, "bracket.fshape"), "rb") as fh:
        eng.open_tab_data("studio", fh.read(), TAB, "bracket")
    eng.submit_edit(TAB, {"op": "add_feature", "feature": copy.deepcopy(MIRROR)})
    return eng


def _data(eng):
    return json.loads(eng.tab_data(TAB))


def _feature(data, fid):
    return next(f for f in data["features"] if f["id"] == fid)


def _moved_slot(eng):
    """replace_feature of the "Slot" sketch with one point moved 1 mm."""
    f = copy.deepcopy(_feature(_data(eng), "F6"))
    f["params"]["sketch"]["points"]["p1"][0] -= 1.0
    return {"op": "replace_feature", "feature": f}


CASES = [   # (name, the edit or a function of the engine giving it, the ops its inverse should be)
    ("set_param flat", {"op": "set_param", "feature": "F2", "key": "depth", "value": 25.0}, ["set_param"]),
    ("set_param nested", {"op": "set_param", "feature": "M1", "key": ["plane", "name"], "value": "Front"},
     ["set_param"]),
    ("add_feature", {"op": "add_feature", "index": 3, "feature": {
        "id": "F9", "type": "fillet", "name": "Fillet 2", "suppressed": False,
        "params": {"edges": [], "radius": 2.0}}}, ["delete_features"]),
    ("delete_features", {"op": "delete_features", "ids": ["F3", "F8"]}, ["add_feature", "add_feature"]),
    ("rename_feature", {"op": "rename_feature", "feature": "F5", "name": "Bolt hole"}, ["rename_feature"]),
    ("set_suppressed", {"op": "set_suppressed", "feature": "F7", "value": True}, ["set_suppressed"]),
    ("sketch replace_feature", _moved_slot, ["replace_feature"]),
]


@pytest.mark.parametrize("name,edit,kinds", CASES, ids=[c[0] for c in CASES])
def test_the_inverse_puts_the_part_studio_back(name, edit, kinds):
    eng = _studio()
    before = _data(eng)
    eng.submit_edit(TAB, edit(eng) if callable(edit) else edit)
    after = _data(eng)
    assert after != before
    inv = inverse_ops(before, after)
    assert [op["op"] for op in inv] == kinds
    for op in json.loads(json.dumps(inv)):          # as stored: through JSON
        eng.submit_edit(TAB, op)
    assert _data(eng) == before
    assert H._same(H.snapshot(eng._get(TAB).doc), H.snapshot(_reopened(before)))


def _reopened(data):
    eng = InProcessEngine(meshes=False)
    eng.open_tab_data("studio", json.dumps(data).encode(), TAB, "bracket")
    return eng._get(TAB).doc


@pytest.mark.parametrize("edit", [c[1] for c in CASES[:2]], ids=[c[0] for c in CASES[:2]])
def test_a_set_param_inverse_expects_the_value_the_op_set(edit):
    eng = _studio()
    before = _data(eng)
    eng.submit_edit(TAB, edit)
    (op,) = inverse_ops(before, _data(eng))
    assert op["feature"] == edit["feature"] and op["key"] == edit["key"]
    assert op["expect"] == edit["value"]
    keys = edit["key"] if isinstance(edit["key"], list) else [edit["key"]]
    node = _feature(before, edit["feature"])["params"]
    for k in keys:
        node = node[k]
    assert op["value"] == node


def test_a_sketch_inverse_is_the_old_feature_expecting_the_new_hash():
    eng = _studio()
    before = _data(eng)
    eng.submit_edit(TAB, _moved_slot(eng))
    after = _data(eng)
    (op,) = inverse_ops(before, after)
    assert op["feature"] == _feature(before, "F6")
    assert op["expect_hash"] == feature_hash(_feature(after, "F6"))


def test_removed_features_come_back_at_their_old_index():
    eng = _studio()
    before = _data(eng)
    eng.submit_edit(TAB, {"op": "delete_features", "ids": ["F3", "F8"]})
    inv = inverse_ops(before, _data(eng))
    assert [(op["feature"]["id"], op["index"]) for op in inv] == [("F3", 2), ("F8", 7)]


def test_view_changes_have_no_inverse():
    eng = _studio()
    before = _data(eng)
    eng.submit_edit(TAB, {"op": "set_rollback", "index": 2})
    eng.submit_edit(TAB, {"op": "set_features_hidden", "ids": ["F1"], "value": True})
    assert _data(eng) != before
    assert inverse_ops(before, _data(eng)) == []


def test_feature_changes_name_the_feature_and_its_changed_keys():
    eng = _studio()
    before = _data(eng)
    for e in (CASES[0][1], CASES[1][1], {"op": "delete_features", "ids": ["F8"]}):
        eng.submit_edit(TAB, e)
    by = {c["id"]: c for c in H.feature_changes(before, _data(eng))}
    assert by["F2"]["keys"] == [["depth"]] and by["F2"]["lines"] == ["Depth: 40 mm → 25 mm"]
    assert by["M1"]["keys"] == [["plane", "name"]]
    assert by["F8"]["kind"] == "removed" and by["F8"]["keys"] == []
    assert {c["name"] for c in by.values()} == {"Extrude 1", "Mirror 1", "Chamfer 1"}


def test_a_hosted_session_stores_the_inverse_with_each_microversion(env):
    s = env.session()
    # the first edit also rewrites the seeded desktop part refs ("F2:1") in the hosted id form ("F2/1"): measure
    # from the head after it
    s.submit_edit(TAB, {"op": "set_param", "feature": "F2", "key": "depth", "value": 30.0})
    seed = json.loads(env.store().read_tab(TAB))
    s.submit_edits(TAB, [{"op": "set_param", "feature": "F2", "key": "depth", "value": 21.0},
                         {"op": "rename_feature", "feature": "F2", "name": "Base"}])
    (inverse,) = env.sql("SELECT inverse FROM microversion WHERE id = %s", (env.head(),))[0]
    assert sorted(op["op"] for op in inverse) == ["rename_feature", "set_param"]
    assert next(op for op in inverse if op["op"] == "set_param")["expect"] == 21.0
    s.submit_edits(TAB, inverse)
    assert json.loads(env.store().read_tab(TAB))["features"] == seed["features"]
    (undo_inverse,) = env.sql("SELECT inverse FROM microversion WHERE id = %s", (env.head(),))[0]
    assert sorted(op["op"] for op in undo_inverse) == ["rename_feature", "set_param"]
