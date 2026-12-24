"""FS-78: a long drag in a sketch follows the pointer. Each move used to be solved from the sketch as it was at the press
with the whole offset, and once the offset was a few millimetres the solve of a sketch with tangents and perpendiculars
failed, the move came back held and the point jumped back to where it started. Each test builds what it needs."""
import pytest

from freeshape.sketch_session import SketchSession

TOP = {"kind": "std", "name": "Top"}


def _clip():
    """A thin rectangle standing on the origin (its short side dimensioned to 2), its long side tangent to a circle of
    diameter 3 whose centre is free, and a second line tangent to that circle. `p2` is the top of the long side."""
    sketch = {
        "points": {"origin": [0.0, 0.0], "p2": [-2.7, 12.1], "p4": [-4.65, 11.65], "p6": [-1.95, -0.45],
                   "p10": [0.9, 12.8], "p11": [0.75, 0.15], "p21": [-0.6, 9.7]},
        "entities": {"l3": {"type": "line", "p1": "origin", "p2": "p2"},
                     "l5": {"type": "line", "p1": "p2", "p2": "p4"},
                     "l7": {"type": "line", "p1": "p4", "p2": "p6"},
                     "l9": {"type": "line", "p1": "p6", "p2": "origin"},
                     "l12": {"type": "line", "p1": "p10", "p2": "p11"},
                     "c24": {"type": "circle", "c": "p21", "r": 1.5}},
        "constraints": [{"id": "k1", "type": "perpendicular", "refs": ["l9", "l7"]},
                        {"id": "k2", "type": "perpendicular", "refs": ["l3", "l5"]},
                        {"id": "k3", "type": "perpendicular", "refs": ["l7", "l5"]},
                        {"id": "k4", "type": "distance", "refs": ["l5"], "value": 2.0},
                        {"id": "k5", "type": "diameter", "refs": ["c24"], "value": 3.0},
                        {"id": "k6", "type": "tangent", "refs": ["l12", "c24"]},
                        {"id": "k7", "type": "tangent", "refs": ["l3", "c24"]}],
    }
    s = SketchSession("D1", "T1", None, TOP, sketch, name="Sketch 1")
    assert s.sk.solve()
    return s


def _drag(s, pid, offset, steps):
    start = [float(x) for x in s.sk.points[pid]]
    s.drag_begin({"point": pid, "at": start})
    outs = [s.drag_move({"at": [start[0] + offset[0] * k / steps, start[1] + offset[1] * k / steps]})
            for k in range(1, steps + 1)]
    s.drag_end()
    return start, outs


@pytest.mark.parametrize("steps", [1, 50])
@pytest.mark.parametrize("offset", [[50.0, 0.0], [-30.0, 40.0]])
def test_a_50_mm_drag_ends_where_the_pointer_is_in_one_move_and_in_many(steps, offset):
    s = _clip()
    start, outs = _drag(s, "p2", offset, steps)
    want = [start[0] + offset[0], start[1] + offset[1]]
    assert not any(o["held"] for o in outs)
    assert outs[-1]["points"]["p2"] == pytest.approx(want, abs=1e-3)
    assert [float(x) for x in s.sk.points["p2"]] == pytest.approx(want, abs=1e-3)
    assert s.sk.solve()                                 # what the drag left meets every constraint
    assert abs(s.sk.points["p21"][0] - (-0.6)) > 1.0    # the circle the long side touches went with it


def test_a_point_that_cannot_reach_the_pointer_stops_short_instead_of_jumping_back():
    s = _clip()
    # p6 ends the 2 mm side that stands on the origin: it can only swing round the origin, 2 mm out
    start, outs = _drag(s, "p6", [20.0, 0.0], 10)
    assert outs[-1]["held"] is True
    end = outs[-1]["points"]["p6"]
    assert end != pytest.approx(start, abs=1e-3)
    assert end[0] > start[0]
    assert sum(x * x for x in end) == pytest.approx(4.0, abs=1e-3)
    assert [float(x) for x in s.sk.points["p6"]] == pytest.approx(end, abs=1e-6)
