"""A fillet whose two rounds use up the whole face between them (FS-78): rounds of radius r on the two long edges
of a face 2r wide leave a half-cylinder end. OpenCascade's fillet stops building when the strip left between the
rounds reaches zero width, so `kernel._fillet_full_round` builds that case. Volumes are checked against the
analytic answer; names against docs/reference/element-naming.md (I1.8)."""
import math
import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import numpy as np  # noqa: E402
import pytest  # noqa: E402
from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeFace, BRepBuilderAPI_MakePolygon  # noqa: E402
from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox, BRepPrimAPI_MakePrism  # noqa: E402
from OCP.gp import gp_Pnt, gp_Vec  # noqa: E402

from freeshape import features as F  # noqa: E402
from freeshape import kernel as K  # noqa: E402
from freeshape import naming as N  # noqa: E402
from freeshape.document import Document  # noqa: E402

from conftest import add, edge_refs, only_part, rect_lines, region_refs, sketch_feature, try_add  # noqa: E402

TOO_LARGE = "Fillet radius too large for these edges (the rounds would overlap or not fit)"
PLANE, CYLINDER = int(K.GeomAbs_Plane), int(K.GeomAbs_Cylinder)


# ------------------------------------------------------------------------------------------ builders

def box(corner, dx, dy, dz):
    return BRepPrimAPI_MakeBox(gp_Pnt(*corner), dx, dy, dz).Shape()


def prism(section, vec):
    mk = BRepBuilderAPI_MakePolygon()
    for p in section:
        mk.Add(gp_Pnt(*p))
    mk.Close()
    return BRepPrimAPI_MakePrism(BRepBuilderAPI_MakeFace(mk.Wire()).Face(), gp_Vec(*vec)).Shape()


def ends(e):
    return (np.array(K._vertex_xyz(K.TopExp.FirstVertex_s(e))), np.array(K._vertex_xyz(K.TopExp.LastVertex_s(e))))


def along_x(shape, z, ys):
    """The straight edges of `shape` that run along x at height `z` and at one of the `ys`."""
    out = []
    for e in K.edges(shape):
        a, b = ends(e)
        if abs(a[2] - z) < 1e-6 and abs(b[2] - z) < 1e-6 and abs(a[1] - b[1]) < 1e-6 and abs(a[0] - b[0]) > 1e-6 \
                and any(abs(a[1] - y) < 1e-6 for y in ys):
            out.append(e)
    return out


def corner_sliver(r, lean=0.0):
    """Area between a corner and its round of radius r, for faces that meet at 90 degrees + `lean` inside."""
    inside = math.pi / 2 + lean
    return r * r / math.tan(inside / 2) - r * r * (math.pi - inside) / 2


def kinds(shape):
    out = {}
    for f in K.faces(shape):
        t = K.face_info(f)["type"]
        out[t] = out.get(t, 0) + 1
    return out


def rounds_of(shape, r):
    return [f for f in K.faces(shape) if K.face_info(f)["type"] == CYLINDER and abs(K.face_info(f)["r"] - r) < 1e-6]


def assert_full_round(shape, r, pairs=1):
    """Each pair of rounds lies on one cylinder of radius r and meets every flat neighbour tangentially."""
    assert K.is_valid(shape) and len(K.solids(shape)) == 1
    rounds = rounds_of(shape, r)
    assert len(rounds) == 2 * pairs
    axes = []
    for f in rounds:
        info = K.face_info(f)
        d, p = np.array(info["axis"]), np.array(info["axis_p"])
        if not any(np.linalg.norm(np.cross(d, d2)) < 1e-7 and np.linalg.norm(np.cross(p - p2, d2)) < 1e-6
                   for d2, p2 in axes):
            axes.append((d, p))
        tangent = 0
        for e in K.edges(f):
            if K.edge_info(e)["type"] != int(K.GeomAbs_Line):
                continue
            other = [g for g in K.edge_faces(shape, e) if not g.IsSame(f)]
            assert len(other) == 1
            o = K.face_info(K._as_face(other[0]))
            mid = np.array(K.edge_info(e)["c"]) - p
            radial = mid - float(mid @ d) * d
            assert abs(np.linalg.norm(radial) - r) < 1e-6
            if o["type"] == PLANE:                      # the round leaves the flat face along its own normal
                assert float(radial @ np.array(o["n"])) / r > 1 - 1e-9
            else:                                       # the other round of the pair: same cylinder
                assert o["type"] == CYLINDER and abs(o["r"] - r) < 1e-6
            tangent += 1
        assert tangent == 2                             # one edge with its side face, one with the other round
    assert len(axes) == pairs
    return rounds


SLAB = dict(dx=10.0, dy=15.0, dz=30.0)


def slab():
    return box((0, 0, 0), **SLAB)


def slab_top_edges(shape):
    return along_x(shape, 30, (0, 15))


# ------------------------------------------------------------------------------------------ the plain end

def test_two_rounds_on_a_face_twice_the_radius_wide_make_a_half_cylinder_end():
    s = slab()
    out = K.fillet(s, slab_top_edges(s), 7.5)
    assert abs(K.volume(out) - (4500 - 2 * corner_sliver(7.5) * 10)) < 1e-6
    assert kinds(out) == {PLANE: 5, CYLINDER: 2}        # the top face is gone
    assert not [f for f in K.faces(out) if K.face_info(f).get("n", [0, 0, 0])[2] > 1 - 1e-6]
    for f in assert_full_round(out, 7.5):
        info = K.face_info(f)
        assert abs(info["axis_p"][1] - 7.5) < 1e-6 and abs(info["axis_p"][2] - 22.5) < 1e-6
        assert abs(info["area"] - math.pi * 7.5 / 2 * 10) < 1e-6


@pytest.mark.parametrize("off", [0.0, 1e-9, 5e-7])
def test_a_width_that_is_twice_the_radius_within_tolerance_is_a_full_round(off):
    # float noise above 15 / 2 must not turn the full round into "too large"
    s = slab()
    out = K.fillet(s, slab_top_edges(s), 7.5 + off)
    assert kinds(out) == {PLANE: 5, CYLINDER: 2}
    assert abs(K.volume(out) - (4500 - 2 * corner_sliver(7.5) * 10)) < 1e-6
    assert_full_round(out, 7.5)


@pytest.mark.parametrize("off", [-1e-7, -4e-7, -1e-5])
def test_a_radius_the_ordinary_fillet_builds_is_still_built_by_it(off, monkeypatch):
    # OpenCascade builds these with a hairline strip between the rounds, as it did before the full round existed
    def never(*a, **k):
        raise AssertionError("the full round was tried although the ordinary fillet builds")
    monkeypatch.setattr(K, "_fillet_full_round", never)
    s = slab()
    out = K.fillet(s, slab_top_edges(s), 7.5 + off)
    assert K.is_valid(out) and kinds(out) == {PLANE: 6, CYLINDER: 2}


@pytest.mark.parametrize("r", [7.0, 7.4, 7.49])
def test_a_radius_just_under_half_the_width_still_leaves_its_flat_strip(r):
    s = slab()
    assert K._fillet_full_round(s, slab_top_edges(s), r) is None       # the ordinary fillet's job, as before
    out = K.fillet(s, slab_top_edges(s), r)
    assert K.is_valid(out) and kinds(out) == {PLANE: 6, CYLINDER: 2}
    top = [f for f in K.faces(out) if K.face_info(f).get("n", [0, 0, 0])[2] > 1 - 1e-6]
    assert len(top) == 1 and abs(K.face_info(top[0])["area"] - (15 - 2 * r) * 10) < 1e-6
    assert abs(K.volume(out) - (4500 - 2 * corner_sliver(r) * 10)) < 1e-4


@pytest.mark.parametrize("r", [7.51, 7.6, 9.0])
def test_a_radius_over_half_the_width_still_fails_with_the_same_message(r):
    s = slab()
    with pytest.raises(K.KernelError) as err:
        K.fillet(s, slab_top_edges(s), r)
    # 7.5 is the largest that works: the full round, which OpenCascade's own search stops short of
    assert str(err.value).startswith(TOO_LARGE + " — the largest that works here is about 7.5 mm"), str(err.value)


# ------------------------------------------------------------------------------------------ cost

def pocket_plate():
    """A plate with 16 square pockets and the 68 edges of its top face: an ordinary fillet with many edges on
    one face, none of them a full round."""
    plate = box((0, 0, 0), 100, 100, 10)
    for i in range(4):
        for j in range(4):
            plate = K.cut(plate, box((10 + i * 22, 10 + j * 22, 5), 12, 12, 10))
    top = [e for e in K.edges(plate) if abs(ends(e)[0][2] - 10) < 1e-9 and abs(ends(e)[1][2] - 10) < 1e-9]
    assert len(top) == 68
    return plate, top


def counting_pairs(monkeypatch):
    calls = []
    real = K._full_round_pair

    def counted(*a, **k):
        calls.append(1)
        return real(*a, **k)
    monkeypatch.setattr(K, "_full_round_pair", counted)
    return calls


def test_an_ordinary_fillet_that_builds_never_tries_the_full_round(monkeypatch):
    plate, top = pocket_plate()
    calls = counting_pairs(monkeypatch)
    out = K.fillet(plate, top, 1.0)
    assert K.is_valid(out) and not calls


def test_the_attempt_looks_at_one_pair_per_candidate_face_not_at_every_pair_of_edges(monkeypatch):
    plate, top = pocket_plate()
    calls = counting_pairs(monkeypatch)
    assert K._fillet_full_round(plate, top, 1.0) is None        # 68 edges, 2278 pairs of them, no strip
    assert not calls
    s = slab()
    assert K._fillet_full_round(s, slab_top_edges(s), 7.5) is not None
    assert len(calls) == 1
    del calls[:]
    assert K._fillet_full_round(s, slab_top_edges(s), 3.0) is None       # the one candidate, refused on its width
    assert len(calls) == 1
    del calls[:]
    every = [e for e in K.edges(s)]                             # all 12 edges of a box: no face has just two
    assert K._fillet_full_round(s, every, 7.5) is None and not calls


def test_with_history_each_round_is_generated_from_its_edge_and_the_flat_face_is_removed():
    s = slab()
    es = slab_top_edges(s)
    out, hist = K.fillet(s, es, 7.5, with_history=True)
    rounds = rounds_of(out, 7.5)
    made = []
    for e in es:
        gen = list(hist.Generated(e))
        assert len(gen) == 1 and any(gen[0].IsSame(f) for f in rounds)
        assert not any(gen[0].IsSame(m) for m in made)
        made.append(gen[0])
    top = next(f for f in K.faces(s) if K.face_info(f)["n"][2] > 1 - 1e-6)
    assert hist.IsRemoved(top)
    for f in K.faces(s):                                # every other face lives on as exactly one face
        if not f.IsSame(top):
            images = list(hist.Modified(f)) or [f]
            assert len(images) == 1 and any(images[0].IsSame(g) for g in K.faces(out))


# ------------------------------------------------------------------------------------------ other shapes

def test_a_post_on_a_plate_gets_its_half_cylinder_end():
    # the reported part: the edges are 10 long on a part 100 across
    post = K.fuse(box((-30, -30, -5), 100, 100, 5), slab())
    out = K.fillet(post, slab_top_edges(post), 7.5)
    assert abs(K.volume(out) - (K.volume(post) - 2 * corner_sliver(7.5) * 10)) < 1e-6
    assert len(K.faces(out)) == len(K.faces(post)) + 1 and kinds(out)[CYLINDER] == 2
    assert_full_round(out, 7.5)


def test_a_rib_that_runs_into_a_wall_stops_its_rounds_on_the_wall():
    rib = K.fuse(K.fuse(box((-10, -30, -5), 70, 80, 5), box((0, 0, 0), 40, 15, 20)), box((40, -30, 0), 20, 80, 50))
    es = along_x(rib, 20, (0, 15))
    assert len(es) == 2
    out = K.fillet(rib, es, 7.5)
    assert abs(K.volume(out) - (K.volume(rib) - 2 * corner_sliver(7.5) * 40)) < 1e-6
    assert len(K.faces(out)) == len(K.faces(rib)) + 1 and kinds(out)[CYLINDER] == 2
    assert_full_round(out, 7.5)
    wall = [f for f in K.faces(out) if K.face_info(f).get("n", [0, 0, 0])[0] < -1 + 1e-6
            and abs(K.face_info(f)["c"][0] - 40) < 1e-6]
    assert len(wall) == 1                               # the wall is still one face, with the rounded rib outline
    assert abs(K.face_info(wall[0])["area"] - (80 * 50 - (15 * 20 - 2 * corner_sliver(7.5)))) < 1e-6


@pytest.mark.parametrize("lean1,lean2", [(20.0, 20.0), (0.0, 30.0), (-10.0, 25.0)])
def test_sides_that_are_not_square_to_the_face_still_give_one_tangent_round(lean1, lean2):
    # a 12 wide top face; side i leans out by lean_i degrees, so the faces meet at 90 + lean_i inside
    a1, a2, h, w = math.radians(lean1), math.radians(lean2), 20.0, 12.0
    shape = prism([(0, -h * math.tan(a1), 0), (0, w + h * math.tan(a2), 0), (0, w, h), (0, 0, h)], (30, 0, 0))
    reach = [1 / math.tan((math.pi / 2 + a) / 2) for a in (a1, a2)]     # tangent distance per unit radius
    r = w / sum(reach)
    out = K.fillet(shape, along_x(shape, h, (0, w)), r)
    assert kinds(out) == {PLANE: 5, CYLINDER: 2}
    assert abs(K.volume(out) - (K.volume(shape) - (corner_sliver(r, a1) + corner_sliver(r, a2)) * 30)) < 1e-6
    rounds = assert_full_round(out, r)
    assert abs(K.face_info(rounds[0])["axis_p"][1] - r * reach[0]) < 1e-6      # the cylinder sits r below the old face
    assert abs(K.face_info(rounds[0])["axis_p"][2] - (h - r)) < 1e-6


def test_an_end_face_that_leans_trims_the_rounds_to_its_plane():
    # the end at high x runs from x = 40 at the bottom to x = 30 at the top
    shape = prism([(0, 0, 0), (40, 0, 0), (30, 0, 30), (0, 0, 30)], (0, 15, 0))
    out = K.fillet(shape, along_x(shape, 30, (0, 15)), 7.5)
    assert kinds(out) == {PLANE: 5, CYLINDER: 2}
    # each sliver is as long as the part is at its height: area * (40 - z / 3) at the sliver's centroid height
    centroid_below_top = 7.5 * (1 - 1 / (6 * (1 - math.pi / 4)))
    removed = 2 * corner_sliver(7.5) * (40 - (30 - centroid_below_top) / 3)
    assert abs(K.volume(out) - (K.volume(shape) - removed)) < 1e-6
    assert_full_round(out, 7.5)


def test_both_ends_of_a_slab_in_one_fillet():
    s = slab()
    out = K.fillet(s, slab_top_edges(s) + along_x(s, 0, (0, 15)), 7.5)
    assert kinds(out) == {PLANE: 4, CYLINDER: 4}
    assert abs(K.volume(out) - (4500 - 4 * corner_sliver(7.5) * 10)) < 1e-6
    assert_full_round(out, 7.5, pairs=2)


def test_an_edge_elsewhere_on_the_part_is_filleted_in_the_same_feature():
    post = K.fuse(box((-30, -30, -5), 100, 100, 5), slab())
    corner = [e for e in K.edges(post) if all(np.linalg.norm(p[:2] - np.array([-30, -30])) < 1e-6 for p in ends(e))]
    assert len(corner) == 1
    out, hist = K.fillet(post, slab_top_edges(post) + corner, 7.5, with_history=True)
    assert K.is_valid(out) and kinds(out)[CYLINDER] == 3
    assert abs(K.volume(out) - (K.volume(post) - 2 * corner_sliver(7.5) * 10 - corner_sliver(7.5) * 5)) < 1e-6
    for e in slab_top_edges(post):
        assert len(list(hist.Generated(e))) == 1


# ------------------------------------------------------------------------------------------ left to the old path

def _refused(shape, es, r):
    assert K._fillet_full_round(shape, es, r) is None
    with pytest.raises(K.KernelError):
        K.fillet(shape, es, r)


def test_a_radius_taller_than_the_side_faces_is_not_a_full_round():
    tall = box((0, 0, 0), 10, 200, 50)
    _refused(tall, along_x(tall, 50, (0, 200)), 100)


def test_four_edges_of_a_square_bar_are_not_built_here():
    bar = box((0, 0, 0), 40, 15, 15)
    es = [e for e in K.edges(bar) if abs(ends(e)[0][0] - ends(e)[1][0]) > 1]
    assert len(es) == 4
    _refused(bar, es, 7.5)


def test_another_selected_edge_that_touches_the_pair_is_not_built_here():
    s = slab()
    upright = [e for e in K.edges(s) if all(np.linalg.norm(p[:2]) < 1e-6 for p in ends(e))]
    assert len(upright) == 1
    _refused(s, slab_top_edges(s) + upright, 7.5)


def test_the_floor_of_a_slot_is_not_built_here():
    slot = K.cut(box((0, 0, 0), 40, 45, 30), box((0, 15, 10), 40, 15, 30))
    es = along_x(slot, 10, (15, 30))
    assert len(es) == 2
    assert K._fillet_full_round(slot, es, 7.5) is None


# ------------------------------------------------------------------------------------------ names

def post_doc(radius, height=30.0, bushing=False):
    """Sketch, extrude, sketch, extrude, fillet: a 10 x 15 post on a plate with its two 10 long top edges rounded.
    bushing=True adds a boss of radius 8 with a hole of radius 4 elsewhere on the plate, before the fillet: two
    cylinder faces on one axis and pairs of circles on one centre."""
    doc = Document()
    s1 = sketch_feature(doc, lambda s: rect_lines(s, 0, 0, 100, 100))
    add(doc, "extrude", regions=region_refs(doc, s1), depth=5, op="new")
    s2 = sketch_feature(doc, lambda s: rect_lines(s, 40, 50, 10, 15))
    ex = add(doc, "extrude", regions=region_refs(doc, s2), depth=height, op="add")
    if bushing:
        def circles(s):
            c = s.add_point(80, 20)
            s.add_circle(c, 8)
            s.add_circle(c, 4)
        s3 = sketch_feature(doc, circles)
        add(doc, "extrude", regions=region_refs(doc, s3, lambda i: abs(i["area"] - math.pi * 48) < 1.0), depth=10, op="add")
    part = only_part(doc)

    def top(i):
        return i["type"] == int(K.GeomAbs_Line) and abs(i["c"][2] - height) < 1e-6 and abs(abs(i["d"][0]) - 1) < 1e-6
    named = doc.state.named(part.id)
    picked = [named.name_of(e) for e in K.edges(part.shape) if top(K.edge_info(e))]
    fillet, err = try_add(doc, "fillet", edges=edge_refs(part, top, expect=2), radius=radius)
    return doc, ex, fillet, err, picked


def name_maps(doc):
    part = only_part(doc)
    named = doc.state.named(part.id)
    assert named is not None and not named.unnamed()
    fs = {named.name_of(f): f for f in K.faces(part.shape)}
    es = {named.name_of(e): e for e in K.edges(part.shape)}
    assert None not in fs and len(fs) == len(K.faces(part.shape)), "a face has no name or two share one"
    assert None not in es and len(es) == len(K.edges(part.shape)), "an edge has no name or two share one"
    return fs, es


def test_the_reported_part_builds_and_every_face_and_edge_has_a_name():
    doc, _, fillet, err, picked = post_doc(7.5)
    assert err is None, err
    part = only_part(doc)
    assert abs(K.volume(part.shape) - (100 * 100 * 5 + 10 * 15 * 25 - 2 * corner_sliver(7.5) * 10)) < 1e-6
    assert_full_round(part.shape, 7.5)
    fs, es = name_maps(doc)
    assert len(fs) == 12 and len(es) == 27
    assert all(N.OP_FOR["fillet"] in n for n in fs)                 # the blend stamps every face (spec § 2)
    assert len({n for n, f in fs.items() if K.face_info(f)["type"] == CYLINDER}) == 2


def where(shape):
    info = K.face_info(shape) if shape.ShapeType() == K.TopAbs_FACE else K.edge_info(shape)
    return info["type"], np.round(info["c"], 1).tolist()


@pytest.mark.parametrize("under", [7.4, 7.0])
def test_every_face_and_edge_has_the_name_the_ordinary_fillet_gives_it_just_below(under):
    below_f, below_e = name_maps(post_doc(under)[0])
    full_f, full_e = name_maps(post_doc(7.5)[0])
    assert set(full_f) <= set(below_f) and set(full_e) <= set(below_e)
    for name, f in full_f.items():                                  # and the name is on the same element
        assert K.face_info(f)["type"] == K.face_info(below_f[name])["type"]
        assert np.linalg.norm(np.array(K.face_info(f)["c"]) - K.face_info(below_f[name])["c"]) < 1.0, name
    for name, e in full_e.items():
        assert K.edge_info(e)["type"] == K.edge_info(below_e[name])["type"]
        assert np.linalg.norm(np.array(K.edge_info(e)["c"]) - K.edge_info(below_e[name])["c"]) < 1.0, name
    # what the full round has no element for: the strip, its two end edges, and one of the strip's two long
    # edges (they are the one edge where the rounds meet, which carries the name that sorts first)
    gone_f = [below_f[n] for n in set(below_f) - set(full_f)]
    gone_e = [below_e[n] for n in set(below_e) - set(full_e)]
    assert [where(f) for f in gone_f] == [(PLANE, [45.0, 57.5, 30.0])]
    assert sorted(round(K.edge_info(e)["len"], 6) for e in gone_e) == [round(15 - 2 * under, 6)] * 2 + [10.0]
    assert all(abs(K.edge_info(e)["c"][2] - 30) < 1e-9 for e in gone_e)


def arc_of_a_round(doc, x=40.0):
    part = only_part(doc)
    return next(e for e in K.edges(part.shape) if K.edge_info(e)["type"] == int(K.GeomAbs_Circle)
                and abs(K.edge_info(e)["c"][0] - x) < 1e-6 and K.edge_info(e)["c"][1] < 57.5)


@pytest.mark.parametrize("radii", [(7.4, 7.5, 7.4), (7.5, 7.4, 7.5), (7.5, 3.0, 7.5)])
def test_a_later_feature_on_a_round_survives_the_radius_crossing_half_the_width(radii):
    doc, _, fillet, err, _ = post_doc(radii[0])
    assert err is None, err
    part = only_part(doc)
    ref = F.make_ref(part.id, arc_of_a_round(doc), "edge", part.shape, doc.state.named(part.id))
    add(doc, "chamfer", edges=[ref], distance=0.5)
    assert not doc.errors, doc.errors
    faces0, volume0 = len(K.faces(only_part(doc).shape)), K.volume(only_part(doc).shape)
    for r in radii[1:]:
        g = dict(fillet)
        g["params"] = dict(fillet["params"], radius=r)
        doc.replace_feature(g)
        assert not doc.errors, (r, doc.errors)
        shape = only_part(doc).shape
        assert K.is_valid(shape)
        chamfers = [f for f in K.faces(shape) if K.face_info(f)["type"] not in (PLANE, CYLINDER)]
        # the chamfer is on the picked arc at any radius (and, as a chamfer follows tangent edges, on the arc of
        # the other round at the same end of the post)
        assert sorted(K.face_info(f)["c"][1] < 57.5 for f in chamfers) == [False, True]
        assert all(abs(K.face_info(f)["c"][0] - 40) < 0.5 for f in chamfers)
    assert len(K.faces(only_part(doc).shape)) == faces0 and abs(K.volume(only_part(doc).shape) - volume0) < 1e-6


def test_a_part_with_concentric_round_features_keeps_its_names_too():
    """The walls of a bushing share an axis and its circles a centre, so place alone does not tell the twin's
    elements apart; size and radius do. Only the strip's elements may be without their name."""
    below_f, below_e = name_maps(post_doc(7.4, bushing=True)[0])
    doc, _, fillet, err, _ = post_doc(7.5, bushing=True)
    assert err is None, err
    full_f, full_e = name_maps(doc)
    assert len(full_f) == 16 and len(full_e) == 33
    assert set(full_f) <= set(below_f) and set(full_e) <= set(below_e)
    assert [where(below_f[n]) for n in set(below_f) - set(full_f)] == [(PLANE, [45.0, 57.5, 30.0])]
    gone = [below_e[n] for n in set(below_e) - set(full_e)]
    assert len(gone) == 3 and all(abs(K.edge_info(e)["c"][2] - 30) < 1e-9 and 40 <= K.edge_info(e)["c"][0] <= 50
                                  and abs(K.edge_info(e)["c"][1] - 57.5) < 0.2 for e in gone)
    for name, f in full_f.items():                                  # each name is on the same element, bushing included
        a, b = K.face_info(f), K.face_info(below_f[name])
        assert a["type"] == b["type"] and np.linalg.norm(np.array(a["c"]) - b["c"]) < 1.0, name
        assert abs(a.get("r", 0) - b.get("r", 0)) < 0.2, name       # the rounds are 7.5 and 7.4; the bushing 8 and 4
    for name, e in full_e.items():
        a, b = K.edge_info(e), K.edge_info(below_e[name])
        assert a["type"] == b["type"] and np.linalg.norm(np.array(a["c"]) - b["c"]) < 1.0, name
        assert abs(a.get("r", 0) - b.get("r", 0)) < 0.2, name


def test_a_later_feature_on_a_round_survives_the_crossing_on_a_part_with_a_bushing():
    doc, _, fillet, err, _ = post_doc(7.4, bushing=True)
    assert err is None, err
    part = only_part(doc)
    ref = F.make_ref(part.id, arc_of_a_round(doc), "edge", part.shape, doc.state.named(part.id))
    add(doc, "chamfer", edges=[ref], distance=0.5)
    volume0 = K.volume(only_part(doc).shape)
    for r in (7.5, 7.4):
        g = dict(fillet)
        g["params"] = dict(fillet["params"], radius=r)
        doc.replace_feature(g)
        assert not doc.errors, (r, doc.errors)
        assert K.is_valid(only_part(doc).shape)
    assert abs(K.volume(only_part(doc).shape) - volume0) < 1e-6


def test_a_twin_that_raises_costs_the_names_not_the_full_round(monkeypatch, caplog):
    def broken(*a, **k):
        raise RuntimeError("the twin step failed")
    monkeypatch.setattr(K, "_full_round_twin", broken)
    s = slab()
    info = {}
    with caplog.at_level("WARNING"):
        out, _ = K.fillet(s, slab_top_edges(s), 7.5, with_history=True, info=info)
    assert kinds(out) == {PLANE: 5, CYLINDER: 2} and "full_round" not in info
    assert any("no twin" in r.getMessage() for r in caplog.records)
    doc, _, fillet, err, picked = post_doc(7.5)                     # and the feature still builds, with the fallback names
    assert err is None, err
    fs, _ = name_maps(doc)
    assert any(n.startswith(picked[0] + f";:G;{N.OP_FOR['fillet']};:H{fillet['id']}:") for n in fs)


def test_without_a_twin_the_full_round_is_still_named(monkeypatch):
    # the fallback: names from the full round's own history when the twin cannot be built or matched
    monkeypatch.setattr(K, "_full_round_twin", lambda *a, **k: None)
    doc, _, fillet, err, picked = post_doc(7.5)
    assert err is None, err
    fs, es = name_maps(doc)
    assert len(fs) == 12 and len(es) == 27
    tag = f";:G;{N.OP_FOR['fillet']};:H{fillet['id']}:"
    rounds = {n for n, f in fs.items() if K.face_info(f)["type"] == CYLINDER}
    assert rounds == {n for n in fs if any(n.startswith(p + tag) for p in picked)}, sorted(rounds)


def test_names_survive_an_upstream_change_and_a_later_feature_follows_a_round():
    doc, ex, _, err, _ = post_doc(7.5)
    assert err is None, err
    fs, es = name_maps(doc)
    part = only_part(doc)
    named = doc.state.named(part.id)
    # a later chamfer on the arc where one round meets the post's end face, referenced by name
    arc = next(e for e in K.edges(part.shape) if K.edge_info(e)["type"] == int(K.GeomAbs_Circle)
               and abs(K.edge_info(e)["c"][0] - 40) < 1e-6 and K.edge_info(e)["c"][1] < 57.5)
    ref = F.make_ref(part.id, arc, "edge", part.shape, named)
    assert ref.get("name") in es
    add(doc, "chamfer", edges=[ref], distance=1.0)
    shape0 = only_part(doc).shape
    g = dict(ex)
    g["params"] = dict(ex["params"], depth=42.0)
    doc.replace_feature(g)
    assert not doc.errors, doc.errors
    shape1 = only_part(doc).shape
    assert len(K.faces(shape1)) == len(K.faces(shape0)) and K.is_valid(shape1)
    lo0, hi0 = K.bbox(shape0)
    lo1, hi1 = K.bbox(shape1)
    assert abs((hi1[2] - hi0[2]) - 12.0) < 1e-6
    doc.delete_features([doc.features[-1]["id"]])                    # without the chamfer: the same names as before
    assert not doc.errors, doc.errors
    fs2, es2 = name_maps(doc)
    assert set(fs2) == set(fs) and set(es2) == set(es)
    assert_full_round(only_part(doc).shape, 7.5)


def test_a_post_sized_by_sketch_dimensions_gets_its_full_round():
    """As the reported part was drawn: a rectangle sketched by eye, then driven to 10 x 15 by dimensions, so
    its width is twice the radius only to the sketch solver's accuracy."""
    def dimensioned(s):
        p = [s.add_point(40.37, 50.11), s.add_point(50.9, 50.4), s.add_point(51.2, 64.6), s.add_point(40.1, 64.2)]
        lines = [s.add_line(a, b) for a, b in zip(p, p[1:] + p[:1])]
        for lid, kind in zip(lines, ("horizontal", "vertical", "horizontal", "vertical")):
            s.add_constraint(kind, lid)
        s.add_constraint("fix", p[0], value=[40.37, 50.11])
        s.add_constraint("distance", lines[0], value=10)
        s.add_constraint("distance", lines[1], value=15)

    doc = Document()
    s1 = sketch_feature(doc, lambda s: rect_lines(s, 0, 0, 100, 100))
    add(doc, "extrude", regions=region_refs(doc, s1), depth=5, op="new")
    s2 = sketch_feature(doc, dimensioned)
    add(doc, "extrude", regions=region_refs(doc, s2), depth=30, op="add")
    part = only_part(doc)

    def top(i):
        return i["type"] == int(K.GeomAbs_Line) and abs(i["c"][2] - 30) < 1e-6 and abs(abs(i["d"][0]) - 1) < 1e-6

    _, err = try_add(doc, "fillet", edges=edge_refs(part, top, expect=2), radius=7.5)
    assert err is None, err
    out = only_part(doc).shape
    assert K.is_valid(out) and len(K.faces(out)) == 12
    assert abs(K.volume(out) - (50000 + 3750 - 2 * 7.5 ** 2 * (1 - math.pi / 4) * 10)) < 1e-3
