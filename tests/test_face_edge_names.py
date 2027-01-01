"""Faces and edges keep their names through edits, as in Onshape. A later feature that changes a face (a fillet
trimming it, a cut through it) passes the name on. So a fillet or chamfer stays on its edge however much the sketch
or the extrude depth changes; found again by position and size only, a deeper extrude or a bigger hole gave
"Missing edge reference".

Upstream's tests (v3.4), run on this fork's element map (ADR 0003, naming.py): the names come from the part's
NamedShape (`state.named(pid)`), and the asserts on upstream's name grammar (`F2|F1.e3`, `A&B`) are asserts on
what the names do instead: every face has one, no two share one, and they outlive the edit."""
import math
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import numpy as np  # noqa: E402

from freeshape import features as F  # noqa: E402
from freeshape import kernel as K  # noqa: E402
from freeshape import naming as N  # noqa: E402
from freeshape.document import Document  # noqa: E402
from freeshape.sketch import Sketch  # noqa: E402

CORNER = 9 - math.pi * 9 / 4          # what a radius-3 fillet takes off a square corner, per unit length


def _rect(s, x=0, y=0, w=40, h=30):
    p = [s.add_point(x, y), s.add_point(x + w, y), s.add_point(x + w, y + h), s.add_point(x, y + h)]
    return [s.add_line(a, b) for a, b in zip(p, p[1:] + p[:1])]


def _block(build, depth=10.0, pick=None):
    doc = Document()
    s = Sketch()
    out = build(s)
    s.solve()
    f = doc.make_feature("sketch")
    f["params"]["sketch"] = s.to_dict()
    doc.add_feature(f)
    sr = doc.state.sketches[f["id"]]
    regions = pick(sr.regions) if pick else sr.regions
    e = doc.make_feature("extrude")
    e["params"].update(regions=[F.region_ref(doc.state, f["id"], r) for r in regions], depth=depth, op="new")
    doc.add_feature(e)
    assert not doc.errors, doc.errors
    return doc, f, e, out


def _outer(regions):
    return [max(regions, key=lambda r: K.face_info(r)["area"])]


def _edit_sketch(doc, f, change):
    f = next(x for x in doc.features if x["id"] == f["id"])
    s = Sketch.from_dict(f["params"]["sketch"])
    change(s)
    s.solve()
    doc.replace_feature(dict(f, params=dict(f["params"], sketch=s.to_dict())))


def _set(doc, feat, **kw):
    feat = next(x for x in doc.features if x["id"] == feat["id"])
    doc.replace_feature(dict(feat, params=dict(feat["params"], **kw)))


def _part(doc):
    (pid,) = doc.state.parts
    return pid, doc.state.parts[pid].shape


def _edge(doc, test):
    pid, sh = _part(doc)
    e = next(e for e in K.edges(sh) if test(K.edge_info(e)))
    return F.make_ref(pid, e, "edge", sh, doc.state.named(pid))


def _face_names(doc):
    """The name of every face of the one part, sorted; each face has one."""
    pid, sh = _part(doc)
    named = doc.state.named(pid)
    names = [named.name_of(x) for x in K.faces(sh)]
    assert all(names), names
    return sorted(names)


def _add(doc, typ, **params):
    g = doc.make_feature(typ)
    g["params"].update(params)
    doc.add_feature(g)
    assert not doc.errors, doc.errors
    return g


def _volume(doc):
    return sum(K.volume(p.shape) for p in doc.state.parts.values())


def _near(a, b, tol=1e-6):
    return np.linalg.norm(np.asarray(a, float) - np.asarray(b, float)) < tol


def _move_points(s, fn):
    for k, v in list(s.points.items()):
        if k != "origin":
            s.points[k] = list(fn(*v))


def test_extrude_names_sides_after_their_curves_and_the_caps():
    doc, f, e, lines = _block(_rect)
    names = _face_names(doc)
    assert len(names) == len(set(names)) == len(lines) + 2          # a side per sketch line and the two caps
    ref = _edge(doc, lambda i: i["type"] == 0 and _near(i["c"], [40, 30, 5]))
    other = _edge(doc, lambda i: i["type"] == 0 and _near(i["c"], [0, 0, 5]))
    assert ref.get("name") and other.get("name") and ref["name"] != other["name"]
    assert not N.is_foreign_name(ref["name"])                       # an element-map name, not upstream's grammar
    _set(doc, e, depth=40.0)                                        # the names are of the curves, not of the size
    assert not doc.errors, doc.errors
    assert _face_names(doc) == names
    assert _edge(doc, lambda i: i["type"] == 0 and _near(i["c"], [40, 30, 20]))["name"] == ref["name"]


def test_deeper_extrude_keeps_the_fillet_on_its_vertical_edge():
    doc, f, e, _ = _block(_rect)
    _add(doc, "fillet", edges=[_edge(doc, lambda i: i["type"] == 0 and _near(i["c"], [40, 30, 5]))], radius=3.0)
    _set(doc, e, depth=40.0)
    assert not doc.errors, doc.errors
    assert abs(_volume(doc) - (1200 - CORNER) * 40) < 1e-3


def test_bigger_hole_keeps_its_chamfer():
    def build(s):
        _rect(s, w=60, h=40)
        return s.add_circle(s.add_point(30, 20), 4.0)
    doc, f, e, circle = _block(build, pick=_outer)
    _add(doc, "chamfer", edges=[_edge(doc, lambda i: i["type"] == 1 and abs(i["r"] - 4) < 1e-6
                                      and abs(i["c"][2] - 10) < 1e-6)], distance=1.0)

    def bigger(s):
        s.entities[circle]["r"] = 12.0
    _edit_sketch(doc, f, bigger)
    assert not doc.errors, doc.errors
    _pid, sh = _part(doc)
    cones = [x for x in K.faces(sh) if K.face_info(x)["type"] == 2]
    assert len(cones) == 1 and abs(K.face_info(cones[0])["c"][2] - 9.5) < 0.1


def test_reshaped_rectangle_keeps_the_fillet_on_its_top_edge():
    doc, f, e, _ = _block(_rect)
    _add(doc, "fillet", edges=[_edge(doc, lambda i: i["type"] == 0 and _near(i["c"], [40, 15, 10]))], radius=1.0)
    _edit_sketch(doc, f, lambda s: _move_points(s, lambda u, v: (10.0 if u == 40 else u, 80.0 if v == 30 else v)))
    assert not doc.errors, doc.errors
    assert abs(_volume(doc) - (800 * 10 - (1 - math.pi / 4) * 80)) < 1e-3


def test_a_notch_across_a_filleted_edge_keeps_both_pieces():
    doc, f, e, _ = _block(_rect)
    _add(doc, "fillet", edges=[_edge(doc, lambda i: i["type"] == 0 and _near(i["c"], [20, 0, 10]))], radius=1.0)
    _edit_sketch(doc, f, lambda s: s.add_circle(s.add_point(20, 0), 5.0))
    assert not doc.errors, doc.errors
    _pid, sh = _part(doc)
    rounds = [x for x in K.faces(sh) if K.face_info(x)["type"] == 1 and abs(K.face_info(x)["r"] - 1) < 1e-6]
    assert len(rounds) == 2


def _notched(s):
    _rect(s)
    return s.add_circle(s.add_point(20, 0), 5.0)


def test_one_piece_picked_from_an_edge_already_split_stays_one_piece():
    """The first piece of a cut edge has the name the whole edge had. Picked on its own, it must not bring the
    other piece with it: that one lies outside the stretch the picked edge covered."""
    doc, f, e, _ = _block(_notched, pick=_outer)
    left = _edge(doc, lambda i: i["type"] == 0 and _near(i["c"], [7.5, 0, 10]))
    right = _edge(doc, lambda i: i["type"] == 0 and _near(i["c"], [32.5, 0, 10]))
    assert left["name"] != right["name"] and N.unsplit(left["name"]) == N.unsplit(right["name"])
    for ref in (left, right):
        (piece,) = F.resolve_pieces(doc.state, ref, "edge")
        assert _near(K.edge_info(piece[1])["c"], ref["c"])
    _add(doc, "fillet", edges=[left], radius=1.0)
    _pid, sh = _part(doc)
    rounds = [x for x in K.faces(sh) if K.face_info(x)["type"] == 1 and abs(K.face_info(x)["r"] - 1) < 1e-6]
    assert len(rounds) == 1 and not doc.state.recovered


def test_a_cut_edge_joined_back_is_found_and_the_feature_marked_recovered():
    """Picked on the second piece of a cut edge; the notch is then deleted, so the edge is whole again and no
    element has the piece's name. Whether one edge is wanted (resolve) or every piece (resolve_pieces), the whole
    edge is found by its sketch curve and the feature is marked recovered. The notch's own arc is still lost."""
    doc, f, e, circle = _block(_notched, pick=_outer)
    right = _edge(doc, lambda i: i["type"] == 0 and _near(i["c"], [32.5, 0, 10]))
    arc = _edge(doc, lambda i: i["type"] == 1 and abs(i["c"][2] - 10) < 1e-6)
    _edit_sketch(doc, f, lambda s: s.delete([circle]))
    _set(doc, e, regions=[F.region_ref(doc.state, f["id"], r) for r in doc.state.sketches[f["id"]].regions])
    assert not doc.errors, doc.errors
    st = doc.state.copy()
    _pid, edge = F.resolve(st, right, "edge", "one")
    assert abs(K.edge_info(edge)["len"] - 40) < 1e-6 and "one" in st.recovered
    (piece,) = F.resolve_pieces(st, right, "edge", "all")
    assert piece[1].IsSame(edge) and "all" in st.recovered
    try:
        F.resolve(st, arc, "edge", "arc")
    except K.KernelError as err:
        assert "is gone" in str(err) and err.element_name == arc["name"]
    else:
        raise AssertionError("an arc that is no longer an edge of the part was found")
    g = _add(doc, "fillet", edges=[right], radius=1.0)
    assert g["id"] in doc.state.recovered
    assert abs(_volume(doc) - (12000 - (1 - math.pi / 4) * 40)) < 1e-3


def test_names_pass_through_a_fillet_to_the_next_feature():
    """Fillet one vertical edge, then chamfer a top edge on a face the fillet trimmed: the extrude made deeper
    keeps both."""
    doc, f, e, _ = _block(_rect)
    _add(doc, "fillet", edges=[_edge(doc, lambda i: i["type"] == 0 and _near(i["c"], [40, 30, 5]))], radius=3.0)
    top = _edge(doc, lambda i: i["type"] == 0 and _near(i["c"], [40, 13.5, 10]))
    assert top.get("name"), top
    _add(doc, "chamfer", edges=[top], distance=1.0)
    v10 = _volume(doc)
    _set(doc, e, depth=40.0)
    assert not doc.errors, doc.errors
    assert abs(_volume(doc) - (v10 + (1200 - CORNER) * 30)) < 1e-3


def test_a_cut_names_its_walls_after_its_own_sketch():
    """A round cut's wall keeps its name in the block, so a chamfer on its rim follows a bigger cut circle."""
    doc, f, e, _ = _block(_rect)
    s2 = Sketch()
    c = s2.add_circle(s2.add_point(20, 15), 3.0)
    s2.solve()
    g = doc.make_feature("sketch")
    g["params"].update(plane={"kind": "std", "name": "Top"}, sketch=s2.to_dict())
    doc.add_feature(g)
    cut = doc.make_feature("extrude")
    cut["params"].update(regions=[F.region_ref(doc.state, g["id"], doc.state.sketches[g["id"]].regions[0])],
                         depth=10.0, op="remove", flip=False)
    doc.add_feature(cut)
    assert not doc.errors, doc.errors
    rim = _edge(doc, lambda i: i["type"] == 1 and abs(i["c"][2]) < 1e-6)
    assert rim.get("name")
    _add(doc, "chamfer", edges=[rim], distance=0.5)

    def bigger(s):
        s.entities[c]["r"] = 9.0
    _edit_sketch(doc, g, bigger)
    assert not doc.errors, doc.errors
    _pid, sh = _part(doc)
    cones = [K.face_info(x) for x in K.faces(sh) if K.face_info(x)["type"] == 2]
    assert len(cones) == 1 and abs(cones[0]["c"][2]) < 0.5


def test_a_moved_part_keeps_its_names():
    """On the element map a Transform adds its own fragment to every name, so each face's name after the move is
    its name before it, extended: still one name per face, and a fillet picked on the moved part follows it."""
    doc, f, e, _ = _block(_rect)
    pid, sh = _part(doc)
    before = _face_names(doc)
    _add(doc, "move", parts=[pid], type="xyz", dx=100.0)
    after = _face_names(doc)
    assert len(set(after)) == len(before) == 6
    assert all(sum(a.startswith(b.rsplit(",", 1)[0]) for a in after) == 1 for b in before)
    _add(doc, "fillet", edges=[_edge(doc, lambda i: i["type"] == 0 and _near(i["c"], [140, 15, 10]))], radius=1.0)
    _set(doc, e, depth=40.0)
    assert not doc.errors and not doc.state.recovered, doc.errors
    assert abs(_volume(doc) - (48000 - (1 - math.pi / 4) * 30)) < 1e-3
    _pid, sh = _part(doc)
    (rnd,) = [K.face_info(x) for x in K.faces(sh) if K.face_info(x)["type"] == 1]
    assert abs(rnd["c"][2] - 40) < 1.0 and abs(rnd["c"][0] - 140) < 1.0


def test_a_reference_without_a_name_is_found_by_position():
    doc, f, e, _ = _block(_rect)
    ref = _edge(doc, lambda i: i["type"] == 0 and _near(i["c"], [40, 15, 10]))
    ref.pop("name")
    _add(doc, "fillet", edges=[ref], radius=1.0)
    assert abs(_volume(doc) - (12000 - (1 - math.pi / 4) * 30)) < 1e-3


def test_a_revolve_names_its_faces_and_keeps_a_fillet_on_the_rim():
    """A rectangle beside the Y axis turned a full turn: every face (both cylinders and both end rings) is named
    after its line, so the fillet on the outer top rim stays there when the rectangle grows."""
    doc = Document()
    s = Sketch()
    _rect(s, 5, 0, 10, 20)
    s.solve()
    f = doc.make_feature("sketch")
    f["params"]["sketch"] = s.to_dict()
    doc.add_feature(f)
    r = doc.make_feature("revolve")
    r["params"].update(regions=[F.region_ref(doc.state, f["id"], doc.state.sketches[f["id"]].regions[0])],
                       axis={"kind": "std", "name": "Y"}, op="new")
    doc.add_feature(r)
    assert not doc.errors, doc.errors
    assert len(set(_face_names(doc))) == 4
    rim = _edge(doc, lambda i: i["type"] == 1 and abs(i["r"] - 15) < 1e-6 and abs(i["center"][1] - 20) < 1e-6)
    assert rim.get("name")
    _add(doc, "fillet", edges=[rim], radius=1.0)
    _edit_sketch(doc, f, lambda s: _move_points(s, lambda u, v: (25.0 if u == 15 else u, 40.0 if v == 20 else v)))
    assert not doc.errors, doc.errors
    _pid, sh = _part(doc)
    tori = [K.face_info(x)["c"] for x in K.faces(sh) if K.face_info(x)["type"] == 4]
    assert len(tori) == 1 and tori[0][1] > 38
