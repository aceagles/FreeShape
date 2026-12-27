"""FS-78: what a move of a drag costs the solver. A drag solves over the dragged part's own linkage only, an out-of-reach
goal ends when no step along the mates promises anything, and a move_begin that cannot be used opens no drag. Work is
counted in residual evaluations, which is what the time goes on, so the tests do not depend on the machine: the tests
run with no time budget (conftest), and the budget itself is tested against a clock the test supplies."""
import copy
import os
from types import SimpleNamespace

import numpy as np
import pytest

from conftest import EXAMPLES_DIR
from freeshape import assembly as A
from freeshape.engine import EngineError, InProcessEngine
from freeshape.engine import executor as EX
from test_golden_mates import _asm, _residual, _src
from test_mate_limits import _measured, _slider_at
from test_relation_errors import _gear

Z = [0.0, 0.0, 1.0]
NEAR, FAR = [2.0, 5.0, 0.0], [18.0, 5.0, 8.0]


def _joint(a, ia, pa, ib, pb):
    m = a.make_mate("revolute")
    m.update(a={"inst": ia, "frame": {"o": list(pa), "z": Z, "x": [1.0, 0.0, 0.0]}},
             b={"inst": ib, "frame": {"o": list(pb), "z": Z, "x": [1.0, 0.0, 0.0]}})
    a.add_mate(m)
    return m


def _chains(n):
    """A fixed plate with n chains of three blocks on revolutes; ([[block ids]], [[mates]]) by chain."""
    a = _asm()
    ip = a.insert(_src("plate"))
    a.set_fixed(ip, True)
    blocks, mates = [], []
    for c in range(n):
        prev, at = ip, [4.0 + 5.0 * c, 6.0 + 3.0 * (c % 5), 10.0]
        blocks.append([])
        mates.append([])
        for k in range(3):
            ib = a.insert(_src("block"))
            mates[-1].append(_joint(a, prev, at, ib, NEAR))
            assert a.drive_mate(mates[-1][-1]["id"], "rz", 25.0 + 15.0 * k)[1]
            blocks[-1].append(ib)
            prev, at = ib, FAR
    assert not a.errors
    return a, blocks, mates


@pytest.fixture
def counted(monkeypatch):
    """Residual evaluations, and the mates each solve step was given."""
    seen = SimpleNamespace(residuals=0, solved=[])
    real_r, real_s = A.AssemblyDoc._residuals, A.AssemblyDoc._solve_core

    def residuals(self, mates, *a, **k):
        seen.residuals += 1
        return real_r(self, mates, *a, **k)

    def solve_core(self, mates, drag, *a, **k):
        if drag is not None:
            seen.solved.append(sorted(m["id"] for m in mates))
        return real_s(self, mates, drag, *a, **k)
    monkeypatch.setattr(A.AssemblyDoc, "_residuals", residuals)
    monkeypatch.setattr(A.AssemblyDoc, "_solve_core", solve_core)
    return seen


def _tick(a, drag, M):
    """One move_to as the engine applies it (AssemblyTab._move_to), without a server."""
    EX.AssemblyTab._move_to(SimpleNamespace(doc=a, _drag=drag), {"op": "move_to", "T": np.asarray(M).tolist()})


def _begin(a, iid):
    return {"inst": iid, "undo_len": 0, "T": {i["id"]: copy.deepcopy(i["T"]) for i in a.instances}}


def _slide(x):
    M = np.eye(4)
    M[0, 3] = x
    return M


def test_a_drag_solves_the_dragged_parts_own_linkage_not_the_whole_assembly(counted):
    a, blocks, mates = _chains(3)
    others = {i["id"]: copy.deepcopy(i["T"]) for i in a.instances if i["id"] not in blocks[0]}
    _tick(a, _begin(a, blocks[0][2]), _slide(6.0))
    # the three mates of its chain: the plate is fixed, so nothing reaches the other chains through it
    assert counted.solved and all(ids == sorted(m["id"] for m in mates[0]) for ids in counted.solved)
    assert all(a.instance(k)["T"] == T for k, T in others.items())
    assert not a.errors and all(_residual(a, m) < 1e-5 for chain in mates for m in chain)


def test_a_relation_brings_the_linkage_it_ties_into_the_drag(counted):
    a, blocks, mates = _chains(3)
    _gear(a, mates[0][0], mates[1][0], ratio=1.0)
    assert a.solve() and not a.errors
    before = np.array(a.instance(blocks[1][0])["T"], float)
    drag = _begin(a, blocks[0][0])
    for x in (3.0, 6.0):
        _tick(a, drag, _slide(x))
    want = sorted(m["id"] for m in mates[0] + mates[1])
    assert all(ids == want for ids in counted.solved)
    # the geared chain turned with it
    assert np.abs(np.array(a.instance(blocks[1][0])["T"], float) - before).max() > 1e-3
    assert not a.errors


def test_a_pull_out_of_reach_ends_when_nothing_more_is_to_be_had(counted):
    a, blocks, mates = _chains(3)
    drag = _begin(a, blocks[0][2])
    spent = []
    for x in (170.0, 340.0, 500.0):                   # half a metre off: the chain reaches about 50 mm
        n = counted.residuals
        _tick(a, drag, _slide(x))
        spent.append(counted.residuals - n)
    # stretched out towards the pull, on its mates
    T = np.array(a.instance(blocks[0][2])["T"], float)
    assert T[0, 3] - np.array(drag["T"][blocks[0][2]], float)[0, 3] > 3.0
    assert not a.errors and all(_residual(a, m) < 1e-5 for m in mates[0])
    # the first move does the travelling; the moves after it find nothing to gain and say so at once
    assert max(spent) < WORK_FIRST and max(spent[1:]) < WORK_REST, spent


# residual evaluations: measured 578 for the first move and 253 for each after (2051 and 527 before the drag was
# scoped to its linkage and told when to stop)
WORK_FIRST, WORK_REST = 1000, 400


def test_a_drag_past_a_mate_limit_stops_at_the_limit_and_stays_cheap(counted):
    a, m, _ip, ipin = _slider_at(10.0)
    a.set_fixed(_ip, True)
    a.set_limits(m["id"], "tz", 0.0, 50.0)
    z = np.asarray(a.world_frame(m["a"])["z"], float)
    drag = _begin(a, ipin)
    spent = []
    for dist in (30.0, 70.0, 120.0, 120.0):
        M = np.eye(4)
        M[:3, 3] = z * dist
        n = counted.residuals
        _tick(a, drag, M)
        spent.append(counted.residuals - n)
    assert m["values"]["tz"] == pytest.approx(50.0, abs=1e-4)
    assert _measured(a, m)["tz"] == pytest.approx(50.0, abs=1e-4)
    assert _residual(a, m) < 1e-5 and not a.errors and not a._conflicts
    assert max(spent) < WORK_LIMIT, spent


WORK_LIMIT = 200         # measured 115 at most


@pytest.mark.parametrize("bad", [{"point": None, "T": None}, {"T": [[float("nan")] * 4] * 4}, {"T": [[1, 0], [0, 1]]},
                                 {"point": {"local": [0, 0, 0]}}, {"T": np.eye(4).tolist(), "goal": "spin"}])
def test_a_move_begin_whose_first_position_is_refused_opens_no_drag(bad):
    eng = InProcessEngine()
    tab = eng.open_tab(os.path.join(EXAMPLES_DIR, "hinge.fasm"))
    doc = eng._get(tab).doc
    undo = len(doc._undo)
    with pytest.raises(EngineError):
        eng.submit_edit(tab, {"op": "move_begin", "instance": "I2", **bad})
    # no undo step was pushed and no drag is open
    assert len(doc._undo) == undo
    with pytest.raises(EngineError, match="without move_begin"):
        eng.submit_edit(tab, {"op": "move_to", "T": np.eye(4).tolist()})


def _hinge_engine():
    eng = InProcessEngine()
    tab = eng.open_tab(os.path.join(EXAMPLES_DIR, "hinge.fasm"))
    return eng, tab, eng._get(tab).doc


def _about_pin(deg):
    a = np.radians(deg)
    M = np.eye(4)
    M[:2, :2] = [[np.cos(a), -np.sin(a)], [np.sin(a), np.cos(a)]]
    o = np.array([15.0, 20.0, 10.0])
    M[:3, 3] = o - M[:3, :3] @ o
    return M


def _angle(T0, T1):
    R = np.array(T1, float)[:3, :3] @ np.array(T0, float)[:3, :3].T
    return float(np.degrees(np.arctan2(R[1, 0], R[0, 0])))


def test_where_a_drag_ends_does_not_depend_on_the_time_a_move_was_given(monkeypatch):
    eng, tab, doc = _hinge_engine()
    T0 = copy.deepcopy(doc.instance("I2")["T"])
    # a budget that is spent after the first step of every move, as on a machine too slow for more
    monkeypatch.setattr(EX, "DRAG_BUDGET_S", 1e-12)
    eng.submit_edit(tab, {"op": "move_begin", "instance": "I2"})
    eng.submit_edit(tab, {"op": "move_to", "T": _about_pin(30.0).tolist(), "goal": "turn"})
    short = _angle(T0, doc.instance("I2")["T"])
    assert 1.0 < short < 30.0 - 1e-3                  # the move got part of the way in its one step
    eng.submit_edit(tab, {"op": "move_end"})
    assert _angle(T0, doc.instance("I2")["T"]) == pytest.approx(30.0, abs=1e-4)
    # and a typed value takes no notice of the budget at all
    eng.submit_edit(tab, {"op": "undo"})
    eng.submit_edit(tab, {"op": "move_begin", "instance": "I2", "T": _about_pin(75.0).tolist(), "goal": "turn",
                          "exact": True})
    assert _angle(T0, doc.instance("I2")["T"]) == pytest.approx(75.0, abs=1e-6)
    eng.submit_edit(tab, {"op": "move_end"})


def test_an_undo_that_arrives_before_the_end_of_the_drag_is_not_moved_back(monkeypatch):
    eng, tab, doc = _hinge_engine()
    T0 = copy.deepcopy(doc.instance("I2")["T"])
    monkeypatch.setattr(EX, "DRAG_BUDGET_S", 1e-12)   # the move stops short, so its end would have something to finish
    eng.submit_edit(tab, {"op": "move_begin", "instance": "I2"})
    eng.submit_edit(tab, {"op": "move_to", "T": _about_pin(30.0).tolist(), "goal": "turn"})
    eng.submit_edit(tab, {"op": "undo"})
    eng.submit_edit(tab, {"op": "move_end"})
    assert np.allclose(doc.instance("I2")["T"], T0, atol=1e-12)


def test_the_end_of_a_drag_whose_last_move_had_its_steps_solves_nothing_and_moves_nothing(counted):
    eng, tab, doc = _hinge_engine()
    for goal in ({"T": _about_pin(30.0).tolist(), "goal": "turn"},
                 {"point": {"local": [25.0, 120.0, 3.0], "target": [400.0, 300.0, 0.0], "plane": [[1, 0, 0], [0, 1, 0]]}}):
        eng.submit_edit(tab, {"op": "move_begin", "instance": "I2", **goal})
        seen = copy.deepcopy([i["T"] for i in doc.instances])
        solves, work = len(counted.solved), counted.residuals
        eng.submit_edit(tab, {"op": "move_end"})
        # reached, or out of reach and as near as a move gets: what was seen at the last move stands
        assert [i["T"] for i in doc.instances] == seen and len(counted.solved) == solves
        assert counted.residuals - work < 40          # (the status of the mates, once)
        eng.submit_edit(tab, {"op": "undo"})


def test_an_edit_between_the_last_move_and_the_end_stops_the_end_from_following_the_goal(monkeypatch):
    eng, tab, doc = _hinge_engine()
    monkeypatch.setattr(EX, "DRAG_BUDGET_S", 1e-12)   # cut short: the end would go on with the move
    eng.submit_edit(tab, {"op": "move_begin", "instance": "I2"})
    eng.submit_edit(tab, {"op": "move_to", "T": _about_pin(30.0).tolist(), "goal": "turn"})
    short = copy.deepcopy(doc.instance("I2")["T"])
    # an edit that moves nothing (so the placements are the same) but changes what the user is looking at
    eng.submit_edit(tab, {"op": "set_hidden", "instance": "I1", "value": True})
    eng.submit_edit(tab, {"op": "move_end"})
    assert doc.instance("I2")["T"] == short


def test_the_status_of_every_mate_waits_for_the_end_of_the_drag(monkeypatch):
    eng, tab, doc = _hinge_engine()
    calls = []
    real = A.AssemblyDoc._update_status
    monkeypatch.setattr(A.AssemblyDoc, "_update_status", lambda self, *a, **k: (calls.append(1), real(self, *a, **k))[1])
    dof = doc.dof
    eng.submit_edit(tab, {"op": "move_begin", "instance": "I2"})
    for deg in (10.0, 20.0, 30.0):
        eng.submit_edit(tab, {"op": "move_to", "T": _about_pin(deg).tolist(), "goal": "turn"})
    assert calls == []                                # a pass over every mate, left out of each move
    eng.submit_edit(tab, {"op": "move_end"})
    assert calls == [1] and doc.dof == dof and not doc.errors and not doc._defer_status
    # a drag that is never ended does not hold the status back from the edits after it
    eng.submit_edit(tab, {"op": "move_begin", "instance": "I2", "T": _about_pin(5.0).tolist(), "goal": "turn"})
    eng.submit_edit(tab, {"op": "move_begin", "instance": "I2"})
    eng.submit_edit(tab, {"op": "move_end"})
    assert len(calls) == 3


def test_moves_cut_by_the_real_budget_stay_on_the_mates_and_the_drag_ends_on_its_goal(monkeypatch):
    """The served path under the 0.5 s budget it ships with, against a clock that gives every step 0.2 s: each move is
    cut after its third step whatever the machine."""
    from test_golden_mates import _residual
    eng, tab, doc = _hinge_engine()
    T0 = copy.deepcopy(doc.instance("I2")["T"])
    monkeypatch.setattr(EX, "DRAG_BUDGET_S", 0.5)
    t = [0.0]

    def clock():
        t[0] += 0.2
        return t[0]
    monkeypatch.setattr(A, "_clock", clock)
    eng.submit_edit(tab, {"op": "move_begin", "instance": "I2"})
    cut = 0
    for goal in ({"T": _about_pin(40.0).tolist(), "goal": "turn"}, {"T": _about_pin(178.0).tolist(), "goal": "turn"},
                 {"point": {"local": [25.0, 120.0, 3.0], "target": [400.0, 300.0, 0.0], "plane": [[1, 0, 0], [0, 1, 0]]}},
                 {"T": _about_pin(95.0).tolist(), "goal": "turn"}):
        eng.submit_edit(tab, {"op": "move_to", **goal})
        cut += bool(eng._get(tab)._drag["cut"])
        assert _residual(doc, doc.mate("M5")) < 1e-6 and not doc.errors
    assert cut >= 2                                   # the budget did cut moves short
    eng.submit_edit(tab, {"op": "move_end"})
    assert _residual(doc, doc.mate("M5")) < 1e-6 and not doc.errors
    assert _angle(T0, doc.instance("I2")["T"]) == pytest.approx(95.0, abs=1e-3)
def test_a_drag_that_is_given_up_puts_everything_back_and_keeps_no_undo_step():
    eng, tab, doc = _hinge_engine()
    T0, undo = copy.deepcopy([i["T"] for i in doc.instances]), len(doc._undo)
    eng.submit_edit(tab, {"op": "move_begin", "instance": "I2"})
    eng.submit_edit(tab, {"op": "move_to", "T": _about_pin(30.0).tolist(), "goal": "turn"})
    assert _angle(T0[1], doc.instance("I2")["T"]) == pytest.approx(30.0, abs=1e-3)
    with pytest.raises(EngineError):
        eng.submit_edit(tab, {"op": "move_end", "cancel": "yes"})
    eng.submit_edit(tab, {"op": "move_end", "cancel": True})
    assert [i["T"] for i in doc.instances] == T0 and len(doc._undo) == undo and not doc._redo and not doc.errors
    with pytest.raises(EngineError, match="without move_begin"):
        eng.submit_edit(tab, {"op": "move_to", "T": np.eye(4).tolist()})
    # an undo that got in first has already put it back: giving up then takes nothing more off the undo stack
    eng.submit_edit(tab, {"op": "set_hidden", "instance": "I2", "value": True})
    undo = len(doc._undo)
    eng.submit_edit(tab, {"op": "move_begin", "instance": "I2", "T": _about_pin(30.0).tolist(), "goal": "turn"})
    eng.submit_edit(tab, {"op": "undo"})
    eng.submit_edit(tab, {"op": "move_end", "cancel": True})
    assert len(doc._undo) == undo and [i["T"] for i in doc.instances] == T0
    # with no drag open it is nothing
    eng.submit_edit(tab, {"op": "move_end", "cancel": True})
    assert len(doc._undo) == undo


@pytest.mark.parametrize("undos", [0, 1, 2])
def test_a_drag_that_is_given_up_leaves_what_could_be_redone_as_it_was(undos):
    """Undo an edit, press a part, give the drag up: Redo is still offered, and it redoes that edit, not the drag.
    Also when undos arrived while the drag was open (the first of them undoes the drag itself)."""
    eng, tab, doc = _hinge_engine()
    for iid in ("I1", "I3", "I2"):                    # three steps to undo
        eng.submit_edit(tab, {"op": "set_fixed", "instance": iid, "value": not doc.instance(iid).get("fixed")})
    eng.submit_edit(tab, {"op": "undo"})              # I2 is free again, and fixing it can be redone
    eng.submit_edit(tab, {"op": "set_fixed", "instance": "I1", "value": False})    # (the base free: the arm can swing)
    eng.submit_edit(tab, {"op": "undo"})
    assert len(doc._redo) >= 1
    redo, undo = list(doc._redo), list(doc._undo)
    T0 = copy.deepcopy([i["T"] for i in doc.instances])
    eng.submit_edit(tab, {"op": "move_begin", "instance": "I2", "T": _about_pin(30.0).tolist(), "goal": "turn"})
    assert [i["T"] for i in doc.instances] != T0 and not doc._redo
    for _ in range(undos):
        eng.submit_edit(tab, {"op": "undo"})
    eng.submit_edit(tab, {"op": "move_end", "cancel": True})
    if undos == 0:
        assert doc._undo == undo and doc._redo == redo and [i["T"] for i in doc.instances] == T0
    else:
        # the first undo undid the drag; each one after it undid an edit before the press, and can be redone, on top
        # of what could be redone before. Nowhere on either stack is there a state with the dragged pose
        assert doc._undo == undo[:len(undo) - (undos - 1)] and doc._redo[:len(redo)] == redo
        assert len(doc._redo) == len(redo) + undos - 1
    import json
    for snap in doc._undo + doc._redo:
        arm = next(i for i in json.loads(snap)["instances"] if i["id"] == "I2")
        assert np.allclose(arm["T"], T0[[i["id"] for i in doc.instances].index("I2")], atol=1e-9)


def test_a_moves_time_budget_is_read_from_a_clock_a_test_can_supply(monkeypatch, counted):
    def turn(clock):
        _eng, _tab, doc = _hinge_engine()
        T0 = copy.deepcopy(doc.instance("I2")["T"])
        monkeypatch.setattr(A, "_clock", clock)
        doc.follow_motion("I2", _about_pin(30.0), {i["id"]: np.array(i["T"], float) for i in doc.instances},
                          [np.array([25.0, 66.0, 3.0]), np.array([75.0, 66.0, 3.0]), np.array([25.0, 116.0, 3.0])],
                          turn=True, iters=10, budget=0.5)
        return _angle(T0, doc.instance("I2")["T"])
    ticks = iter(range(10 ** 6))
    slow = turn(lambda: float(next(ticks)))           # a second between any two readings: one step, then out of time
    still = turn(lambda: 0.0)                         # no time passes: every step it wants
    assert 1.0 < slow < 30.0 - 1e-3 and still == pytest.approx(30.0, abs=1e-6)


def test_the_drag_budget_setting(monkeypatch):
    for raw, want in (("0", None), ("none", None), ("", None), ("0.25", 0.25), ("nonsense", 0.5)):
        monkeypatch.setenv("FREESHAPE_DRAG_BUDGET_S", raw)
        assert EX._drag_budget() == want
    monkeypatch.delenv("FREESHAPE_DRAG_BUDGET_S")
    assert EX._drag_budget() == 0.5
    assert EX.DRAG_BUDGET_S is None                   # the tests run without one (conftest)


def test_a_typed_slide_lands_on_the_distance_typed():
    a, m, ip, ipin = _slider_at(10.0)
    a.set_fixed(ip, True)
    z = np.asarray(a.world_frame(m["a"])["z"], float)
    M = np.eye(4)
    M[:3, 3] = z * 37.5
    EX.AssemblyTab._move_to(SimpleNamespace(doc=a, _drag=_begin(a, ipin)),
                            {"op": "move_to", "T": M.tolist(), "exact": True})
    assert _measured(a, m)["tz"] == pytest.approx(47.5, abs=1e-7)
    assert _residual(a, m) < 1e-7 and not a.errors


def test_a_far_turn_is_aimed_at_through_the_orientations_on_the_way():
    R0 = A.rodrigues(np.array([0.3, -0.2, 0.5]))
    for axis in ([0.0, 0.0, 1.0], [1.0, 0.0, 0.0], [0.6, 0.0, 0.8], [0.0, -1.0, 0.0]):
        for deg in (30.0, 99.0, 101.0, 179.0, 180.0):
            R1 = A.rodrigues(np.radians(deg) * np.array(axis)) @ R0
            steps = A.turn_steps(R0, R1)
            assert np.allclose(steps[-1], R1) and len(steps) == (1 if deg <= 100.0 else int(np.ceil(deg / 60.0)))
            prev = R0
            for R in steps:                           # each a proper rotation, no more than 60 degrees on
                assert np.allclose(R @ R.T, np.eye(3), atol=1e-9)
                gap = np.degrees(np.arccos(np.clip((np.trace(R @ prev.T) - 1) / 2, -1, 1)))
                assert gap <= (100.0 if len(steps) == 1 else 60.0) + 1e-6
                prev = R
