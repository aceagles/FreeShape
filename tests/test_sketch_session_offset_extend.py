"""I3.2: SketchSession.offset and extend, and the `sketch.offset` and `sketch.extend` messages (shapes in the
serve.py docstring, "Sketch sessions"). Each test builds what it needs, so each passes alone."""
import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import aiohttp  # noqa: E402
import pytest  # noqa: E402

from freeshape.sketch import Sketch  # noqa: E402
from freeshape.sketch_session import SketchError, SketchSession  # noqa: E402
from test_sketch_session import TOP, _ask, _connect, _open_doc, _run, root  # noqa: E402,F401


def _rect():
    """A closed 20 x 10 chain of four lines sharing corner points; returns (sketch, the bottom line's id)."""
    sk = Sketch()
    pts = [sk.add_point(x, y) for x, y in ((0, 0), (20, 0), (20, 10), (0, 10))]
    lines = [sk.add_line(pts[i], pts[(i + 1) % 4]) for i in range(4)]
    return sk, lines[0]


def _new(sk):
    return SketchSession("D1", "T1", None, TOP, sk.to_dict(), name="Sketch 1")


def _lines(s):
    return [k for k, e in s.sk.entities.items() if e["type"] == "line"]


def _offset_dims(s):
    return [c for c in s.sk.constraints if c["type"] == "offset"]


def _crossed():
    """A line (0,0)-(10,0) with a vertical at x=20 to reach."""
    sk = Sketch()
    lid = sk.add_line(sk.add_point(0, 0), sk.add_point(10, 0))
    sk.add_line(sk.add_point(20, -5), sk.add_point(20, 5))
    return sk, lid


def test_offsetting_one_line_of_a_rectangle_gives_a_closed_loop_and_a_dimension_of_2():
    sk, bottom = _rect()
    s = _new(sk)
    got = s.offset({"entity": bottom, "distance": 2})
    assert len(got["entities"]) == 4 and len(_lines(s)) == 8
    dims = _offset_dims(s)
    assert len(dims) == 1 and dims[0]["id"] == got["constraint"] and dims[0]["value"] == pytest.approx(2.0)
    corners = {tuple(round(float(v), 4) for v in s.sk.P(p)) for k in got["entities"] for p in s.sk.entity_points(k)}
    assert corners == {(-2, -2), (22, -2), (22, 12), (-2, 12)}
    assert len(s.undo_stack) == 1
    s.undo()
    assert len(_lines(s)) == 4 and not _offset_dims(s)


def test_offset_both_gives_two_loops():
    sk, bottom = _rect()
    s = _new(sk)
    got = s.offset({"entity": bottom, "distance": 2, "both": True})
    assert len(got["entities"]) == 8 and len(_lines(s)) == 12 and len(_offset_dims(s)) == 1
    s.undo()
    assert len(_lines(s)) == 4 and not _offset_dims(s)


def test_offset_refuses_a_missing_entity_a_zero_distance_and_a_stray_field_and_changes_nothing():
    sk, bottom = _rect()
    s = _new(sk)
    before = (s.sk.to_dict(), list(s.undo_stack))
    for body, field in (({"entity": "nope", "distance": 2}, "offset.entity"),
                        ({"entity": bottom, "distance": "x"}, "offset.distance"),
                        ({"entity": bottom, "distance": 0}, "distance"),
                        ({"entity": bottom, "distance": 1, "both": "yes"}, "offset.both"),
                        ({"entity": bottom, "distance": 1, "extra": 1}, "extra")):
        with pytest.raises(SketchError, match=field):
            s.offset(body)
    assert (s.sk.to_dict(), list(s.undo_stack)) == before


def test_extending_a_line_toward_a_crossing_line_moves_its_end_onto_it():
    sk, lid = _crossed()
    s = _new(sk)
    got = s.extend({"line": lid, "end": "p2"})
    assert got["from"] == pytest.approx([10, 0]) and got["to"] == pytest.approx([20, 0], abs=1e-6)
    assert s.sk.P(s.sk.entities[lid]["p2"]) == pytest.approx([20, 0], abs=1e-6)
    assert len(s.undo_stack) == 1
    s.undo()
    assert s.sk.P(s.sk.entities[lid]["p2"]) == pytest.approx([10, 0])
    assert not any(c["type"] == "point_on" for c in s.sk.constraints)


def test_extending_a_line_with_nothing_to_reach_is_refused_and_nothing_changes():
    sk, lid = _crossed()
    s = _new(sk)
    before = (s.sk.to_dict(), list(s.undo_stack))
    with pytest.raises(SketchError, match="nothing lies beyond"):
        s.extend({"line": lid, "end": "p1"})
    for body, field in (({"line": "nope", "end": "p1"}, "extend.line"), ({"line": lid, "end": "p3"}, "extend.end"),
                        ({"line": lid, "end": "p2", "x": 1}, "x")):
        with pytest.raises(SketchError, match=field):
            s.extend(body)
    assert (s.sk.to_dict(), list(s.undo_stack)) == before


def test_offset_and_extend_over_the_socket_reply_with_the_changed_sketch(root):
    r = root()
    _open_doc(r)

    async def go():
        async with aiohttp.ClientSession() as http:
            ws = await _connect(http, r)
            op = await _ask(ws, {"type": "sketch.open", "document": r.doc, "tab": "T1", "plane": TOP})
            assert op["type"] == "sketch.opened"
            line = await _ask(ws, {"type": "sketch.add", "shape": "line", "picks": [[1000, 1000], [1010, 1000]]})
            lid = line["made"]["entities"][0]
            await _ask(ws, {"type": "sketch.add", "shape": "line", "picks": [[1020, 995], [1020, 1005]]})
            off = await _ask(ws, {"type": "sketch.offset", "entity": lid, "distance": 3})
            assert off["type"] == "sketch.changed" and len(off["made"]["entities"]) == 1 and off["made"]["constraint"]
            assert len(off["sketch"]["entities"]) == 3
            ext = await _ask(ws, {"type": "sketch.extend", "line": lid, "end": "p2"})
            assert ext["type"] == "sketch.changed" and ext["made"]["to"] == pytest.approx([1020, 1000], abs=1e-5)
            assert ext["can_undo"] is True
            bad = await _ask(ws, {"type": "sketch.extend", "line": lid, "end": "p2"})
            assert bad["type"] == "error" and bad["for"] == "sketch.extend"
            bad = await _ask(ws, {"type": "sketch.offset", "entity": "zz", "distance": 1})
            assert bad["type"] == "error" and bad["for"] == "sketch.offset"
            await ws.close()
    _run(go(), 300)
