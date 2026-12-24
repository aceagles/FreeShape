"""FS-78: what a drag in a sketch does with the rest of the sketch (freeshape/sketch_drag.py), through the browser's
SketchSession.drag_* and the desktop's Sketcher. The item follows the pointer, or gets as near as the constraints let it;
the constraints hold in every answer; nothing jumps or flies off; out and back ends where it began. Each test builds its
own sketch, so each passes alone."""
import math
import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import numpy as np  # noqa: E402
import pytest  # noqa: E402

from freeshape import sketch_ops as OPS  # noqa: E402
from freeshape.sketch import ORIGIN, Sketch  # noqa: E402
from freeshape.sketch_session import SketchSession  # noqa: E402

TOP = {"kind": "std", "name": "Top"}


def _box(sk, x0, y0, x1, y1, sized=False):
    p = [sk.add_point(*q) for q in ((x0, y0), (x1, y0), (x1, y1), (x0, y1))]
    ln = [sk.add_line(p[i], p[(i + 1) % 4]) for i in range(4)]
    for i, t in enumerate(("horizontal", "vertical", "horizontal", "vertical")):
        sk.add_constraint(t, ln[i])
    if sized:
        sk.add_constraint("distance", ln[0], value=float(x1 - x0))
        sk.add_constraint("distance", ln[1], value=float(y1 - y0))
    return p, ln


def _session(sk):
    assert sk.solve(), sk.status
    s = SketchSession("D1", "T1", None, TOP, sk.to_dict(), name="Sketch 1")
    s.sk.solve()
    return s


def _met(points, radii, sk):
    """The answer of a move, checked against the sketch's constraints without moving anything."""
    got = sk.copy()
    got.points = {k: list(p) for k, p in points.items()}
    for k, r in radii.items():
        got.entities[k]["r"] = r
    got.solve(iters=0)
    return got if got.status["ok"] else None


def _drag(s, body, path, at):
    """Drag along `path` (offsets from the press); each answer meets every constraint. The sketches as answered."""
    s.drag_begin({**body, "at": list(at)})
    out = []
    for dx, dy in path:
        r = s.drag_move({"at": [at[0] + dx, at[1] + dy]})
        got = _met(r["points"], r["radii"], s.sk)
        assert got is not None, (dx, dy)
        out.append(got)
    return out


def _line(dx, dy, n):
    return [(dx * k / n, dy * k / n) for k in range(1, n + 1)]


def _leap(before, after):
    return max(float(np.linalg.norm(after.P(k) - before.P(k))) for k in after.points)


def _tangent_gap(sk, line, arc):
    e, c = sk.entities[line], sk.P(sk.entities[arc]["c"])
    a, d = sk.P(e["p1"]), sk.P(e["p2"]) - sk.P(e["p1"])
    return abs(abs(d[0] * (c - a)[1] - d[1] * (c - a)[0]) / np.linalg.norm(d) - sk.radius(arc))


# ------------------------------------------------------------------ constraints hold
@pytest.mark.parametrize("what", ["end", "side", "arc end"])
def test_a_slot_stays_a_slot(what):
    """Its tangents are stored arc first, and those had no equation: any drag turned it into a bent band."""
    sk = Sketch()
    top, bot, end_a, end_b, centre = OPS.slot(sk, (10, 10), (40, 18), 8.0)
    s = _session(sk)
    e = s.sk.entities
    pid = {"end": e[end_b]["c"], "arc end": e[top]["p1"]}.get(what)
    body, at = ({"point": pid}, s.sk.P(pid)) if pid else ({"entity": top}, (s.sk.P(e[top]["p1"]) + s.sk.P(e[top]["p2"])) / 2)
    for got in _drag(s, body, _line(25, 30, 12), at):
        for ln in (top, bot):
            for arc in (end_a, end_b):
                assert _tangent_gap(got, ln, arc) < 1e-5
    s.drag_end()
    assert s.sk.status["dof"] == 4                       # its two centres, and nothing else


def test_an_arc_ending_on_a_tangent_line_can_be_dragged_either_way_round():
    for order in (0, 1):
        sk = Sketch()
        b, c, d = sk.add_point(40, 0), sk.add_point(40, 20), sk.add_point(0, 20)
        sides = [sk.add_line(ORIGIN, b), sk.add_line(b, c), sk.add_line(d, ORIGIN)]
        for t, ln in zip(("horizontal", "vertical", "vertical"), sides):
            sk.add_constraint(t, ln)
        arc = sk.add_arc(sk.add_point(20, 20), c, d)
        for ln in sides[1:]:
            sk.add_constraint("tangent", *((ln, arc) if order else (arc, ln)))
        s = _session(sk)
        got = _drag(s, {"point": c}, _line(15, 30, 10), (40, 20))[-1]
        assert got.P(c) == pytest.approx([55, 50], abs=1e-3)
        assert got.radius(arc) == pytest.approx(27.5, abs=1e-3)


def test_a_constraint_that_already_failed_does_not_stop_a_drag_elsewhere():
    sk = Sketch()
    p, ln = _box(sk, 0, 0, 40, 20)
    sk.add_constraint("distance", ln[0], value=40.0)
    sk.add_constraint("distance", ln[2], value=55.0)              # they cannot both be met
    sk.solve()
    assert not sk.status["ok"]
    s = SketchSession("D1", "T1", None, TOP, sk.to_dict(), name="Sketch 1")
    s.sk.solve()
    at = s.sk.P(p[2]).copy()
    s.drag_begin({"point": p[2], "at": at.tolist()})
    r = s.drag_move({"at": [at[0], at[1] + 12.0]})
    assert r["points"][p[2]][1] == pytest.approx(at[1] + 12.0, abs=1e-3)


# ------------------------------------------------------------------ what comes along
def _hole(kind):
    sk = Sketch()
    p, ln = _box(sk, 0, 0, 40, 20, sized=True)
    c = sk.add_circle(sk.add_point(12, 26 if kind == "tangent" else 7), 6.0 if kind == "tangent" else 3.0)
    sk.add_constraint("diameter", c, value=12.0 if kind == "tangent" else 6.0)
    centre = sk.entities[c]["c"]
    if kind == "tangent":
        sk.add_constraint("tangent", ln[2], c)
    elif kind == "gap to a side":
        sk.add_constraint("distance", centre, ln[0], value=7.0)
    else:
        sk.add_constraint("vdistance", centre, p[0], value=7.0)
    return sk, p, ln, centre


@pytest.mark.parametrize("kind", ["tangent", "gap to a side", "gap to a corner"])
def test_a_circle_placed_from_the_box_comes_with_it(kind):
    """#77 for more than point_on: the circle is free to slide along the box, and used to be left where it was."""
    sk, p, ln, centre = _hole(kind)
    s = _session(sk)
    was = s.sk.P(centre) - s.sk.P(p[0])
    got = _drag(s, {"entity": ln[0]}, _line(47.0, 5.0, 5), (20, 0))[-1]
    assert got.P(p[0]) == pytest.approx([47.0, 5.0], abs=1e-3)
    assert got.P(centre) - got.P(p[0]) == pytest.approx(was, abs=1e-3)


@pytest.mark.parametrize("kind", ["gap to a side", "gap to a corner"])
def test_dragging_the_hole_does_not_drag_the_box(kind):
    sk, p, _ln, centre = _hole(kind)
    s = _session(sk)
    got = _drag(s, {"point": centre}, _line(9.0, 0.0, 3), (12, 7))[-1]
    assert got.P(centre) == pytest.approx([21, 7], abs=1e-3)
    assert got.P(p[0]) == pytest.approx([0, 0], abs=1e-3)


def test_a_chamfer_keeps_its_size_when_the_corner_it_cuts_is_pulled():
    sk = Sketch()
    p, ln = _box(sk, 0, 0, 40, 20)
    a, b = sk.add_point(37, 0), sk.add_point(40, 3)
    sk.add_line(a, b)
    sk.add_constraint("point_on", a, ln[0])
    sk.add_constraint("point_on", b, ln[1])
    s = _session(sk)
    got = _drag(s, {"point": p[1]}, _line(30, -15, 6), (40, 0))[-1]
    assert got.P(p[1]) == pytest.approx([70, -15], abs=1e-3)
    assert got.P(a) == pytest.approx([67, -15], abs=1e-3)
    assert got.P(b) == pytest.approx([70, -12], abs=1e-3)
    assert got.P(p[3]) == pytest.approx([0, 20], abs=1e-3)        # the far corner stays


def test_a_shape_not_joined_to_the_dragged_one_does_not_move():
    sk = Sketch()
    p, _ = _box(sk, 0, 0, 40, 20)
    q, _ = _box(sk, 60, 0, 70, 10, sized=True)
    s = _session(sk)
    for got in _drag(s, {"point": p[2]}, _line(25, 30, 5), (40, 20)):
        assert [list(got.points[k]) for k in q] == [list(s.sk.points[k]) for k in q]


# ------------------------------------------------------------------ the limits
def _arm():
    sk = Sketch()
    a, b = sk.add_point(20, 0), sk.add_point(35, 12)
    l1, l2 = sk.add_line(ORIGIN, a), sk.add_line(a, b)
    sk.add_constraint("distance", l1, value=20.0)
    sk.add_constraint("distance", l2, value=15.0)
    return sk, a, b


def test_an_arm_that_is_too_short_points_at_the_pointer():
    sk, a, b = _arm()
    s = _session(sk)
    at = s.sk.P(b).copy()
    ring = [(90 * math.cos(t) - at[0], 90 * math.sin(t) - at[1]) for t in np.linspace(0.3, 0.3 + 2 * math.pi, 73)]
    outs = _drag(s, {"point": b}, _line(*ring[0], 10) + ring, at)[10:]
    for (dx, dy), got in zip(ring, outs):
        tip, want = got.P(b), np.array([at[0] + dx, at[1] + dy])
        assert np.linalg.norm(tip) > 34.0                                       # stretched out (35 is all it has)
        assert tip @ want / np.linalg.norm(tip) / np.linalg.norm(want) > 0.98   # towards the pointer
    assert max(_leap(x, y) for x, y in zip(outs, outs[1:])) < 12.0              # the pointer goes 7.9 at a time


def _clip():
    """A 2 mm thick strip on the origin with a circle tangent to it and a loose line tangent to that circle."""
    sk = Sketch()
    p2, p4, p6 = sk.add_point(-2.7, 12.1), sk.add_point(-4.65, 11.65), sk.add_point(-1.95, -0.45)
    a, b, c, d = (sk.add_line(*q) for q in ((ORIGIN, p2), (p2, p4), (p4, p6), (p6, ORIGIN)))
    e = sk.add_line(sk.add_point(0.9, 12.8), sk.add_point(0.75, 0.15))
    circle = sk.add_circle(sk.add_point(-0.6, 9.7), 1.5)
    for q in ((d, c), (a, b), (c, b)):
        sk.add_constraint("perpendicular", *q)
    sk.add_constraint("distance", b, value=2.0)
    sk.add_constraint("diameter", circle, value=3.0)
    sk.add_constraint("tangent", e, circle)
    sk.add_constraint("tangent", a, circle)
    return sk, p6, c


@pytest.mark.parametrize("offset", [(60, 20), (-30, 60), (-50, -40), (20, -60)])
@pytest.mark.parametrize("steps", [3, 30])
def test_pulling_where_the_sketch_cannot_go_does_not_throw_it_apart(offset, steps):
    """This used to answer with points thousands of mm away: the solve found a place that met the constraints, anywhere."""
    sk, p6, side = _clip()
    for body in ({"point": p6}, {"entity": side}):
        s = _session(sk.copy())
        e = s.sk.entities[side]
        at = s.sk.P(p6) if "point" in body else (s.sk.P(e["p1"]) + s.sk.P(e["p2"])) / 2
        for got in _drag(s, body, _line(*offset, steps), at):
            assert max(float(np.linalg.norm(got.P(k))) for k in got.points) < 150.0


def test_a_circle_whose_size_the_rest_decides_moves_by_its_rim():
    sk = Sketch()
    a, b = sk.add_line(sk.add_point(0, 0), sk.add_point(60, 0)), sk.add_line(sk.add_point(0, 20), sk.add_point(60, 20))
    for ln, y in ((a, 0), (b, 20)):
        sk.add_constraint("fix", sk.entities[ln]["p1"], value=[0.0, y])
        sk.add_constraint("fix", sk.entities[ln]["p2"], value=[60.0, y])
    c = sk.add_circle(sk.add_point(20, 10), 10.0)
    sk.add_constraint("tangent", a, c)
    sk.add_constraint("tangent", b, c)
    s = _session(sk)
    got = _drag(s, {"entity": c}, _line(18, 3, 4), (30, 10))[-1]
    assert got.P(sk.entities[c]["c"]) == pytest.approx([38, 10], abs=1e-3)
    assert got.radius(c) == pytest.approx(10.0, abs=1e-6)


# ------------------------------------------------------------------ smooth, and back again
def _profile():
    """A loose six-sided outline with a hole, the way a hand-drawn sketch looks half way through."""
    sk = Sketch()
    p = [sk.add_point(x, y) for x, y in ((5, 5), (35, 7), (37, 20), (25, 27), (23, 40), (7, 38))]
    ln = [sk.add_line(p[i], p[(i + 1) % 6]) for i in range(6)]
    sk.add_constraint("horizontal", ln[4])
    sk.add_constraint("perpendicular", ln[0], ln[1])
    sk.add_constraint("parallel", ln[5], ln[3])
    sk.add_constraint("equal", ln[1], ln[3])
    hole = sk.add_point(20, 20)
    sk.add_circle(hole, 4.0)
    sk.add_constraint("distance", hole, ln[0], value=9.0)
    return sk, p


@pytest.mark.parametrize("k", range(6))
def test_a_loose_outline_follows_smoothly_and_comes_back(k):
    sk, p = _profile()
    s = _session(sk)
    start = s.sk.copy()
    at = s.sk.P(p[k]).copy()
    path = [(6 * math.cos(t) - 6, 6 * math.sin(t)) for t in np.linspace(0, 2 * math.pi, 31)[1:]]
    before = start
    for (dx, dy), got in zip(path, _drag(s, {"point": p[k]}, path, at)):
        assert got.P(p[k]) == pytest.approx([at[0] + dx, at[1] + dy], abs=2e-3)
        assert _leap(before, got) < 6.0                    # the pointer goes 1.25 at a time
        before = got
    assert _leap(start, before) < 0.05


def test_the_answer_says_how_the_sketch_goes_on():
    """`follow` is what the client draws until the next answer: it has to agree with that answer."""
    sk, a, b = _arm()
    s = _session(sk)
    at = s.sk.P(b).copy()
    r = {"at": at.tolist(), "points": {k: list(p) for k, p in s.sk.points.items()},
         **s.drag_begin({"point": b, "at": at.tolist()})}
    for dx, dy in ((-0.3, 0.0), (-0.5, 0.2), (-0.8, 0.4)):
        to = [at[0] + dx, at[1] + dy]
        mx, my = to[0] - r["at"][0], to[1] - r["at"][1]
        guess = {k: [p[0] + f[0] * mx + f[2] * my, p[1] + f[1] * mx + f[3] * my]
                 for k, p in r["points"].items() for f in [r["follow"]["points"].get(k, [0, 0, 0, 0])]}
        r = s.drag_move({"at": to})
        assert guess[b] == pytest.approx(r["points"][b], abs=1e-3)
        assert guess[a] == pytest.approx(r["points"][a], abs=0.05)


def test_a_radius_that_follows_is_in_the_answer():
    sk = Sketch()
    c = sk.add_circle(sk.add_point(20, 20), 5.0)
    s = _session(sk)
    s.drag_begin({"entity": c, "at": [25, 20]})
    r = s.drag_move({"at": [27, 20]})
    assert r["radii"][c] == pytest.approx(7.0) and r["at"] == [27, 20]
    assert r["follow"]["radii"][c] == pytest.approx([1.0, 0.0], abs=1e-6)


def test_letting_go_moves_nothing():
    sk, p = _profile()
    s = _session(sk)
    last = _drag(s, {"point": p[2]}, _line(15, 9, 7), s.sk.P(p[2]).copy())[-1]
    s.drag_end()
    kept = s.sk.copy()
    assert _leap(last, kept) < 1e-9
    assert s.sk.solve() and _leap(kept, s.sk) < 1e-6
    assert s.sk.status["dof"] == 10


# ------------------------------------------------------------------ the desktop
def test_desktop_a_point_that_cannot_follow_does_not_jump_back():
    from test_sketch_inference import VP, _Ev, _sketcher
    sk, a, b = _arm()
    assert sk.solve()
    s = _sketcher(sk)
    x, y = s.scr(VP, sk.P(b))
    s.mouse_press(VP, x, y, _Ev())
    assert s._drag and s._drag["id"] == b
    seen = []
    for k in range(1, 21):                                  # 10 px a mm in the stub: 40 mm out, along y
        s.mouse_drag(VP, x, y - 20 * k, _Ev())
        seen.append(s.sk.copy())
    s.mouse_release(VP, x, y - 400, _Ev(), True)
    ys = [abs(float(q.P(b)[1])) for q in seen]
    assert all(v >= u - 1e-6 for u, v in zip(ys, ys[1:]))   # it never goes back towards the start
    assert np.linalg.norm(s.sk.P(b)) > 34.0
    assert s.sk.status["ok"]
