"""I2.9: a gear relation and one large move of a Mate's part (reproduces the ~112 degree report of I2.5).

The engine keeps the moved part where it was put (`solve(keep=...)`) and solves the rest. With a relation on the mate a
single 120 degree step starts outside the solver's basin and ends on a pose that still satisfies the relation but not the
requested angle (62 degrees). move_instance and move_to share the path, so the two agree; steps of 60 degrees or less
reach the angle. Clients move in small steps, so this is recorded as a known limit, not changed."""
import numpy as np
import pytest

from freeshape import assembly as A
from freeshape.engine import InProcessEngine
from scripts.smoke import mates_common as C


def _scene(tmp_path):
    a, (m1, m2) = C.mated_blocks("revolute", "revolute")
    C.relate(a, "gear", m1, m2, 2.0)
    path = str(tmp_path / "gear.fasm")
    a.save(path)
    return path, m1["b"]["inst"], a.world_frame(m1["a"])


def _turn(eng, tab, iid, frame, deg, steps):
    eng.submit_edit(tab, {"op": "move_begin", "instance": iid})
    for k in range(1, steps + 1):
        T = A.rot_about(frame["z"], np.radians(deg * k / steps), frame["o"]).tolist()
        eng.submit_edit(tab, {"op": "move_to", "T": T})
    eng.submit_edit(tab, {"op": "move_end"})
    return [m["values"]["rz"] for m in eng._get(tab).doc.mates]


@pytest.mark.parametrize("steps", [6, 10])
def test_small_steps_reach_the_angle_and_the_gear_holds(tmp_path, steps):
    path, iid, frame = _scene(tmp_path)
    eng = InProcessEngine()
    try:
        tab = eng.open_tab(path)
        v1, v2 = _turn(eng, tab, iid, frame, 120.0, steps)
        assert v1 == pytest.approx(120.0, abs=0.5) and v2 == pytest.approx(2 * v1, abs=1e-3)
    finally:
        eng.close()


def test_one_large_step_keeps_the_gear_but_not_the_requested_angle(tmp_path):
    path, iid, frame = _scene(tmp_path)
    eng = InProcessEngine()
    try:
        tab = eng.open_tab(path)
        T = A.rot_about(frame["z"], np.radians(120.0), frame["o"]).tolist()
        eng.submit_edit(tab, {"op": "move_instance", "instance": iid, "T": T})
        v1, v2 = (m["values"]["rz"] for m in eng._get(tab).doc.mates)
        assert v2 == pytest.approx(2 * v1, abs=1e-3)                 # the relation holds
        assert abs(v1 - 120.0) > 10.0                                 # the known limit: the angle fell short
    finally:
        eng.close()
