"""#77: dragging a sketch carries the points that ride on what moves (point_on a line, circle or arc) instead of
leaving them where they were, in the browser client's SketchSession.drag_* and the desktop Sketcher.mouse_drag
(both use freeshape/sketch_drag.py). Each test builds its own sketch, so each passes alone."""
import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import numpy as np  # noqa: E402
import pytest  # noqa: E402

from freeshape.sketch import Sketch  # noqa: E402
from freeshape.sketch_drag import SketchDrag  # noqa: E402
from freeshape.sketch_session import SketchSession  # noqa: E402
from tests.test_sketch_session import TOP  # noqa: E402

DROP = 47.29


def _boxed(free_size):
    """The issue's sketch: a 10.7 x 9 rectangle, sized but free to move, with a chamfer line across its bottom-right
    corner. Its end on the right side slides freely along it (the drag's direction). With `free_size` its end on the
    bottom side slides too; otherwise that end sits 1.83 from the corner."""
    sk = Sketch()
    bl, br = sk.add_point(0.0, 0.0), sk.add_point(10.7, 0.0)
    tr, tl = sk.add_point(10.7, 9.0), sk.add_point(0.0, 9.0)
    bottom, right = sk.add_line(bl, br), sk.add_line(br, tr)
    top, left = sk.add_line(tr, tl), sk.add_line(tl, bl)
    for ln, t in ((bottom, "horizontal"), (top, "horizontal"), (right, "vertical"), (left, "vertical")):
        sk.add_constraint(t, ln)
    sk.add_constraint("distance", bottom, value=10.7)
    sk.add_constraint("distance", right, value=9.0)
    p, q = sk.add_point(8.87, 0.0), sk.add_point(10.7, 1.83)
    chamfer = sk.add_line(p, q)
    sk.add_constraint("point_on", p, bottom)
    sk.add_constraint("point_on", q, right)
    if not free_size:
        sk.add_constraint("distance", br, p, value=1.83)
    assert sk.solve()
    return sk, {"bottom": bottom, "chamfer": chamfer, "p": p, "q": q, "br": br}


def _check_carried(before, after, ids, dy):
    for pid in ("br", "p", "q"):
        assert np.allclose(after.P(ids[pid]) - before.P(ids[pid]), [0.0, dy], atol=1e-4), pid
    length = np.linalg.norm(after.P(ids["q"]) - after.P(ids["p"]))
    assert length == pytest.approx(np.linalg.norm(before.P(ids["q"]) - before.P(ids["p"])), abs=1e-4)
    assert after.status["ok"]


@pytest.mark.parametrize("free_size", [True, False])
def test_web_dragging_the_box_carries_the_chamfer(free_size):
    sk, ids = _boxed(free_size)
    before = sk.copy()
    s = SketchSession("D1", "T1", None, TOP, None, name="Sketch 1")
    s.sk = sk
    s.drag_begin({"entity": ids["bottom"], "at": [5.0, 0.0]})
    out = s.drag_move({"at": [5.0, -DROP]})
    assert out["held"] is False
    s.drag_end()
    s.sk.solve()
    _check_carried(before, s.sk, ids, -DROP)


def test_web_corner_drag_still_resizes_an_unsized_rectangle():
    """Riders come along; the shape itself is still stretched by a corner drag, not moved whole."""
    sk, ids = _boxed(True)
    sk.constraints = [c for c in sk.constraints if c["type"] != "distance"]
    s = SketchSession("D1", "T1", None, TOP, None, name="Sketch 1")
    s.sk = sk
    bl0 = sk.P(sk.entities[ids["bottom"]]["p1"]).copy()
    s.drag_begin({"point": ids["br"], "at": [10.7, 0.0]})
    s.drag_move({"at": [14.7, -3.0]})
    s.drag_end()
    assert s.sk.P(ids["br"]) == pytest.approx([14.7, -3.0], abs=1e-2)
    assert s.sk.P(s.sk.entities[ids["bottom"]]["p1"])[0] == pytest.approx(bl0[0], abs=0.5)    # far side stays
    p = s.sk.P(ids["p"])
    assert p[1] == pytest.approx(-3.0, abs=1e-4)                     # still on the moved bottom side
    assert s.sk.status["ok"]


def test_what_is_joined_only_by_a_shared_end_stays_where_it_was():
    sk = Sketch()
    a, b = sk.add_point(0.0, 0.0), sk.add_point(5.0, 0.0)
    sk.add_line(a, b)
    d = SketchDrag(sk, "point", b, (5.0, 0.0))
    assert d.move((8.0, 2.0))
    d.result(sk)
    assert sk.P(b) == pytest.approx([8.0, 2.0]) and sk.P(a) == pytest.approx([0.0, 0.0])


def test_desktop_dragging_the_box_carries_the_chamfer():
    from test_sketch_inference import VP, _Ev, _sketcher
    sk, ids = _boxed(True)
    before = sk.copy()
    s = _sketcher(sk)
    x, y = s.scr(VP, np.array([5.0, 0.0]))
    s.mouse_press(VP, x, y, _Ev())
    assert s._drag and s._drag["id"] == ids["bottom"]
    for k in range(1, 5):                                    # 10 px per mm in the stub: 20 mm down
        s.mouse_drag(VP, x, y + 200 * k / 4, _Ev())
    s.mouse_release(VP, x, y + 200, _Ev(), True)
    _check_carried(before, s.sk, ids, -20.0)
