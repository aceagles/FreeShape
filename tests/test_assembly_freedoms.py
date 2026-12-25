"""FS-78: where AssemblyDoc.instance_freedoms puts a part's turns, for the cases the hinge does not show: links of a
chain turn about their own joints, a ball's turns share its centre, and a Relation the solve leaves out does not
hold a part. And the engine works the freedoms out once per state of the Assembly, never during a drag."""
import os

import numpy as np
import pytest

from conftest import EXAMPLES_DIR
from freeshape import assembly as A
from freeshape.engine import InProcessEngine
from freeshape.engine import executor as EX
from test_golden_mates import _asm, _src
from test_relation_errors import _gear, _gears

Z = [0.0, 0.0, 1.0]
NEAR, FAR = [2.0, 5.0, 0.0], [18.0, 5.0, 8.0]         # the two joints of a block used as a link, in its own space


def _joint(a, ia, pa, ib, pb, kind="revolute"):
    m = a.make_mate(kind)
    m.update(a={"inst": ia, "frame": {"o": list(pa), "z": Z, "x": [1.0, 0.0, 0.0]}},
             b={"inst": ib, "frame": {"o": list(pb), "z": Z, "x": [1.0, 0.0, 0.0]}})
    a.add_mate(m)
    return m


def _plate(a):
    ip = a.insert(_src("plate"))
    a.set_fixed(ip, True)
    return ip


def _axis(a, m):
    return np.array(a.world_frame(m["a"])["o"], float)


def _off(turn, point):
    """How far the turn's axis (vertical here) passes from the vertical line through `point`, and its tilt."""
    assert abs(abs(turn["axis"][2]) - 1) < 1e-6, turn
    return float(np.linalg.norm((np.array(turn["origin"]) - point)[:2]))


def _chain(n):
    """A fixed plate and n blocks in a chain of revolutes on parallel axes, bent so no two links line up."""
    a = _asm()
    ip = _plate(a)
    links, mates, prev, at = [], [], ip, [10.0, 10.0, 10.0]
    for k in range(n):
        ib = a.insert(_src("block"))
        mates.append(_joint(a, prev, at, ib, NEAR))
        assert a.drive_mate(mates[-1]["id"], "rz", 35.0 + 20.0 * k)[1]
        links.append(ib)
        prev, at = ib, FAR
    assert not a.errors
    return a, links, mates


def test_both_links_of_a_two_link_arm_turn_about_their_own_joints():
    a, (l1, l2), (m1, m2) = _chain(2)
    free = a.instance_freedoms()
    assert len(free[l1]["turn"]) == 1 and free[l1]["slide"] == []
    assert _off(free[l1]["turn"][0], _axis(a, m1)) < 1e-4
    # the second link turns about its joint with the first, not about its own middle, and has no slide to show
    assert len(free[l2]["turn"]) == 1 and free[l2]["slide"] == []
    assert _off(free[l2]["turn"][0], _axis(a, m2)) < 1e-4


def test_a_part_between_two_free_parts_turns_about_the_joint_nearer_the_fixed_part():
    a, (l1, l2, l3), (m1, m2, m3) = _chain(3)
    free = a.instance_freedoms()
    assert len(free[l2]["turn"]) == 1
    assert _off(free[l2]["turn"][0], _axis(a, m2)) < 1e-4
    assert _off(free[l3]["turn"][0], _axis(a, m3)) < 1e-4 and free[l3]["slide"] == []
    assert _off(free[l1]["turn"][0], _axis(a, m1)) < 1e-4


def test_the_links_of_a_four_bar_turn_about_their_own_joints():
    a = _asm()
    ip = _plate(a)
    crank, coupler, rocker = (a.insert(_src("block")) for _ in range(3))
    ma = _joint(a, ip, [10.0, 10.0, 10.0], crank, NEAR)
    assert a.drive_mate(ma["id"], "rz", 70.0)[1]
    mb = _joint(a, crank, FAR, coupler, NEAR)
    assert a.drive_mate(mb["id"], "rz", -52.0)[1]
    mc = _joint(a, coupler, FAR, rocker, NEAR)
    assert a.drive_mate(mc["id"], "rz", -103.0)[1]
    # the last joint goes on the plate where the rocker's far end already is, so the loop closes as it stands
    end = a.T(rocker)[:3, :3] @ np.array(FAR) + a.T(rocker)[:3, 3]
    Tp = np.linalg.inv(a.T(ip))
    md = _joint(a, rocker, FAR, ip, (Tp[:3, :3] @ end + Tp[:3, 3]).tolist())
    assert not a.errors and a.dof == 1, (a.errors, a.dof, a.world_frame(md["a"])["o"])
    free = a.instance_freedoms()
    for link in (crank, coupler, rocker):
        assert len(free[link]["turn"]) == 1, (link, free[link])
    assert _off(free[crank]["turn"][0], _axis(a, ma)) < 1e-4 and free[crank]["slide"] == []
    assert _off(free[rocker]["turn"][0], _axis(a, md)) < 1e-4 and free[rocker]["slide"] == []
    # the coupler turns about a point that wanders as the linkage moves: its ring is on one of its own joints
    assert min(_off(free[coupler]["turn"][0], _axis(a, m)) for m in (mb, mc)) < 1e-4


def test_the_turns_of_a_ball_all_have_the_ball_as_their_origin():
    a = _asm()
    ip = _plate(a)
    ib = a.insert(_src("block"))
    m = _joint(a, ip, [30.0, 20.0, 10.0], ib, [3.0, 2.0, 0.0], kind="ball")
    assert not a.errors
    free = a.instance_freedoms()[ib]
    assert len(free["turn"]) == 3 and free["slide"] == []
    for t in free["turn"]:
        assert np.allclose(t["origin"], _axis(a, m), atol=1e-4), free["turn"]


def test_a_relation_the_solve_leaves_out_does_not_hold_the_parts():
    a, (m1, m2, m3) = _gears(3)
    _gear(a, m1, m2), _gear(a, m2, m3)
    r13 = _gear(a, m1, m3)
    assert a.drive_mate(m1["id"], "rz", 90.0)[1] and r13["id"] in a._conflicts
    free = a.instance_freedoms()
    for m in (m1, m2, m3):
        got = free[m["b"]["inst"]]
        assert len(got["turn"]) == 1 and got["slide"] == [], got       # geared together, the train still turns
        assert np.linalg.norm(np.cross(got["turn"][0]["axis"], a.world_frame(m["a"])["z"])) < 1e-6


# ---- the engine: once per state of the Assembly, never in a drag, and a failure is said

HINGE_ASM = os.path.join(EXAMPLES_DIR, "hinge.fasm")


def _rz(deg):
    c, s = np.cos(np.radians(deg)), np.sin(np.radians(deg))
    T = np.eye(4)
    T[:2, :2] = [[c, -s], [s, c]]
    return T.tolist()


@pytest.fixture
def counted(monkeypatch):
    calls = []
    real = A.AssemblyDoc.instance_freedoms
    monkeypatch.setattr(A.AssemblyDoc, "instance_freedoms", lambda self: (calls.append(1), real(self))[1])
    return calls


def test_a_drag_works_the_freedoms_out_at_no_tick_and_once_after(counted):
    eng = InProcessEngine()
    tab = eng.open_tab(HINGE_ASM)
    arm = next(i for i in eng.outputs(tab).instances if not i.fixed and i.free and i.free["turn"])
    eng.outputs(tab)
    assert len(counted) == 1                        # the same Assembly twice: worked out once
    pressed = arm.free
    eng.submit_edit(tab, {"op": "move_begin", "instance": arm.id})
    for deg in (5, 10, 15, 20):
        eng.submit_edit(tab, {"op": "move_to", "T": _rz(deg)})
        for _ in range(3):                          # a served move_to builds the outputs three times
            out = eng.outputs(tab)
        assert next(i for i in out.instances if i.id == arm.id).free == pressed
    assert len(counted) == 1                        # nothing worked out during the drag
    eng.submit_edit(tab, {"op": "move_end"})
    after = next(i for i in eng.outputs(tab).instances if i.id == arm.id)
    eng.outputs(tab)
    assert len(counted) == 2                        # once for where the drag left the parts
    assert len(after.free["turn"]) == 1
    eng.submit_edit(tab, {"op": "set_fixed", "instance": arm.id, "value": True})
    assert next(i for i in eng.outputs(tab).instances if i.id == arm.id).free is None and len(counted) == 3


def test_a_failing_freedoms_computation_is_logged_once_and_the_outputs_still_come(monkeypatch, capsys):
    def broken(self):
        raise ZeroDivisionError("freedoms test")
    monkeypatch.setattr(A.AssemblyDoc, "instance_freedoms", broken)
    monkeypatch.setattr(EX, "_FREEDOMS_FAILED", set(), raising=False)
    eng = InProcessEngine()
    tab = eng.open_tab(HINGE_ASM)
    out = eng.outputs(tab)
    arm = next(i for i in out.instances if not i.fixed)
    assert all(i.free is None for i in out.instances)
    eng.submit_edit(tab, {"op": "set_fixed", "instance": arm.id, "value": True})
    eng.outputs(tab)
    err = capsys.readouterr().err
    assert err.count("instance_freedoms failed") == 1 and "ZeroDivisionError: freedoms test" in err
