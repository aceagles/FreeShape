"""FS-78: an Assembly's outputs say what the mates leave each instance free to do (InstanceOut.free, from
AssemblyDoc.instance_freedoms), so the Browser client can put a rotation ring on the axis a part really turns about
and an arrow along the way it really slides. The hinge's arm (I2) is held to the fixed base (I1) by M5."""
import copy
import json
import os

import numpy as np

from test_assembly_move_reply_served import HINGE, _Hinge

PIN_O = np.array([15.0, 20.0, 10.0])      # M5's connector on the base, world (the base sits at the origin)
PIN_Z = np.array([0.0, 0.0, 1.0])


def _free(h, iid="I2"):
    return next(i for i in h.outputs().instances if i.id == iid).free


def _retype(h, kind):
    with open(os.path.join(HINGE, "hinge.fasm")) as fh:
        m = copy.deepcopy(next(m for m in json.load(fh)["mates"] if m["id"] == "M5"))
    m["type"] = kind
    h.edit({"op": "replace_mate", "mate": m})


def _on_pin(turn):
    """The turn is about the pin: its axis along it, its origin on it."""
    a, o = np.array(turn["axis"], float), np.array(turn["origin"], float)
    off = o - PIN_O
    return abs(abs(a @ PIN_Z) - 1) < 1e-6 and np.linalg.norm(off - (off @ PIN_Z) * PIN_Z) < 1e-4


def test_a_revolute_leaves_one_turn_about_the_pin(tmp_path):
    h = _Hinge(tmp_path)
    try:
        out = h.outputs()
        free = {i.id: i.free for i in out.instances}
        assert len(free["I2"]["turn"]) == 1 and free["I2"]["slide"] == []
        assert _on_pin(free["I2"]["turn"][0])
        # the origin is the point of the pin nearest the middle of the arm, not the connector
        arm = np.array(next(i.T for i in out.instances if i.id == "I2"), float)
        middle = arm[:3, :3] @ np.array([25.0, 66.0, 3.0]) + arm[:3, 3]
        assert abs((np.array(free["I2"]["turn"][0]["origin"]) - middle) @ PIN_Z) < 1e-4
        # the fixed base has none to tell; the pin, fastened to it, is held completely
        assert free["I1"] is None
        assert free["I3"] == {"turn": [], "slide": []}
    finally:
        h.close()


def test_the_motion_it_names_is_one_the_solver_leaves_alone(tmp_path):
    h = _Hinge(tmp_path)
    try:
        out = h.outputs()
        t = _free(h)["turn"][0]
        a, o = np.array(t["axis"], float), np.array(t["origin"], float)
        k = np.array([[0, -a[2], a[1]], [a[2], 0, -a[0]], [-a[1], a[0], 0]])
        r = np.eye(3) + np.sin(0.4) * k + (1 - np.cos(0.4)) * (k @ k)
        M = np.eye(4)
        M[:3, :3], M[:3, 3] = r, o - r @ o
        start = np.array(next(i.T for i in out.instances if i.id == "I2"), float)
        h.edit({"op": "move_begin", "instance": "I2"})
        got = h.edit({"op": "move_to", "T": M.tolist()})
        h.edit({"op": "move_end"})
        assert np.allclose(np.array(got["placements"]["I2"], float), M @ start, atol=1e-6)
        # the ring stays on the pin when the arm has turned
        assert _on_pin(_free(h)["turn"][0])
    finally:
        h.close()


def test_a_slider_leaves_one_slide_and_a_cylindrical_both(tmp_path):
    h = _Hinge(tmp_path)
    try:
        _retype(h, "slider")
        free = _free(h)
        assert free["turn"] == [] and len(free["slide"]) == 1
        assert abs(abs(np.array(free["slide"][0]["axis"]) @ PIN_Z) - 1) < 1e-6
        _retype(h, "cylindrical")
        free = _free(h)
        assert len(free["turn"]) == 1 and len(free["slide"]) == 1
        assert _on_pin(free["turn"][0])
        assert abs(abs(np.array(free["slide"][0]["axis"]) @ PIN_Z) - 1) < 1e-6
    finally:
        h.close()


def test_a_planar_leaves_two_slides_and_a_turn_and_a_fastened_nothing(tmp_path):
    h = _Hinge(tmp_path)
    try:
        _retype(h, "planar")
        free = _free(h)
        assert len(free["turn"]) == 1 and len(free["slide"]) == 2
        assert abs(abs(np.array(free["turn"][0]["axis"]) @ PIN_Z) - 1) < 1e-6
        assert all(abs(np.array(s["axis"]) @ PIN_Z) < 1e-6 for s in free["slide"])
        _retype(h, "fastened")
        assert _free(h) == {"turn": [], "slide": []}
    finally:
        h.close()


def test_nothing_holds_an_instance_with_no_active_mate_or_with_nothing_fixed(tmp_path):
    h = _Hinge(tmp_path)
    try:
        h.edit({"op": "set_fixed", "instance": "I1", "value": False})
        # the mated set moves as a whole: every freedom is left, so the handles are the part's own
        assert _free(h) is None and _free(h, "I1") is None
        h.edit({"op": "set_fixed", "instance": "I1", "value": True})
        assert _free(h) is not None
        h.edit({"op": "set_suppressed", "mate": "M5", "value": True})
        assert _free(h) is None
    finally:
        h.close()
