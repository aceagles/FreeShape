"""FS-78: a typed value of a Drag handle goes to the server as the amount it is (move_begin / move_to with `turn`
{axis, origin, angle} or `slide` {axis, distance}), because a matrix cannot say which way round or how many turns.
The server takes a turn in steps the way the sign says: Mate values count it (ADR 0005), Relations follow, and a mate
limit stops it. Also: no turn goal, however far, leaves a Mate value past its limit."""
import copy
import os
from types import SimpleNamespace

import numpy as np
import pytest

from conftest import EXAMPLES_DIR
from freeshape.engine import EngineError, InProcessEngine
from freeshape.engine import executor as EX
from test_golden_mates import _residual
from test_mate_limits import _measured, _slider_at
from test_relation_errors import _gear, _gears

PIN = [15.0, 20.0, 10.0]


def _hinge():
    eng = InProcessEngine()
    tab = eng.open_tab(os.path.join(EXAMPLES_DIR, "hinge.fasm"))
    doc = eng._get(tab).doc
    return eng, tab, doc, doc.mate("M5")


def _about_pin(deg):
    a = np.radians(deg)
    M = np.eye(4)
    M[:2, :2] = [[np.cos(a), -np.sin(a)], [np.sin(a), np.cos(a)]]
    o = np.array(PIN)
    M[:3, 3] = o - M[:3, :3] @ o
    return M


def _typed(eng, tab, angle, axis=(0.0, 0.0, 1.0)):
    """One typed turn of the arm about the pin: move_begin carrying the amount, then move_end; the amount done."""
    eng.submit_edit(tab, {"op": "move_begin", "instance": "I2", "turn": {"axis": list(axis), "origin": PIN, "angle": angle}})
    travel = eng.outputs(tab).travel
    eng.submit_edit(tab, {"op": "move_end"})
    assert eng.outputs(tab).travel is None            # only the outputs straight after the move say it
    return travel


def _way(eng, tab, doc):
    """+1 or -1: the sign of the Mate value's change for a positive turn about +Z."""
    v0 = doc.mate("M5")["values"]["rz"]
    assert _typed(eng, tab, 10.0) == pytest.approx(10.0)
    way = np.sign(doc.mate("M5")["values"]["rz"] - v0)
    eng.submit_edit(tab, {"op": "undo"})              # (an undo puts new mate dicts in the doc: ask it again)
    assert doc.mate("M5")["values"]["rz"] == pytest.approx(v0, abs=1e-9) and abs(way) == 1
    return way


@pytest.mark.parametrize("angle", [270.0, 181.0, 180.0, 540.0, 360.0, -270.0, -725.0, 30.0])
def test_a_typed_turn_is_counted_the_way_it_was_typed(angle):
    eng, tab, doc, _ = _hinge()
    T0 = copy.deepcopy(doc.instance("I2")["T"])
    way = _way(eng, tab, doc)
    m = doc.mate("M5")
    v0 = m["values"]["rz"]
    assert _typed(eng, tab, angle) == angle
    m = doc.mate("M5")
    # the Mate value went by the whole amount, turns counted; the pose is that of the amount
    assert m["values"]["rz"] - v0 == pytest.approx(way * angle, abs=1e-4)
    assert np.allclose(doc.instance("I2")["T"], _about_pin(angle) @ np.array(T0), atol=1e-5)
    assert _residual(doc, m) < 1e-6 and not doc.errors
    eng.submit_edit(tab, {"op": "undo"})              # one undo step, the whole turn
    assert np.allclose(doc.instance("I2")["T"], T0, atol=1e-9)


@pytest.mark.parametrize("typed, lands", [(190.0, 190.0), (250.0, 200.0), (700.0, 200.0), (-170.0, 0.0), (-10.0, 0.0)])
def test_a_typed_turn_into_a_mate_limit_stops_at_the_limit_and_says_how_far_it_went(typed, lands):
    eng, tab, doc, _ = _hinge()
    way = _way(eng, tab, doc)
    v0 = doc.mate("M5")["values"]["rz"]
    doc.set_limits("M5", "rz", *sorted((v0, v0 + way * 200.0)))
    travel = _typed(eng, tab, typed)
    m = doc.mate("M5")
    assert travel == pytest.approx(lands, abs=1e-3)
    assert m["values"]["rz"] - v0 == pytest.approx(way * lands, abs=1e-3)
    assert _measured(doc, m)["rz"] == pytest.approx(((m["values"]["rz"] + 180.0) % 360.0) - 180.0, abs=1e-3)
    assert _residual(doc, m) < 1e-6 and not doc.errors and not doc._conflicts


@pytest.mark.parametrize("goal", [170.0, 100.0, 179.0, 181.0])
@pytest.mark.parametrize("served", [True, False])
def test_no_turn_goal_however_far_leaves_a_mate_value_past_its_limit(goal, served):
    """A drag's turn goal (a matrix: it goes the short way round) aimed far past a limit. The desktop's triad and the
    served move_to share AssemblyDoc.follow_motion; both are run."""
    for blocked in (True, False):
        eng, tab, doc, _ = _hinge()
        way = _way(eng, tab, doc)
        v0 = doc.mate("M5")["values"]["rz"]
        doc.set_limits("M5", "rz", *sorted((v0, v0 + way * 200.0)))
        T0s = {i["id"]: np.array(i["T"], float) for i in doc.instances}
        M = _about_pin(goal * (-1 if blocked else 1))     # (a positive turn is `way` in Mate value)
        if served:
            eng.submit_edit(tab, {"op": "move_begin", "instance": "I2", "T": M.tolist(), "goal": "turn"})
            eng.submit_edit(tab, {"op": "move_end"})
        else:
            pts = [np.array([25.0, 66.0, 3.0]), np.array([75.0, 66.0, 3.0]), np.array([25.0, 116.0, 3.0])]
            doc.follow_motion("I2", M, T0s, pts, exact=True, turn=True)
        m = doc.mate("M5")
        went = way * (m["values"]["rz"] - v0)
        assert -1e-6 <= went <= 200.0 + 1e-6, (blocked, went)
        # (a matrix goes the short way: 181 the blocked way is 179 the open way, and the other way about)
        if blocked == (goal < 180.0):
            assert went == pytest.approx(0.0, abs=1e-4)
        else:
            assert went == pytest.approx(min(goal, 360.0 - goal), abs=1e-3)
        assert _residual(doc, m) < 1e-6 and not doc.errors


def test_one_drag_step_that_lands_past_a_limit_it_cannot_be_brought_back_to_is_not_taken():
    """The mechanism behind the test above: a step that put the part half a turn past its limit could not be pulled
    back by the limit round (no small turn from there brings the limit nearer), and the round, failing, left the
    pose it was given."""
    _eng, _tab, doc, m = _hinge()
    v0 = m["values"]["rz"]
    T0 = np.array(doc.instance("I2")["T"], float)
    for way in (1.0, -1.0):
        doc.set_limits("M5", "rz", *sorted((v0, v0 + way * 200.0)))
        for deg in (-170.0, 170.0):
            R = (_about_pin(deg) @ T0)[:3, :3]
            arms = [np.array([50.0, 0.0, 0.0]), np.array([0.0, 50.0, 0.0])]
            doc.solve(drag={"inst": "I2", "dirs": [(v, R @ v) for v in arms]}, iters=40)
            m = doc.mate("M5")
            assert -1e-6 <= way * (m["values"]["rz"] - v0) <= 200.0 + 1e-6, (way, deg, m["values"]["rz"] - v0)
            doc.instance("I2")["T"] = T0.tolist()
            doc.solve()
            doc.mate("M5")["values"]["rz"] = v0


def test_a_typed_turn_takes_a_geared_partner_the_whole_way():
    a, (m1, m2) = _gears(2)
    _gear(a, m1, m2, ratio=0.5)
    assert a.solve() and not a.errors
    iid = m1["b"]["inst"]
    f = a.world_frame(m1["a"])
    v1, v2 = m1["values"]["rz"], m2["values"]["rz"]
    tab = SimpleNamespace(doc=a, _drag={"inst": iid, "undo_len": 0, "T": {i["id"]: copy.deepcopy(i["T"]) for i in a.instances}})
    EX.AssemblyTab._move_to(tab, {"op": "move_to", "turn": {"axis": list(f["z"]), "origin": list(f["o"]), "angle": 270.0}})
    assert tab._travel == 270.0
    d1, d2 = m1["values"]["rz"] - v1, m2["values"]["rz"] - v2
    assert abs(d1) == pytest.approx(270.0, abs=1e-3)
    # the partner went by the gear's share of 270, not of the -90 the same pose is the short way round
    assert abs(d2) == pytest.approx(135.0, abs=1e-3)
    assert not a.errors and _residual(a, m1) < 1e-6 and _residual(a, m2) < 1e-6


@pytest.mark.parametrize("typed, lands", [(37.5, 47.5), (120.0, 50.0), (-30.0, 0.0)])
def test_a_typed_slide_goes_the_distance_typed_or_to_the_limit(typed, lands):
    a, m, ip, ipin = _slider_at(10.0)
    a.set_fixed(ip, True)
    a.set_limits(m["id"], "tz", 0.0, 50.0)
    z = np.asarray(a.world_frame(m["a"])["z"], float)
    tab = SimpleNamespace(doc=a, _drag={"inst": ipin, "undo_len": 0, "T": {i["id"]: copy.deepcopy(i["T"]) for i in a.instances}})
    EX.AssemblyTab._move_to(tab, {"op": "move_to", "slide": {"axis": z.tolist(), "distance": typed}})
    assert m["values"]["tz"] == pytest.approx(lands, abs=1e-4)
    assert tab._travel == pytest.approx(lands - 10.0, abs=1e-4)
    assert _residual(a, m) < 1e-6 and not a.errors


def test_an_unmated_instance_goes_the_whole_amount():
    eng, tab, doc, _ = _hinge()
    eng.submit_edit(tab, {"op": "delete_mates", "ids": ["M5"]})
    T0 = np.array(doc.instance("I2")["T"], float)
    assert _typed(eng, tab, 400.0) == 400.0
    assert np.allclose(doc.instance("I2")["T"], _about_pin(40.0) @ T0, atol=1e-9)


def test_the_most_a_typed_turn_may_be_is_ten_turns_and_that_much_is_still_counted_exactly(counted_solves):
    eng, tab, doc, _ = _hinge()
    way = _way(eng, tab, doc)
    v0 = doc.mate("M5")["values"]["rz"]
    T0 = np.array(doc.instance("I2")["T"], float)
    # a slip on the number pad: refused before anything is solved, and no drag is opened for it
    counted_solves.clear()
    for angle in (EX.MAX_TYPED_TURN + 0.5, -1e9, 1e300):
        with pytest.raises(EngineError, match="at most 3600 degrees"):
            eng.submit_edit(tab, {"op": "move_begin", "instance": "I2", "turn": {"axis": [0, 0, 1], "origin": PIN, "angle": angle}})
    assert counted_solves == [] and doc.mate("M5")["values"]["rz"] == v0
    with pytest.raises(EngineError, match="without move_begin"):
        eng.submit_edit(tab, {"op": "move_to", "T": np.eye(4).tolist()})
    # ten turns: 80 steps of 45 degrees, counted to the degree, back at the pose it started from
    assert _typed(eng, tab, -EX.MAX_TYPED_TURN) == -EX.MAX_TYPED_TURN
    assert len(counted_solves) == 80
    assert doc.mate("M5")["values"]["rz"] - v0 == pytest.approx(-way * 3600.0, abs=1e-4)
    assert np.allclose(doc.instance("I2")["T"], T0, atol=1e-5) and not doc.errors


@pytest.fixture
def counted_solves(monkeypatch):
    """One entry per drag solve (the work a typed turn costs)."""
    from freeshape import assembly as A
    seen = []
    real = A.AssemblyDoc.solve
    monkeypatch.setattr(A.AssemblyDoc, "solve", lambda self, *a, **k: (seen.append(1) if k.get("drag") is not None else None, real(self, *a, **k))[1])
    return seen


@pytest.mark.parametrize("bad", [{"turn": {"axis": [0, 0, 0], "origin": PIN, "angle": 10}}, {"turn": {"axis": [0, 0, 1], "angle": 10}},
                                 {"turn": {"axis": [0, 0, 1], "origin": PIN, "angle": float("nan")}}, {"turn": 90},
                                 {"slide": {"axis": [1, 0], "distance": 4}}, {"slide": {"axis": [1, 0, 0]}}])
def test_an_amount_that_cannot_be_used_is_refused_and_opens_no_drag(bad):
    eng, tab, doc, _ = _hinge()
    undo = len(doc._undo)
    with pytest.raises(EngineError):
        eng.submit_edit(tab, {"op": "move_begin", "instance": "I2", **bad})
    assert len(doc._undo) == undo
