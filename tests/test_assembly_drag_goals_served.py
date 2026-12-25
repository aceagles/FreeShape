"""FS-78: a move_to over `freeshape serve` is a goal, followed by the rules the desktop's triad and body drag use
(AssemblyDoc.follow_motion and follow_point): the dragged instance goes as near the asked pose as its mates allow.
Before, the motion was applied rigidly and the mates then pulled the part back the shortest way, so a pull that was
not already an allowed motion mostly did nothing. The hinge's arm (I2) is held to the fixed base (I1) by M5."""
import copy
import json
import os

import numpy as np

from test_assembly_move_reply_served import HINGE, _Hinge

ARM = "I2"
PIN_O = np.array([15.0, 20.0, 10.0])
PIN_Z = np.array([0.0, 0.0, 1.0])
MIDDLE = np.array([25.0, 66.0, 3.0])       # the middle of the arm, in its own space


def _arm(h):
    return np.array(next(i.T for i in h.outputs().instances if i.id == ARM), float)


def _mate(h, **change):
    with open(os.path.join(HINGE, "hinge.fasm")) as fh:
        m = copy.deepcopy(next(m for m in json.load(fh)["mates"] if m["id"] == "M5"))
    m.update({k: v for k, v in change.items() if k != "b_o"})
    if "b_o" in change:
        m["b"]["frame"]["o"] = change["b_o"]
    h.edit({"op": "replace_mate", "mate": m})


def _handle(T0, kind, k, value):
    """The motion a handle of the own-axes gizmo sends: along the arm's axis k by `value` mm, or about that axis
    through the arm's middle by `value` degrees."""
    axis, o = T0[:3, k], T0[:3, :3] @ MIDDLE + T0[:3, 3]
    M = np.eye(4)
    if kind == "arrow":
        M[:3, 3] = axis * value
        return M
    a = np.radians(value)
    Kx = np.array([[0, -axis[2], axis[1]], [axis[2], 0, -axis[0]], [-axis[1], axis[0], 0]])
    R = np.eye(3) + np.sin(a) * Kx + (1 - np.cos(a)) * Kx @ Kx
    M[:3, :3] = R
    M[:3, 3] = o - R @ o
    return M


def _moved(h, kind, k):
    """How far (mm at the arm's far corner) a drag of one handle takes the arm, in eight steps."""
    T0 = _arm(h)
    h.edit({"op": "move_begin", "instance": ARM})
    for step in range(1, 9):
        h.edit({"op": "move_to", "T": _handle(T0, kind, k, (3.0 if kind == "arrow" else 5.0) * step).tolist()})
    T1 = _arm(h)
    h.edit({"op": "move_end"})
    if not np.allclose(T1, T0, atol=1e-9):                # (a drag that moved nothing keeps no undo step)
        h.edit({"op": "undo"})
        assert np.allclose(_arm(h), T0, atol=1e-9)        # one undo: the pose the drag started from
    far = np.array([50.0, 132.0, 6.0, 1.0])
    return float(np.linalg.norm((T1 - T0) @ far))


def _handles(h):
    return {f"{kind}{'XYZ'[k]}" for kind in ("arrow", "ring") for k in range(3) if _moved(h, kind, k) > 1.0}


def test_the_hinge_arm_moves_by_the_handles_that_have_a_part_along_its_swing(tmp_path):
    h = _Hinge(tmp_path)
    try:
        # as the example stands the arm's middle is straight out from the pin along its X, so a pull along X has
        # nothing along the swing; a pull along Y is the swing, and the ring about Z turns it about the pin. A pull
        # along the pin, or a turn about an axis across it, is no motion the pin allows: the arm stays
        assert _handles(h) == {"arrowY", "ringZ"}
    finally:
        h.close()


def test_a_bar_pinned_through_its_middle_turns_only_by_the_ring_about_the_pin(tmp_path):
    h = _Hinge(tmp_path)
    try:
        _mate(h, b_o=[25.0, 66.0, 3.0])
        # its middle is on the pin, so no pull on the middle can turn it: the Browser client shows the one ring
        assert _handles(h) == {"ringZ"}
    finally:
        h.close()


def test_a_ring_turn_is_about_the_pin_by_the_angle_asked(tmp_path):
    h = _Hinge(tmp_path)
    try:
        T0 = _arm(h)
        h.edit({"op": "move_begin", "instance": ARM})
        got = h.edit({"op": "move_to", "T": _handle(T0, "ring", 2, 30.0).tolist()})
        T1 = np.array(got["placements"][ARM], float)
        h.edit({"op": "move_end"})
        R = T1[:3, :3] @ T0[:3, :3].T
        assert abs(np.degrees(np.arctan2(R[1, 0], R[0, 0])) - 30.0) < 1e-4 and abs(R[2, 2] - 1) < 1e-9
        assert np.allclose(T1[:3, :3] @ np.linalg.inv(T0)[:3, :3] @ (PIN_O - T0[:3, 3]) + T1[:3, 3], PIN_O, atol=1e-6)
    finally:
        h.close()


def test_a_grabbed_point_goes_as_near_its_target_as_the_pin_allows(tmp_path):
    h = _Hinge(tmp_path)
    try:
        T0 = _arm(h)
        grab = np.array([25.0, 120.0, 3.0])
        p0 = T0[:3, :3] @ grab + T0[:3, 3]
        r = p0 - PIN_O
        r -= (r @ PIN_Z) * PIN_Z
        # a target a quarter turn round the pin and twice as far out, seen from along the pin: out of reach
        def at(deg, scale):
            a = np.radians(deg)
            return PIN_O + scale * (np.cos(a) * r + np.sin(a) * np.cross(PIN_Z, r)) + (p0 - PIN_O) @ PIN_Z * PIN_Z
        point = {"local": grab.tolist(), "plane": [[1, 0, 0], [0, 1, 0]]}
        got = h.edit({"op": "move_begin", "instance": ARM, "point": {**point, "target": at(90, 2).tolist()}})
        T1 = np.array(got["placements"][ARM], float)        # the press carries the first goal and is answered
        # the point is on the line from the pin to the target, at its own radius: the arm turned a quarter
        assert np.allclose(T1[:3, :3] @ grab + T1[:3, 3], at(90, 1), atol=1e-3)
        # a target it can reach is reached
        got = h.edit({"op": "move_to", "point": {**point, "target": at(30, 1).tolist()}})
        T2 = np.array(got["placements"][ARM], float)
        assert np.allclose(T2[:3, :3] @ grab + T2[:3, 3], at(30, 1), atol=1e-4)
        h.edit({"op": "move_to", "point": {**point, "target": p0.tolist()}})
        assert np.allclose(_arm(h), T0, atol=1e-3)
        h.edit({"op": "move_end"})
        status, _ = h.request("POST", f"{h.tab}/edit", {"op": "move_to", "point": {"local": [0, 0]}})
        assert status == 400
    finally:
        h.close()


def test_move_begin_with_the_first_position_answers_like_a_move_to(tmp_path):
    h = _Hinge(tmp_path)
    try:
        T0 = _arm(h)
        got = h.edit({"op": "move_begin", "instance": ARM, "T": _handle(T0, "ring", 2, 20.0).tolist(), "goal": "turn"})
        assert set(got["placements"]) == {ARM}
        assert np.allclose(np.array(got["placements"][ARM]), _arm(h), atol=1e-12)
        assert "placements" not in h.edit({"op": "move_end"})
        assert "placements" not in h.edit({"op": "move_begin", "instance": ARM})      # the old press, still taken
        h.edit({"op": "move_end"})
        h.edit({"op": "undo"})
        assert np.allclose(_arm(h), T0, atol=1e-9)
    finally:
        h.close()


def test_an_unmated_instance_goes_exactly_where_it_is_moved(tmp_path):
    h = _Hinge(tmp_path)
    try:
        h.edit({"op": "delete_mates", "ids": ["M5"]})
        T0 = _arm(h)
        for kind, k, v in (("arrow", 0, 12.5), ("ring", 1, 40.0)):
            M = _handle(T0, kind, k, v)
            h.edit({"op": "move_begin", "instance": ARM})
            got = h.edit({"op": "move_to", "T": M.tolist()})
            h.edit({"op": "move_end"})
            assert np.allclose(np.array(got["placements"][ARM]), M @ T0, atol=1e-9)
            h.edit({"op": "undo"})
    finally:
        h.close()
