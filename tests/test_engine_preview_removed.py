"""FS-78: a preview of a feature that takes material away carries that material (`StudioOutputs.removed`), so the
Browser client can draw it as the desktop's red cut ghost (#57). Only a removing feature's preview has one."""
import math
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import numpy as np  # noqa: E402
import pytest  # noqa: E402
from conftest import add, block_doc, region_refs, sketch_feature  # noqa: E402

from freeshape import dialog_schema as DSC  # noqa: E402
from freeshape.engine import InProcessEngine  # noqa: E402
from freeshape.engine.wire import from_wire, to_wire  # noqa: E402

R, DEPTH, H = 3.0, 4.0, 10.0


@pytest.fixture
def studio(tmp_path):
    """A 20 x 20 x 10 block standing on Top (z 0..10), a circle sketched at its centre on Top and a point sketch there, open in
    an in-process engine: (engine, tab, circle sketch id, point sketch id, the circle's region refs)."""
    doc = block_doc(w=20, d=20, h=H)
    cid = sketch_feature(doc, lambda s: s.add_circle(s.add_point(10, 10), R))
    pid = sketch_feature(doc, lambda s: s.add_point_entity(s.add_point(10, 10)))
    regions = region_refs(doc, cid)
    path = str(tmp_path / "cut.fshape")
    doc.save(path)
    with InProcessEngine() as e:
        yield e, e.open_tab(path), cid, pid, regions


def _span(mesh, axis):
    v = np.asarray(mesh.verts, float)[:, axis]
    return float(v.min()), float(v.max())


def _volume(mesh):
    """The volume a closed triangle mesh holds (divergence theorem)."""
    v = np.asarray(mesh.verts, float)
    t = np.asarray(mesh.tris, int)
    a, b, c = v[t[:, 0]], v[t[:, 1]], v[t[:, 2]]
    return abs(float(np.einsum("ij,ij->i", a, np.cross(b, c)).sum()) / 6.0)


def test_which_features_remove_material():
    assert DSC.removes_material("hole", {})
    assert DSC.removes_material("extrude", {"op": "remove"}) and DSC.removes_material("revolve", {"op": "intersect"})
    assert DSC.removes_material("boolean", {"op": "subtract"}) and not DSC.removes_material("boolean", {"op": "union"})
    assert not DSC.removes_material("extrude", {"op": "add"}) and not DSC.removes_material("fillet", {})


def test_an_extrude_remove_preview_carries_the_material_it_cuts(studio):
    e, tab, _cid, _pid, regions = studio
    got = e.preview(tab, None, "extrude", {"regions": regions, "faces": [], "end": "blind", "depth": DEPTH,
                                           "flip": True, "op": "remove"})
    assert got["ok"], got["error"]
    gone = got["outputs"].removed
    assert gone is not None and len(gone.tris) > 0
    lo, hi = _span(gone, 2)                         # from the block's bottom face (on Top) up into it, as deep as the cut
    assert abs(lo) < 1e-3 and abs(hi - DEPTH) < 1e-3
    assert abs(_volume(gone) - math.pi * R * R * DEPTH) < 0.05 * math.pi * R * R * DEPTH
    assert all(abs(a - 10) <= R + 1e-3 for axis in (0, 1) for a in _span(gone, axis))


def test_a_hole_preview_carries_the_hole(studio):
    e, tab, _cid, pid, _regions = studio
    got = e.preview(tab, None, "hole", {"sketch": pid, "standard": "custom", "diameter": 6.0, "end": "through",
                                        "style": "simple"})
    assert got["ok"], got["error"]
    gone = got["outputs"].removed
    assert gone is not None
    lo, hi = _span(gone, 2)                         # right through the block
    assert abs(lo) < 1e-3 and abs(hi - H) < 1e-3
    assert abs(_volume(gone) - math.pi * 9.0 * H) < 0.05 * math.pi * 9.0 * H


def test_an_extrude_add_preview_and_committed_outputs_carry_none(studio):
    e, tab, _cid, _pid, regions = studio
    got = e.preview(tab, None, "extrude", {"regions": regions, "faces": [], "end": "blind", "depth": DEPTH,
                                           "op": "add"})
    assert got["ok"], got["error"]
    assert got["outputs"].removed is None
    assert e.outputs(tab).removed is None


def test_a_removing_feature_that_fails_carries_none(studio):
    e, tab, *_ = studio
    got = e.preview(tab, None, "boolean", {"op": "subtract", "tools": [], "targets": []})
    assert not got["ok"] and got["outputs"] is not None and got["outputs"].removed is None


def test_removed_travels_on_the_wire(studio):
    e, tab, _cid, _pid, regions = studio
    out = e.preview(tab, None, "extrude", {"regions": regions, "faces": [], "end": "blind", "depth": DEPTH,
                                           "flip": True, "op": "remove"})["outputs"]
    back = from_wire(to_wire(out))
    assert np.array_equal(back.removed.verts, out.removed.verts)
    assert np.array_equal(back.removed.tris, out.removed.tris) and back.removed.tris.dtype == np.uint32


# ---- FS-78 item 22: a Chamfer and a Fillet cut inside the part they change, so their preview carries the cut too
@pytest.fixture
def step_block(tmp_path):
    """A 20 x 20 x 10 block with a 10 x 20 step 10 higher on its x 0..10 half (an L in section), open in an in-process
    engine: (engine, tab, ref of the vertical edge at x 20 y 0 (convex), ref of the edge along Y where the step
    meets the lower top (concave))."""
    from conftest import both, centre_near, edge_refs, line_along, only_part, rect_lines
    doc = block_doc(w=20, d=20, h=H)
    sid = sketch_feature(doc, lambda s: rect_lines(s, 0, 0, 10, 20))
    add(doc, "extrude", regions=region_refs(doc, sid), depth=2 * H, op="add")
    part = only_part(doc)
    convex = edge_refs(part, both(line_along((0, 0, 1)), centre_near((20, 0, H / 2))), expect=1)
    concave = edge_refs(part, both(line_along((0, 1, 0)), centre_near((10, 10, H))), expect=1)
    path = str(tmp_path / "step.fshape")
    doc.save(path)
    with InProcessEngine() as e:
        yield e, e.open_tab(path), convex, concave


def test_a_chamfer_preview_carries_the_corner_it_cuts(step_block):
    e, tab, convex, _concave = step_block
    got = e.preview(tab, None, "chamfer", {"edges": convex, "distance": 2.0})
    assert got["ok"], got["error"]
    gone = got["outputs"].removed
    assert gone is not None
    assert abs(_volume(gone) - 0.5 * 2 * 2 * H) < 1e-3          # a 2 x 2 right triangle along the 10 mm edge
    assert _span(gone, 0)[0] > 18 - 1e-3 and _span(gone, 1)[1] < 2 + 1e-3


def test_a_fillet_preview_carries_what_a_convex_edge_loses_and_none_for_a_concave_one(step_block):
    e, tab, convex, concave = step_block
    got = e.preview(tab, None, "fillet", {"edges": convex, "radius": 2.0})
    assert got["ok"], got["error"]
    gone = got["outputs"].removed
    assert gone is not None
    want = (4 - math.pi) * H                                    # the square corner less the quarter disc
    assert abs(_volume(gone) - want) < 0.05 * want
    got = e.preview(tab, None, "fillet", {"edges": concave, "radius": 2.0})
    assert got["ok"], got["error"]
    assert got["outputs"].removed is None                       # it only adds material


def test_a_chamfer_too_big_to_build_carries_none(step_block):
    e, tab, convex, _concave = step_block
    got = e.preview(tab, None, "chamfer", {"edges": convex, "distance": 500.0})
    assert not got["ok"] and got["outputs"] is not None and got["outputs"].removed is None
