"""I2.3: the relation edits (add_relation, replace_relation, set_relation_suppressed, delete_relation) change an
Assembly as the matching AssemblyDoc method does, each is one undo step, a relation `_check_relation` refuses is
refused with nothing changed, and the Assembly's outputs list the relations through the wire format."""
import copy
import json

import pytest

from freeshape.engine import AssemblyOutputs, EngineError, InProcessEngine, wire
from freeshape.engine.contract import RelationOut
from scripts.smoke import mates_common as C


def _scene(tmp_path):
    """Two revolute mates and a slider, saved as an Assembly file. Returns (path, [mate ids])."""
    a, mates = C.mated_blocks("revolute", "revolute", "slider")
    path = str(tmp_path / "rel.fasm")
    a.save(path)
    return path, [m["id"] for m in mates]


@pytest.fixture
def scene(tmp_path):
    path, ids = _scene(tmp_path)
    eng = InProcessEngine()
    tab = eng.open_tab(path)
    yield eng, tab, ids
    eng.close()


def _rel(rid, m1, m2, rtype="gear", dof1="rz", dof2="rz", ratio=2.0, **kw):
    return {"id": rid, "type": rtype, "name": "R", "a": {"mate": m1, "dof": dof1}, "b": {"mate": m2, "dof": dof2},
            "ratio": ratio, "reverse": False, "suppressed": False, **kw}


def _doc(eng, tab):
    return eng._tabs[tab].doc if hasattr(eng, "_tabs") else eng.tabs[tab].doc


def _out(eng, tab):
    back = wire.from_wire(wire.to_wire(eng.outputs(tab)))
    assert isinstance(back, AssemblyOutputs)
    return back


def _stored(eng, tab):
    return copy.deepcopy(_doc(eng, tab).relations)


def test_add_relation_matches_the_doc_method_and_undo_reverses_it(scene, tmp_path):
    eng, tab, (m1, m2, _) = scene
    ref = InProcessEngine()
    rtab = ref.open_tab(str(tmp_path / "rel.fasm"))
    try:
        _doc(ref, rtab).add_relation(_rel("R1", m1, m2))
        eng.submit_edit(tab, {"op": "add_relation", "relation": _rel("R1", m1, m2)})
        assert _stored(eng, tab) == _stored(ref, rtab) and len(_stored(eng, tab)) == 1
        assert _stored(eng, tab)[0]["phase"] is not None
        eng.submit_edit(tab, {"op": "undo"})
        assert _stored(eng, tab) == []
        eng.submit_edit(tab, {"op": "redo"})
        assert len(_stored(eng, tab)) == 1
    finally:
        ref.close()


def test_replace_relation_matches_by_id_and_undo_reverses_it(scene):
    eng, tab, (m1, m2, _) = scene
    eng.submit_edit(tab, {"op": "add_relation", "relation": _rel("R1", m1, m2)})
    before = _stored(eng, tab)
    eng.submit_edit(tab, {"op": "replace_relation", "relation": _rel("R1", m1, m2, ratio=3.0)})
    [r] = _stored(eng, tab)
    assert r["id"] == "R1" and r["ratio"] == 3.0
    eng.submit_edit(tab, {"op": "undo"})
    assert _stored(eng, tab) == before


def test_set_relation_suppressed_and_undo(scene):
    eng, tab, (m1, m2, _) = scene
    eng.submit_edit(tab, {"op": "add_relation", "relation": _rel("R1", m1, m2)})
    eng.submit_edit(tab, {"op": "set_relation_suppressed", "relation": "R1", "value": True})
    assert _out(eng, tab).relations[0].suppressed is True
    eng.submit_edit(tab, {"op": "set_relation_suppressed", "relation": "R1", "value": False})
    assert _out(eng, tab).relations[0].suppressed is False
    eng.submit_edit(tab, {"op": "undo"})
    assert _out(eng, tab).relations[0].suppressed is True
    eng.submit_edit(tab, {"op": "undo"})
    assert _out(eng, tab).relations[0].suppressed is False


def test_delete_relation_and_undo(scene):
    eng, tab, (m1, m2, _) = scene
    eng.submit_edit(tab, {"op": "add_relation", "relation": _rel("R1", m1, m2)})
    eng.submit_edit(tab, {"op": "delete_relation", "relation": "R1"})
    assert _stored(eng, tab) == []
    eng.submit_edit(tab, {"op": "undo"})
    assert [r["id"] for r in _stored(eng, tab)] == ["R1"]


def test_a_relation_between_freedoms_of_the_wrong_kind_is_refused_and_nothing_changes(scene):
    eng, tab, (m1, m2, slider) = scene
    eng.submit_edit(tab, {"op": "add_relation", "relation": _rel("R1", m1, m2)})
    before, rev = _stored(eng, tab), eng.outputs(tab).revision
    bad = [
        {"op": "add_relation", "relation": _rel("R2", m1, slider, rtype="gear", dof2="tz")},     # rotation to translation
        {"op": "add_relation", "relation": _rel("R2", m1, m2, rtype="linear")},                  # rotations for a linear
        {"op": "add_relation", "relation": _rel("R2", m1, m2, dof2="tz")},                        # m2 has no tz
        {"op": "add_relation", "relation": _rel("R2", m1, m1)},                                   # one freedom twice
        {"op": "add_relation", "relation": _rel("R2", m1, "nope")},
        {"op": "add_relation", "relation": _rel("R2", m1, m2, ratio=0.0)},
        {"op": "add_relation", "relation": _rel("R1", m1, m2)},                                   # id in use
        {"op": "replace_relation", "relation": _rel("R1", m1, slider, dof2="tz")},
        {"op": "replace_relation", "relation": _rel("R9", m1, m2)},                               # no such relation
        {"op": "set_relation_suppressed", "relation": "R9", "value": True},
        {"op": "delete_relation", "relation": "R9"},
    ]
    for edit in bad:
        with pytest.raises(EngineError):
            eng.submit_edit(tab, edit)
        assert _stored(eng, tab) == before, edit
    eng.submit_edit(tab, {"op": "undo"})                 # the only undo step left is the one successful add
    assert _stored(eng, tab) == []
    assert rev <= eng.outputs(tab).revision


def test_outputs_list_the_relation_and_an_older_payload_gives_an_empty_list(scene):
    eng, tab, (m1, m2, _) = scene
    assert _out(eng, tab).relations == []
    eng.submit_edit(tab, {"op": "add_relation", "relation": _rel("R1", m1, m2, ratio=-2.5, reverse=True)})
    [r] = _out(eng, tab).relations
    assert isinstance(r, RelationOut)
    assert (r.id, r.type, r.a, r.b, r.ratio, r.reverse, r.suppressed, r.error) == (
        "R1", "gear", {"mate": m1, "dof": "rz"}, {"mate": m2, "dof": "rz"}, -2.5, True, False, None)
    assert wire.from_wire(_without(wire.to_wire(eng.outputs(tab)), "relations")).relations == []


def _without(payload, field):
    """`payload` as a client from before `field` existed would have been sent it (the root dataclass lacks it)."""
    h = int.from_bytes(payload[4:8], "little")
    head = json.loads(payload[8:8 + h])
    del head["root"]["f"][field]
    raw = json.dumps(head).encode()
    raw += b" " * (-len(raw) % 8)
    start = 8 + h
    start += -start % 8
    return payload[:4] + len(raw).to_bytes(4, "little") + raw + payload[start:]
