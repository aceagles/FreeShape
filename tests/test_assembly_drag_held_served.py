"""FS-78: every placement a move_to answers with during a drag of a mated instance lies on its mates. The Browser client
draws a mated instance only at these answers (web/src/assembly/live.ts), so what it shows is never further off a mate
than the tolerance here. The hinge's arm (I2) is dragged by translations, as an arrow of its gizmo sends them: held by
its revolute, and by the same two connectors as a slider; with the mate's free direction, and against it."""
import copy
import json
import os

import numpy as np

from test_assembly_move_reply_served import HINGE, _Hinge

TOL_MM = 1e-6            # how far off its mate a solved placement may be
TOL_RAD = 1e-9
ARM = "I2"


def _arm(out):
    return np.array(next(i.T for i in out.instances if i.id == ARM), float)


def _residual(out, kind):
    """(mm, radians) the arm's connector is off the base's: a slider's travel along the axis is free, and so is a
    revolute's turn about it."""
    m = next(m for m in out.mates if m.id == "M5")
    assert m.type == kind and (m.a.instance, m.b.instance) == ("I1", ARM)
    a, b = m.a.world, m.b.world
    za, zb = np.array(a["z"], float), np.array(b["z"], float)
    gap = np.array(b["o"], float) - np.array(a["o"], float)
    along = float(gap @ za)
    across = float(np.linalg.norm(gap - along * za))
    tilt = float(np.linalg.norm(np.cross(za, zb)))         # the sine: arccos near 1 is only good to 1e-8
    if kind == "revolute":
        return float(np.hypot(across, along)), tilt
    xa, xb = np.array(a["x"], float), np.array(b["x"], float)
    return across, max(tilt, float(np.linalg.norm(np.cross(xa, xb))))


def _drag(h, kind, direction, steps=8, step_mm=4.0):
    """Drag the arm `steps` moves of `step_mm` along `direction`; the arm's placement after each answer."""
    seen = []
    h.edit({"op": "move_begin", "instance": ARM})
    try:
        last = _arm(h.outputs())
        for k in range(1, steps + 1):
            T = np.eye(4)
            T[:3, 3] = np.asarray(direction, float) * step_mm * k
            got = h.edit({"op": "move_to", "T": T.tolist()})
            out = h.outputs()
            # the answer is what the client draws: the arm where the reply put it, or where it was when left out
            last = np.array(got["placements"][ARM], float) if ARM in got["placements"] else last
            assert np.allclose(last, _arm(out), atol=1e-12)
            mm, rad = _residual(out, kind)
            assert mm < TOL_MM and rad < TOL_RAD, (kind, direction, k, mm, rad)
            seen.append(last)
    finally:
        h.edit({"op": "move_end"})
    return seen


def _as_slider(h):
    with open(os.path.join(HINGE, "hinge.fasm")) as fh:
        m = copy.deepcopy(next(m for m in json.load(fh)["mates"] if m["id"] == "M5"))
    m["type"] = "slider"
    h.edit({"op": "replace_mate", "mate": m})


def test_revolute_every_answer_of_a_drag_lies_on_the_mate(tmp_path):
    h = _Hinge(tmp_path)
    try:
        start = _arm(h.outputs())
        # across the pin (the arm's own Y): the arm swings, and each answer is on the pin
        seen = _drag(h, "revolute", start[:3, 1])
        assert np.linalg.norm(seen[-1][:3, 3] - start[:3, 3]) > 1.0
    finally:
        h.close()


def test_revolute_dragged_along_the_pin_does_not_move(tmp_path):
    h = _Hinge(tmp_path)
    try:
        start = _arm(h.outputs())
        for T in _drag(h, "revolute", [0, 0, 1]):
            assert np.abs(T - start).max() < TOL_MM
    finally:
        h.close()


def test_slider_every_answer_of_a_drag_lies_on_the_mate(tmp_path):
    h = _Hinge(tmp_path)
    try:
        _as_slider(h)
        start = _arm(h.outputs())
        # along its axis the arm goes where it is dragged
        seen = _drag(h, "slider", [0, 0, 1])
        assert np.allclose(seen[-1][:3, 3] - start[:3, 3], [0, 0, 32.0], atol=TOL_MM)
        assert np.allclose(seen[-1][:3, :3], start[:3, :3], atol=TOL_RAD)
    finally:
        h.close()


def test_slider_dragged_across_its_axis_does_not_move(tmp_path):
    h = _Hinge(tmp_path)
    try:
        _as_slider(h)
        start = _arm(h.outputs())
        for direction in (start[:3, 0], start[:3, 1]):
            for T in _drag(h, "slider", direction):
                assert np.abs(T - start).max() < TOL_MM
    finally:
        h.close()
