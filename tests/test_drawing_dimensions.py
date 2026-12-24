"""I4.7: the drawing edits `add_dimension` and `set_dimension` over the engine's submit_edit / outputs contract, and
DrawingOutputs.snap, the per-view snap data a client hit-tests to pick dimension ends. On a 60 x 40 x 10 plate with an
r 4 hole at (15, 20), built in a Part Studio tab whose hole the tests move."""
import json

import numpy as np
import pytest

from conftest import TOP, add, rect_lines, region_refs
from freeshape.document import PartStudioDoc
from freeshape.engine import EngineError, InProcessEngine
from freeshape.engine.wire import from_wire, to_wire
from freeshape.sketch import Sketch

FRONT = ([0, -1, 0], [0, 0, 1])
DOWN = ([0, 0, -1], [0, 1, 0])          # the Top view: looking down z, y up the sheet


def _sketch(build):
    s = Sketch()
    build(s)
    s.solve()
    return s.to_dict()


def _hole(x, y=20.0):
    return _sketch(lambda s: s.add_circle(s.add_point(x, y), 4.0))


def _plate():
    doc = PartStudioDoc()
    for build in (lambda s: rect_lines(s, 0, 0, 60, 40), None):
        f = doc.make_feature("sketch")
        f["params"].update(plane=TOP, sketch=_sketch(build) if build else _hole(15.0))
        doc.add_feature(f)
        add(doc, "extrude", regions=region_refs(doc, f["id"]), depth=10.0,
            op="new" if build else "remove")
    assert not doc.errors, doc.errors
    return doc.to_data(), doc.features[2]["id"]


@pytest.fixture
def plate():
    data, hole = _plate()
    e = InProcessEngine()
    e.use_document("doc-plate")
    studio = e.open_tab_data("studio", data, tab="T1", name="plate")
    dwg = e.new_tab("drawing", "Drawing 1", tab="T2")
    part = e.outputs(studio).parts[0].id
    e.submit_edit(dwg, {"op": "set_source", "source": {"kind": "studio", "tab": studio, "part": part,
                                                       "studio_name": "plate"}})
    e.submit_edit(dwg, {"op": "set_sheet", "size": "A3", "orientation": "landscape", "scale": 1})
    e.submit_edit(dwg, {"op": "add_base_view", "direction": FRONT[0], "up": FRONT[1], "centre": [150, 80]})
    e.submit_edit(dwg, {"op": "add_base_view", "direction": DOWN[0], "up": DOWN[1], "centre": [150, 200]})
    out = e.outputs(dwg)
    assert not out.errors, out.errors
    front, top = (v["id"] for v in out.views)
    yield e, studio, dwg, hole, front, top
    e.close()


def _doc(e, dwg):
    return e._tabs[dwg].doc


def _point(e, dwg, vid, kind, P):
    """The index in the view's snap points of the corner / hole centre at 3D point P."""
    doc = _doc(e, dwg)
    items = doc.snap_data(doc.view(vid))["items"]
    return next(k for k, (kd, P3, _xy, _x) in enumerate(items) if kd == kind and np.allclose(P3, P, atol=1e-6))


def _added(e, dwg, before):
    """The one dimension the last edit added, and its value as the drawing measures it now."""
    new = [a for a in _doc(e, dwg).annots if a["id"] not in before]
    assert len(new) == 1
    return new[0]


def _value(e, dwg, aid):
    doc = _doc(e, dwg)
    return doc.dim_geometry(doc.annot(aid))[2]


def _texts(e, dwg, aid):
    return [it[4] for g in e.outputs(dwg).items if g["owner"] == aid for it in g["items"] if it[0] == "text"]


def test_linear_dimension_between_two_vertices_reads_the_models_distance(plate):
    e, _studio, dwg, _hole_id, front, _top = plate
    a = _point(e, dwg, front, "vertex", (0, 0, 0))
    b = _point(e, dwg, front, "vertex", (60, 0, 0))
    e.submit_edit(dwg, {"op": "add_dimension", "dimension": {"type": "linear", "view": front, "pos": [150, 50],
                                                             "a": {"point": a}, "b": {"point": b}}})
    d = _added(e, dwg, set())
    assert d["type"] == "lin" and d["orient"] == "h" and d["view"] == front
    assert abs(_value(e, dwg, d["id"]) - 60) < 1e-9
    assert _texts(e, dwg, d["id"]) == ["60"]
    assert d["a"]["kind"] == "vertex" and d["a"].get("name"), "the end is named after its vertex"
    # the same length picked as the ends of a drawn edge (paper points from the snap's lines)
    lines = e.outputs(dwg).snap[front]["lines"]
    top_edge = max(lines, key=lambda q: (q[1] + q[3], abs(q[2] - q[0])))
    e.submit_edit(dwg, {"op": "add_dimension", "dimension": {"type": "aligned", "view": front, "pos": [150, 110],
                                                             "a": {"at": top_edge[:2]}, "b": {"at": top_edge[2:]}}})
    d2 = _added(e, dwg, {d["id"]})
    assert d2["orient"] == "a" and d2["a"]["kind"] == "vertex"
    assert abs(_value(e, dwg, d2["id"]) - 60) < 1e-9


def test_diameter_on_a_hole_reads_its_diameter(plate):
    e, _studio, dwg, _hole_id, _front, top = plate
    snap = e.outputs(dwg).snap[top]
    assert len(snap["circles"]) == 1
    e.submit_edit(dwg, {"op": "add_dimension", "dimension": {"type": "diameter", "view": top, "pos": [190, 230],
                                                             "a": {"circle": 0}}})
    d = _added(e, dwg, set())
    assert d["type"] == "dia" and abs(_value(e, dwg, d["id"]) - 8) < 1e-9
    assert _texts(e, dwg, d["id"]) == ["Ø8"]
    assert d["a"].get("name") and d["a"]["nkind"] in ("edge", "face")


def test_a_dimension_follows_the_hole_when_the_model_moves_it(plate):
    e, studio, dwg, hole, _front, top = plate
    corner = _point(e, dwg, top, "vertex", (0, 0, 10))
    centre = _point(e, dwg, top, "centre", (15, 20, 10))
    e.submit_edit(dwg, {"op": "add_dimension", "dimension": {"type": "lin", "view": top, "orient": "h",
                                                             "pos": [160, 260], "a": {"point": corner},
                                                             "b": {"point": centre}}})
    e.submit_edit(dwg, {"op": "add_dimension", "dimension": {"type": "dia", "view": top, "pos": [190, 230],
                                                             "a": {"circle": 0}}})
    lin, dia = _doc(e, dwg).annots
    assert abs(_value(e, dwg, lin["id"]) - 15) < 1e-9 and abs(_value(e, dwg, dia["id"]) - 8) < 1e-9
    # the Part Studio moves the hole 20 mm along x: both dimensions go with it, found by name
    e.submit_edit(studio, {"op": "set_param", "feature": hole, "key": "sketch", "value": _hole(35.0)})
    out = e.outputs(dwg)
    assert not out.errors, out.errors
    doc = _doc(e, dwg)
    assert abs(_value(e, dwg, lin["id"]) - 35) < 1e-9 and abs(_value(e, dwg, dia["id"]) - 8) < 1e-9
    assert _texts(e, dwg, lin["id"]) == ["35"]
    assert np.allclose(doc.annot(lin["id"])["b"]["p"], (35, 20, 10))
    assert not doc.dimension_errors() and not doc.recovered_dimensions()
    assert not any(a[k].get("lost") for a in doc.annots for k in ("a", "b") if k in a)
    cx, cy, _r = out.snap[top]["circles"][0]
    assert np.allclose(doc.from_paper(doc.view(top), (cx, cy)), doc.project(doc.view(top), (35, 20, 10)))


def test_outputs_snap_is_snap_data_made_plain(plate):
    e, _studio, dwg, _hole_id, front, top = plate
    out = e.outputs(dwg)
    doc = _doc(e, dwg)
    assert set(out.snap) == {front, top}
    for vid in (front, top):
        sd = doc.snap_data(doc.view(vid))
        s = out.snap[vid]
        assert s["points"] == sd["xy"].tolist()
        assert s["centre"] == sd["centre"].tolist()
        assert s["lines"] == [list(a) + list(b) for a, b in zip(sd["LA"].tolist(), sd["LB"].tolist())]
        assert s["circles"] == [list(c) + [r] for c, r in zip(sd["cC"].tolist(), sd["cR"].tolist())]
        assert len(s["points"]) == len(sd["items"]) and len(s["circles"]) == len(sd["circ"])
    assert out.snap[top]["centre"].count(True) >= 1 and out.snap[front]["lines"]
    json.dumps(out.snap, allow_nan=False)
    assert from_wire(to_wire(out)).snap == out.snap


def test_set_dimension_moves_the_text_and_sets_precision_and_override_in_one_undo_step(plate):
    e, _studio, dwg, _hole_id, _front, top = plate
    e.submit_edit(dwg, {"op": "add_dimension", "dimension": {"type": "dia", "view": top, "pos": [190, 230],
                                                             "a": {"circle": 0}}})
    aid = _doc(e, dwg).annots[0]["id"]
    before = json.dumps(e.outputs(dwg).annots)
    e.submit_edit(dwg, {"op": "set_dimension", "id": aid, "pos": [200, 240], "dp": 2})
    a = _doc(e, dwg).annot(aid)
    assert a["pos"] == [200.0, 240.0] and a["dp"] == 2 and _texts(e, dwg, aid) == ["Ø8.00"]
    e.submit_edit(dwg, {"op": "set_dimension", "id": aid, "text": "Ø8 H7"})
    assert _texts(e, dwg, aid) == ["Ø8 H7"]
    e.submit_edit(dwg, {"op": "set_dimension", "id": aid, "text": ""})
    assert _texts(e, dwg, aid) == ["Ø8.00"] and "text" not in _doc(e, dwg).annot(aid)
    e.submit_edit(dwg, {"op": "undo"})
    e.submit_edit(dwg, {"op": "undo"})
    e.submit_edit(dwg, {"op": "undo"})
    assert json.dumps(e.outputs(dwg).annots) == before
    e.submit_edit(dwg, {"op": "undo"})                  # add_dimension was one step too
    assert e.outputs(dwg).annots == []


@pytest.mark.parametrize("dim", [
    {"type": "lin", "view": "nope", "pos": [0, 0], "a": {"point": 0}, "b": {"point": 1}},
    {"type": "slanted", "pos": [0, 0], "a": {"point": 0}},
    {"type": "lin", "pos": [0, 0], "a": {"point": 0}, "b": {"point": 9999}},
    {"type": "lin", "pos": [0, 0], "a": {"point": 0}, "b": {"point": 0}},
    {"type": "lin", "pos": [0, 0], "a": {"point": 0}, "b": {"at": [-500, -500]}},
    {"type": "lin", "pos": [0, 0], "a": {"point": 0}, "b": {"p": [0, 0, 0]}},
    {"type": "lin", "pos": [0, 0], "a": {"point": 0}},
    {"type": "dia", "pos": [0, 0], "a": {"circle": 3}},
    {"type": "rad", "pos": [0, 0], "a": {"point": 0}},
    {"type": "dia", "pos": [0, 0], "a": {"circle": 0}, "dp": 9},
    {"type": "dia", "pos": [0, 0], "a": {"circle": 0}, "orient": "h"},
])
def test_a_bad_dimension_is_refused_with_no_change(plate, dim):
    e, _studio, dwg, _hole_id, _front, top = plate
    dim = dict({"view": top}, **dim)
    with pytest.raises(EngineError):
        e.submit_edit(dwg, {"op": "add_dimension", "dimension": dim})
    assert e.outputs(dwg).annots == []
    views = e.outputs(dwg).views
    e.submit_edit(dwg, {"op": "undo"})                  # a refused edit left no undo step: undo takes the Top view
    assert len(e.outputs(dwg).views) == len(views) - 1


def test_an_angle_between_parallel_lines_and_a_bad_set_dimension_are_refused(plate):
    e, _studio, dwg, _hole_id, front, _top = plate
    lines = e.outputs(dwg).snap[front]["lines"]
    flat = [q for q in lines if abs(q[1] - q[3]) < 1e-9]
    (l1, l2) = flat[:2]
    with pytest.raises(EngineError, match="parallel"):
        e.submit_edit(dwg, {"op": "add_dimension", "dimension": {
            "type": "angle", "view": front, "pos": [150, 80], "a": {"at": l1[:2]}, "b": {"at": l1[2:]},
            "c": {"at": l2[:2]}, "d": {"at": l2[2:]}}})
    for bad in ({"id": "D99", "pos": [0, 0]}, {"id": front, "pos": [0, 0]}):
        with pytest.raises(EngineError, match="no dimension"):
            e.submit_edit(dwg, dict(bad, op="set_dimension"))
    assert e.outputs(dwg).annots == []
