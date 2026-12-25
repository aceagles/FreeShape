"""I3.1: polygon, slot, ellipse and spline in SketchSession.add (and the `sketch.add` message). Each test builds its
own session, so each passes alone."""
import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import pytest  # noqa: E402

from freeshape import kernel as K  # noqa: E402
from freeshape.sketch_session import SketchError, SketchSession  # noqa: E402
from test_sketch_session import TOP  # noqa: E402


def _new():
    return SketchSession("D1", "T1", None, TOP, None, name="Sketch 1")


def _regions(s):
    return len(K.sketch_regions(K.std_plane("Top"), s.sk.curves()))


def _kinds(s, ids):
    return sorted(s.sk.entities[i]["type"] for i in ids)


def _one_step(s, body):
    before = len(s.undo_stack)
    made = s.add(body)
    assert len(s.undo_stack) == before + 1
    s.undo()
    assert len(s.undo_stack) == before and not s.sk.entities
    return made


def test_a_six_sided_polygon_gives_six_lines_and_one_region_in_one_step():
    s = _new()
    body = {"shape": "polygon", "picks": [[0, 0], [10, 0]], "sides": 6}
    made = s.add(body)
    lines, circle = made["entities"][:-1], made["entities"][-1]
    assert _kinds(s, lines) == ["line"] * 6 and s.sk.entities[circle]["type"] == "circle"
    assert _regions(s) == 1
    s.undo()
    assert _regions(s) == 0
    _one_step(_new(), {"shape": "polygon", "picks": [[0, 0], [10, 0]], "sides": 5, "mode": "circumscribed"})


def test_a_slot_gives_two_lines_two_arcs_and_one_region_in_one_step():
    s = _new()
    body = {"shape": "slot", "picks": [[0, 0], [20, 0]], "width": 6}
    made = s.add(body)
    assert _kinds(s, made["entities"][:4]) == ["arc", "arc", "line", "line"]
    assert s.sk.entities[made["entities"][4]]["construction"] is True
    assert _regions(s) == 1
    _one_step(_new(), body)


def test_an_ellipse_gives_one_entity_and_one_region_in_one_step():
    s = _new()
    body = {"shape": "ellipse", "picks": [[0, 0], [10, 0]], "minor": 4}
    made = s.add(body)
    assert _kinds(s, made["entities"]) == ["ellipse"] and _regions(s) == 1
    _one_step(_new(), body)


def test_a_closed_five_point_spline_gives_one_region_and_an_open_one_none():
    pts = [[0, 0], [10, 2], [14, 10], [5, 15], [-3, 8]]
    s = _new()
    made = s.add({"shape": "spline", "picks": pts, "closed": True})
    assert _kinds(s, made["entities"]) == ["spline"] and _regions(s) == 1
    s.undo()
    s.add({"shape": "spline", "picks": pts})
    assert _regions(s) == 0
    _one_step(_new(), {"shape": "spline", "picks": pts, "closed": True})


@pytest.mark.parametrize("body,field", [
    ({"shape": "circle", "picks": [[0, 0]], "radius": 3, "width": 2}, "width"),
    ({"shape": "circle", "picks": [[0, 0]], "radius": 3, "sides": 6}, "sides"),
    ({"shape": "line", "picks": [[0, 0], [1, 0]], "closed": True}, "closed"),
    ({"shape": "slot", "picks": [[0, 0], [9, 0]], "width": 2, "minor": 1}, "minor"),
    ({"shape": "slot", "picks": [[0, 0], [9, 0]], "width": 2, "mode": "inscribed"}, "mode"),
    ({"shape": "spline", "picks": [[0, 0]]}, "picks"),
    ({"shape": "spline", "picks": [[i, i % 3] for i in range(201)]}, "picks"),
    ({"shape": "polygon", "picks": [[0, 0], [5, 0]], "sides": 65}, "sides"),
    ({"shape": "polygon", "picks": [[0, 0], [5, 0]], "sides": 2}, "sides"),
    ({"shape": "polygon", "picks": [[0, 0], [5, 0]], "sides": 6, "mode": "x"}, "mode"),
    ({"shape": "polygon", "picks": [[0, 0], [5, 0]]}, "sides"),
    ({"shape": "slot", "picks": [[0, 0], [9, 0]]}, "width"),
    ({"shape": "ellipse", "picks": [[0, 0], [9, 0]], "minor": -1}, "minor"),
    ({"shape": "spline", "picks": [[0, 0], [1, 1]], "closed": "yes"}, "closed"),
])
def test_a_wrong_field_is_refused_naming_it_and_changes_nothing(body, field):
    s = _new()
    s.add({"shape": "line", "picks": [[0, 0], [1, 0]]})
    state, undo = s.sk.to_dict(), len(s.undo_stack)
    with pytest.raises(SketchError, match=field):
        s.add(body)
    assert s.sk.to_dict() == state and len(s.undo_stack) == undo
