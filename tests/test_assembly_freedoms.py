"""FS-78: where AssemblyDoc.instance_freedoms puts a part's turns, for the cases the hinge does not show: links of a
chain turn about their own joints, a ball's turns share its centre, and a Relation the solve leaves out does not
hold a part. And the engine works the freedoms out once per state of the Assembly, never during a drag."""
import copy
import json
import os

import numpy as np
import pytest
from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
from OCP.gp import gp_Pnt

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
        held = next(i for i in out.instances if i.id == arm.id).free
        # carried with the arm: about its own pin that is where it was
        assert held["slide"] == [] and np.allclose(held["turn"][0]["axis"], pressed["turn"][0]["axis"], atol=1e-9)
        assert np.allclose(held["turn"][0]["origin"], pressed["turn"][0]["origin"], atol=1e-6)
    assert len(counted) == 1                        # nothing worked out during the drag
    eng.submit_edit(tab, {"op": "move_end"})
    after = next(i for i in eng.outputs(tab).instances if i.id == arm.id)
    eng.outputs(tab)
    assert len(counted) == 2                        # once for where the drag left the parts
    assert len(after.free["turn"]) == 1
    eng.submit_edit(tab, {"op": "set_fixed", "instance": arm.id, "value": True})
    assert next(i for i in eng.outputs(tab).instances if i.id == arm.id).free is None and len(counted) == 3


def _hinge_mate(**change):
    with open(HINGE_ASM) as fh:
        m = copy.deepcopy(next(m for m in json.load(fh)["mates"] if m["id"] == "M5"))
    m.update(change)
    return m


def _free_of(eng, tab, iid="I2"):
    return next(i for i in eng.outputs(tab).instances if i.id == iid).free


def test_a_drag_never_ended_does_not_hold_the_freedoms_for_later_edits():
    eng = InProcessEngine()
    tab = eng.open_tab(HINGE_ASM)
    eng.submit_edit(tab, {"op": "replace_mate", "mate": _hinge_mate(type="planar")})
    planar = _free_of(eng, tab)
    assert len(planar["turn"]) == 1 and len(planar["slide"]) == 2
    eng.submit_edit(tab, {"op": "move_begin", "instance": "I2"})
    T = np.eye(4)
    T[0, 3] = 5.0
    eng.submit_edit(tab, {"op": "move_to", "T": T.tolist()})
    assert len(_free_of(eng, tab)["slide"]) == 2
    # no move_end ever comes (a failed POST, a reload, a closed page): every later edit still shows its own freedoms
    eng.submit_edit(tab, {"op": "replace_mate", "mate": _hinge_mate(type="slider")})
    slider = _free_of(eng, tab)
    assert slider["turn"] == [] and len(slider["slide"]) == 1
    eng.submit_edit(tab, {"op": "replace_mate", "mate": _hinge_mate(type="fastened")})
    assert _free_of(eng, tab) == {"turn": [], "slide": []}
    eng.submit_edit(tab, {"op": "undo"})
    back = _free_of(eng, tab)
    assert back["turn"] == [] and len(back["slide"]) == 1
    # the drag is still the open one: a move_to moves from where it began, and its freedoms are the slider's
    eng.submit_edit(tab, {"op": "move_to", "T": np.eye(4).tolist()})
    assert _free_of(eng, tab)["turn"] == []
    eng.submit_edit(tab, {"op": "move_end"})


def test_during_a_drag_the_freedoms_go_with_the_part(counted):
    eng = InProcessEngine()
    tab = eng.open_tab(HINGE_ASM)
    eng.submit_edit(tab, {"op": "replace_mate", "mate": _hinge_mate(type="planar")})
    start = next(i for i in eng.outputs(tab).instances if i.id == "I2")
    T0, pressed = np.array(start.T, float), start.free
    slide = np.array(pressed["slide"][0]["axis"], float)
    n = len(counted)
    eng.submit_edit(tab, {"op": "move_begin", "instance": "I2"})
    for mm in (10.0, 25.0, 40.0):
        M = np.eye(4)
        M[:3, 3] = slide * mm
        eng.submit_edit(tab, {"op": "move_to", "T": M.tolist()})
        now = next(i for i in eng.outputs(tab).instances if i.id == "I2")
        went = np.array(now.T, float)[:3, 3] - T0[:3, 3]
        assert np.allclose(went, slide * mm, atol=1e-6)
        # the ring is where the part is, not where it was pressed
        assert np.allclose(np.array(now.free["turn"][0]["origin"]) - pressed["turn"][0]["origin"], went, atol=1e-6)
    assert len(counted) == n                        # and nothing was worked out for it
    eng.submit_edit(tab, {"op": "move_end"})
    after = _free_of(eng, tab)
    assert len(counted) == n + 1
    assert np.allclose(np.array(after["turn"][0]["origin"]) - pressed["turn"][0]["origin"], slide * 40.0, atol=1e-4)


def test_the_freedoms_follow_the_parts_shape_and_the_errors_not_the_part_objects_address(counted):
    eng = InProcessEngine()
    tab = eng.open_tab(HINGE_ASM)
    doc = eng._get(tab).doc
    before = _free_of(eng, tab)
    n = len(counted)
    # the same Part object, changed in place (twice as long): worked out again, with the ring where the middle now is
    part = doc.parts["I2"]
    box = A.K.bbox(part.shape)
    part.shape = BRepPrimAPI_MakeBox(gp_Pnt(*[float(v) for v in box[0]]), *[float(b - a) * (2 if k == 2 else 1)
                                     for k, (a, b) in enumerate(zip(box[0], box[1]))]).Shape()
    after = _free_of(eng, tab)
    assert len(counted) == n + 1
    assert abs(after["turn"][0]["origin"][2] - before["turn"][0]["origin"][2]) > 1.0
    # an error that takes a mate out of the solve changes which mates are active: worked out again
    doc.errors["M5"] = "Can't be solved together with the other mates (shown red)"
    _free_of(eng, tab)
    assert len(counted) == n + 2


def test_a_failing_freedoms_computation_is_logged_once_and_the_outputs_still_come(monkeypatch, capsys):
    tries = []

    def broken(self):
        tries.append(1)
        raise ZeroDivisionError(f"freedoms test {len(tries)}")        # a message that differs every time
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
    assert len(tries) == 2 and err.count("instance_freedoms failed") == 1 and "ZeroDivisionError: freedoms test 1" in err
