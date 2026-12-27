"""F39: the kind of a sketch dimension can be chosen (sketch_ops.dim_spec's `kind`, dim_kinds; SketchSession.dimension
and the `sketch.dimension` message's "kind"). With no kind everything is as before: the desktop's Dimension tool calls
dim_spec without one. tests/dimension_kinds_cases.json pins the server and the browser client's copy of the inference
(web/src/sketch/dimension.ts, read by web/src/sketch/dimensionKinds.test.tsx) to the same answers. Each test builds what
it needs, so each passes alone."""
import itertools
import json
import math
import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import aiohttp  # noqa: E402
import numpy as np  # noqa: E402
import pytest  # noqa: E402

from freeshape import sketch_ops as OPS  # noqa: E402
from freeshape.sketch import Sketch  # noqa: E402
from freeshape.sketch_session import SketchError, SketchSession  # noqa: E402
from test_sketch_session import TOP, _ask, _connect, _open_doc, _run, root  # noqa: E402,F401

with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "dimension_kinds_cases.json")) as _fh:
    CASES = json.load(_fh)


def _case_id(c):
    return f"{c['a']}-{c['b']}-{c['kind'] or 'given'}-{'x'.join(str(v) for v in c['pos']) if c['pos'] else 'nopos'}"


# ---------------------------------------------------------------------- sketch_ops.dim_spec, dim_kinds


@pytest.mark.parametrize("case", CASES["cases"], ids=_case_id)
def test_the_shared_cases_give_the_kinds_refs_and_value_the_client_expects_too(case):
    sk = Sketch.from_dict(CASES["sketch"])
    assert OPS.dim_kinds(sk, case["a"], case["b"]) == case["kinds"]
    got = OPS.dim_spec(sk, case["a"], case["b"], case["pos"], kind=case["kind"])
    want = case["spec"]
    if want is None:
        assert got is None
        return
    assert got[0] == want["type"] and got[1] == want["refs"]
    assert float(got[2]) == pytest.approx(want["value"], abs=1e-6)


def test_the_cases_cover_every_combination_of_picks_and_every_kind_each_can_take():
    sk = Sketch.from_dict(CASES["sketch"])
    forced = {(tuple(c["kinds"]), c["kind"]) for c in CASES["cases"] if c["spec"] is not None and c["kind"]}
    assert forced >= {(("distance", "hdistance", "vdistance"), "distance"), (("distance", "hdistance", "vdistance"), "hdistance"),
                      (("distance", "hdistance", "vdistance"), "vdistance"), (("angle", "distance"), "angle"),
                      (("angle", "distance"), "distance"), (("distance",), "distance"), (("diameter",), "diameter")}
    refused = [c for c in CASES["cases"] if c["kind"] and c["spec"] is None]
    assert {tuple(c["kinds"]) for c in refused} >= {("distance", "hdistance", "vdistance"), ("angle", "distance"),
                                                     ("distance",), ("diameter",)}
    # a forced kind is always one of dim_kinds, and every one of dim_kinds can be forced
    for c in CASES["cases"]:
        for k in c["kinds"]:
            assert OPS.dim_spec(sk, c["a"], c["b"], c["pos"], kind=k)[0] == k


def _dim_spec_before(sk, a, b, pos):
    """sketch_ops.dim_spec as it was before F39 (at 3b08647), word for word: what the desktop's Dimension tool made."""
    def etype(i):
        if i in sk.points:
            return "point"
        if i in sk.entities:
            t = sk.entities[i]["type"]
            return "point" if t == "point" else t
        return None

    def as_point(i):
        if i in sk.entities and sk.entities[i]["type"] == "point":
            return sk.entities[i]["p"]
        return i

    ta = etype(a)
    tb = etype(b) if b else None
    ctype, refs, val = None, None, None
    if b is None:
        if ta == "line":
            ctype, refs = "distance", [a]
            e = sk.entities[a]
            val = float(np.linalg.norm(sk.P(e["p2"]) - sk.P(e["p1"])))
        elif ta == "circle":
            ctype, refs, val = "diameter", [a], 2 * sk.radius(a)
        elif ta == "arc":
            ctype, refs, val = "radius", [a], sk.radius(a)
        elif ta == "ellipse":           # half its width; the length is set with its dashed axis line
            ctype, refs, val = "radius", [a], sk.radius(a)
        else:
            return None
    else:
        def ptof(i, t):
            if t == "point":
                return as_point(i)
            if t in ("circle", "arc", "ellipse"):
                return sk.entities[i]["c"]
            if t == "text":
                return sk.entities[i]["p"]          # where the text starts
            return None
        if ta == "line" and tb == "line":
            e1, e2 = sk.entities[a], sk.entities[b]
            d1 = sk.P(e1["p2"]) - sk.P(e1["p1"])
            d2 = sk.P(e2["p2"]) - sk.P(e2["p1"])
            cr = abs(OPS._cross2(d1 / np.linalg.norm(d1), d2 / np.linalg.norm(d2)))
            if cr < 1e-3:
                ctype, refs = "distance", [e2["p1"], a]
                val = OPS._pt_line_dist(sk.P(e2["p1"]), sk.P(e1["p1"]), sk.P(e1["p2"]))
            else:
                ctype, refs = "angle", [a, b]
                dt = (d1 @ d2) / (np.linalg.norm(d1) * np.linalg.norm(d2))
                val = math.degrees(math.atan2(cr, dt))
        elif "line" in (ta, tb):
            line, other, to = (a, b, tb) if ta == "line" else (b, a, ta)
            p = ptof(other, to)
            if p is None:
                return None
            e = sk.entities[line]
            ctype, refs = "distance", [p, line]
            val = OPS._pt_line_dist(sk.P(p), sk.P(e["p1"]), sk.P(e["p2"]))
        else:
            pa, pb = ptof(a, ta), ptof(b, tb)
            if pa is None or pb is None:
                return None
            A, B = sk.P(pa), sk.P(pb)
            lo, hi = np.minimum(A, B), np.maximum(A, B)
            ctype = "distance"
            if pos is not None and abs(A[0] - B[0]) > 1e-6 and abs(A[1] - B[1]) > 1e-6:
                if lo[0] <= pos[0] <= hi[0] and not (lo[1] <= pos[1] <= hi[1]):
                    ctype = "hdistance"
                elif lo[1] <= pos[1] <= hi[1] and not (lo[0] <= pos[0] <= hi[0]):
                    ctype = "vdistance"
            refs = [pa, pb]
            val = {"distance": np.linalg.norm(A - B), "hdistance": abs(A[0] - B[0]),
                   "vdistance": abs(A[1] - B[1])}[ctype]
    if ctype is None:
        return None
    return ctype, refs, val


def test_with_no_kind_every_pair_of_items_takes_what_it_took_before():
    sk = Sketch.from_dict(CASES["sketch"])
    ids = list(sk.points) + list(sk.entities)
    spots = [None, [90, 24], [30, 70], [90, 70], [27, 50], [20, 20], [-5, 44], [70, 44], [12.5, 33]]
    seen = set()
    for a, b in itertools.chain(((i, None) for i in ids), itertools.permutations(ids, 2)):
        for pos in spots:
            want = _dim_spec_before(sk, a, b, pos)
            got = OPS.dim_spec(sk, a, b, pos)
            if "e12" in (a, b) and {a, b} & {"e5", "e10"}:
                # FS-78: two circles or arcs about one centre used to take the distance of their centres, always 0;
                # they take the gap between them now
                assert want[0] == "distance" and want[2] == 0 and got == ("offset", [a if b == "e12" else b, "e12"], 6.0)
                continue
            if want is None:
                assert got is None, (a, b, pos)
                continue
            assert got is not None and got[0] == want[0] and got[1] == want[1], (a, b, pos, got, want)
            assert type(got[2]) is type(want[2]) and (got[2] == want[2] or (math.isnan(got[2]) and math.isnan(want[2])))
            seen.add(want[0])
    assert seen == {"distance", "hdistance", "vdistance", "radius", "diameter", "angle"}


def test_the_distance_of_two_lines_that_are_not_parallel_is_from_the_far_end_of_the_second_to_the_first():
    sk = Sketch()
    a1, a2, b1, b2 = sk.add_point(0, 0), sk.add_point(100, 0), sk.add_point(10, 20), sk.add_point(90, 25.2)
    la, lb = sk.add_line(a1, a2), sk.add_line(b1, b2)
    kind, refs, val = OPS.dim_spec(sk, la, lb, None)                   # 3.7 degrees from parallel: an angle, as before
    assert kind == "angle" and refs == [la, lb] and val == pytest.approx(math.degrees(math.atan2(5.2, 80)))
    assert val == pytest.approx(3.719, abs=1e-3)
    assert OPS.dim_kinds(sk, la, lb) == ["angle", "distance"]
    assert OPS.dim_spec(sk, la, lb, None, kind="distance") == ("distance", [b2, la], pytest.approx(25.2))
    # picked the other way round, the point is the far end of what is now the second line
    kind, refs, val = OPS.dim_spec(sk, lb, la, None, kind="distance")
    assert kind == "distance" and refs == [a2, lb]
    assert val == pytest.approx(OPS._pt_line_dist(sk.P(a2), sk.P(b1), sk.P(b2))) and val > OPS._pt_line_dist(sk.P(a1), sk.P(b1), sk.P(b2))
    # the label's place never changes it, and a kind the lines cannot take gives nothing
    assert OPS.dim_spec(sk, la, lb, [50, 60], kind="distance")[1] == [b2, la]
    for bad in ("hdistance", "vdistance", "radius", "diameter", "offset", "nope"):
        assert OPS.dim_spec(sk, la, lb, None, kind=bad) is None


# ---------------------------------------------------------------------- SketchSession.dimension


def _new():
    return SketchSession("D1", "T1", None, TOP, None, name="Sketch 1")


def _line(s, a, b):
    got = s.add({"shape": "line", "picks": [list(a), list(b)]})
    e = s.sk.entities[got["entities"][0]]
    return got["entities"][0], e["p1"], e["p2"]


def _two_lines(s):
    """A fixed horizontal line and a free one 3.7 degrees off it."""
    la, a1, a2 = _line(s, (0, 0), (100, 0))
    lb, b1, b2 = _line(s, (10, 20), (90, 25.2))
    for p in (a1, a2):
        s.sk.add_constraint("fix", p, value=list(s.sk.P(p)))
    s.sk.solve()
    return la, lb, b1, b2


def test_the_step_makes_a_distance_between_two_lines_that_are_not_parallel_when_asked_and_adds_nothing_else():
    s = _new()
    la, lb, b1, b2 = _two_lines(s)
    before = [c["type"] for c in s.sk.constraints]
    made = s.dimension({"picks": [la, lb], "pos": [50, 40], "kind": "distance"})
    assert made["type"] == "distance" and made["value"] == pytest.approx(25.2)
    c = s.sk.constraints[-1]
    assert c["id"] == made["constraint"] and c["type"] == "distance" and c["refs"] == [b2, la]
    assert [k["type"] for k in s.sk.constraints] == before + ["distance"]          # no parallel constraint with it
    assert s.sk.P(b1) == pytest.approx([10, 20], abs=1e-6) and s.sk.P(b2) == pytest.approx([90, 25.2], abs=1e-6)
    assert len(s.undo_stack) == 3                                                   # two lines and the dimension


def test_the_step_takes_a_value_with_the_kind_and_the_geometry_follows():
    s = _new()
    la, lb, b1, b2 = _two_lines(s)
    made = s.dimension({"picks": [la, lb], "kind": "distance", "value": "2*15"})
    assert made["type"] == "distance" and made["value"] == pytest.approx(30.0)
    assert abs(float(s.sk.P(b2)[1])) == pytest.approx(30.0, abs=1e-6)               # la is the u axis: |v| of the far end
    u, v = s.sk.P(b2) - s.sk.P(b1), np.array([1.0, 0.0])
    assert abs(float(u[0] * v[1] - u[1] * v[0])) > 1e-3                               # still not parallel to la


def test_the_step_takes_each_kind_the_picks_can_take_and_says_which_when_they_cannot():
    s = _new()
    la, lb, b1, b2 = _two_lines(s)
    assert s.dimension({"picks": [la, lb], "kind": "angle"})["type"] == "angle"     # naming what the picks give is fine
    state = (s.sk.to_dict(), list(s.undo_stack))
    for picks, kind, takes in (([la, lb], "hdistance", "angle or distance"), ([la, lb], "radius", "angle or distance"),
                               ([b1, la], "hdistance", "distance, not hdistance"), ([la], "angle", "distance, not angle"),
                               ([b1, b2], "angle", "distance or hdistance or vdistance")):
        with pytest.raises(SketchError, match="dimension.kind: these items take") as err:
            s.dimension({"picks": picks, "kind": kind})
        assert takes in str(err.value)
        assert (s.sk.to_dict(), list(s.undo_stack)) == state
    with pytest.raises(SketchError, match="dimension.kind: must be one of"):
        s.dimension({"picks": [la, lb], "kind": "perpendicular"})
    for kind, want in (("hdistance", 80.0), ("vdistance", 5.2), ("distance", math.hypot(80, 5.2))):
        t = _new()
        _, lb2, c1, c2 = _two_lines(t)
        made = t.dimension({"picks": [c1, c2], "pos": [50, 60], "kind": kind})     # the label is above: a kind wins over its place
        assert made["type"] == kind and made["value"] == pytest.approx(want)
    assert s.dimension({"picks": [b1, la], "kind": "distance"})["type"] == "distance"


def test_with_no_kind_the_step_still_makes_the_angle():
    s = _new()
    la, lb, b1, b2 = _two_lines(s)
    made = s.dimension({"picks": [la, lb], "pos": [50, 40]})
    assert made["type"] == "angle" and made["value"] == pytest.approx(math.degrees(math.atan2(5.2, 80)))


# ---------------------------------------------------------------------- FS-78: the gap between two concentric circles


def _three_circles(s):
    """The sketch of the report: a circle of diameter 5, a free one of radius 15 and a construction one of radius 20,
    all about one fixed centre."""
    small = s.add({"shape": "circle", "picks": [[0, 0]], "radius": 2.5})["entities"][0]
    c = s.sk.entities[small]["c"]
    mid = s.sk.add_circle(c, 15.0)
    big = s.sk.add_circle(c, 20.0, True)
    s.sk.add_constraint("fix", c, value=[0.0, 0.0])
    s.sk.add_constraint("diameter", small, value=5.0)
    s.sk.add_constraint("radius", big, value=20.0)
    s.sk.solve()
    return small, mid, big


def test_two_circles_about_one_centre_take_the_gap_between_them_and_it_drives_the_free_one():
    s = _new()
    small, mid, big = _three_circles(s)
    assert OPS.dim_kinds(s.sk, mid, big) == ["offset"] and OPS.dim_kinds(s.sk, big, mid) == ["offset"]
    made = s.dimension({"picks": [mid, big], "pos": [12, 12]})
    assert made["type"] == "offset" and made["value"] == pytest.approx(5.0)
    c = s.sk.constraints[-1]
    assert c["id"] == made["constraint"] and c["type"] == "offset" and c["refs"] == [big, mid]
    assert "signs" not in c                                    # the larger is first: the solver's sign is +1 without them
    assert s.sk.status["ok"] and s.sk.status["dof"] == 0
    got = s.dimension_set({"constraint": c["id"], "value": 8})
    assert got["value"] == pytest.approx(8.0)
    assert s.sk.radius(mid) == pytest.approx(12.0, abs=1e-6) and s.sk.radius(big) == pytest.approx(20.0, abs=1e-6)
    # it is stored as the Offset tool's dimension is, so a sketch saved with it opens and solves the same
    back = Sketch.from_dict(json.loads(json.dumps(s.sk.to_dict())))
    back.entities[mid]["r"] = 3.0
    back.solve()
    assert back.status["ok"] and back.radius(mid) == pytest.approx(12.0, abs=1e-6)
    s.undo()
    s.undo()
    assert [k["type"] for k in s.sk.constraints] == ["fix", "diameter", "radius"]


def test_the_gap_takes_a_value_when_made_and_the_smaller_circle_can_be_the_one_that_moves():
    s = _new()
    small, mid, big = _three_circles(s)
    made = s.dimension({"picks": [small, mid], "kind": "offset", "value": "2*3"})
    assert made["type"] == "offset" and made["value"] == pytest.approx(6.0)
    assert s.sk.constraints[-1]["refs"] == [mid, small]
    assert s.sk.radius(mid) == pytest.approx(8.5, abs=1e-6) and s.sk.radius(small) == pytest.approx(2.5, abs=1e-6)


def test_a_gap_that_the_other_dimensions_already_fix_is_refused_and_an_offset_of_other_items_is_not_made_here():
    s = _new()
    small, mid, big = _three_circles(s)
    state = (s.sk.to_dict(), list(s.undo_stack))
    with pytest.raises(SketchError, match="over-define"):
        s.dimension({"picks": [small, big]})                   # both radii are set already
    assert (s.sk.to_dict(), list(s.undo_stack)) == state
    la = s.add({"shape": "line", "picks": [[30, 0], [60, 0]]})["entities"][0]
    lb = s.add({"shape": "line", "picks": [[30, 10], [60, 10]]})["entities"][0]
    with pytest.raises(SketchError, match="dimension.kind: an offset dimension is the gap between two circles or arcs"):
        s.dimension({"picks": [la, lb], "kind": "offset"})
    # circles that do not share a centre still measure centre to centre
    other = s.add({"shape": "circle", "picks": [[40, 30]], "radius": 5})["entities"][0]
    assert OPS.dim_kinds(s.sk, mid, other) == ["distance", "hdistance", "vdistance"]


# ---------------------------------------------------------------------- over the socket


def test_sketch_dimension_with_a_kind_over_the_socket_makes_that_dimension_or_an_error_naming_kind(root):
    r = root()
    _open_doc(r)

    async def go():
        async with aiohttp.ClientSession() as http:
            ws = await _connect(http, r)
            op = await _ask(ws, {"type": "sketch.open", "document": r.doc, "tab": "T1", "plane": TOP})
            assert op["type"] == "sketch.opened"
            one = await _ask(ws, {"type": "sketch.add", "shape": "line", "picks": [[1000, 1000], [1100, 1000]]})
            la = one["made"]["entities"][0]
            two = await _ask(ws, {"type": "sketch.add", "shape": "line", "picks": [[1010, 1020], [1090, 1025.2]]})
            lb = two["made"]["entities"][0]
            far = two["sketch"]["entities"][lb]["p2"]
            for p in (one["sketch"]["entities"][la]["p1"], one["sketch"]["entities"][la]["p2"]):
                fix = await _ask(ws, {"type": "sketch.constrain", "tool": "fix", "picks": [p]})
                assert fix["accepted"] is True
            before = await _ask(ws, {"type": "sketch.state"})
            bad = await _ask(ws, {"type": "sketch.dimension", "picks": [la, lb], "kind": "hdistance"})
            assert bad["type"] == "error" and bad["for"] == "sketch.dimension"
            assert bad["message"] == "dimension.kind: these items take angle or distance, not hdistance"
            same = await _ask(ws, {"type": "sketch.state"})
            assert same["sketch"] == before["sketch"] and same["can_undo"] == before["can_undo"]
            dim = await _ask(ws, {"type": "sketch.dimension", "picks": [la, lb], "pos": [1050, 1040], "kind": "distance"})
            assert dim["type"] == "sketch.changed", dim
            assert dim["made"]["type"] == "distance" and dim["made"]["value"] == pytest.approx(25.2)
            made = next(c for c in dim["sketch"]["constraints"] if c["id"] == dim["made"]["constraint"])
            assert made["type"] == "distance" and made["refs"] == [far, la] and made["value"] == pytest.approx(25.2)
            assert [c["type"] for c in dim["sketch"]["constraints"]] == [c["type"] for c in before["sketch"]["constraints"]] + ["distance"]
            setv = await _ask(ws, {"type": "sketch.dimension.set", "constraint": made["id"], "value": 40})
            assert setv["type"] == "sketch.changed"
            assert setv["sketch"]["points"][far][1] == pytest.approx(1040.0, abs=1e-5)
            # with no kind the same picks give the angle, as before
            ang = await _ask(ws, {"type": "sketch.dimension", "picks": [la, lb]})
            assert ang["type"] == "sketch.changed" and ang["made"]["type"] == "angle"
            gone = await _ask(ws, {"type": "sketch.cancel"})
            assert gone["type"] != "error", gone
            await ws.close()
    _run(go(), 300)
