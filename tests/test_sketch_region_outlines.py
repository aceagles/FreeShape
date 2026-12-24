"""FS-78: a published sketch carries each region's outline, so a viewer can draw and pick every region the
splitter makes, including the pieces that crossing curves cut out (the browser client could only rebuild
regions bounded by one closed loop of the sketch, so a ring cut by a line or two overlapping profiles had
no shape there and could not be picked)."""
import math

import numpy as np

from conftest import TOP
from freeshape import kernel as K
from freeshape.document import Document
from freeshape.engine import InProcessEngine
from freeshape.sketch import Sketch


def _mic_clip() -> Sketch:
    """The "Mic Clip" sketch from the feedback: two tall quadrilaterals, a ring of two concentric circles
    that crosses both, its inner circle tangent to one side of each, and a small circle cut by a side."""
    pts = {
        "p2": [-2.69174604156442, 12.085515108965224], "p4": [-4.6439121002879284, 11.65071897378457],
        "p6": [-1.9521660587235088, -0.4347961351806487], "p10": [0.9164557555684415, 12.829644588799365],
        "p11": [0.7350348722705419, 0.13185705192272104], "p13": [2.7348307680623165, 0.10328477216873438],
        "p15": [2.9162516513611445, 12.801072309039872], "p18": [0.7451576607757314, 0.8403588262653771],
        "p21": [-0.6281270242975757, 9.719976594651895],
    }
    line = lambda a, b: {"type": "line", "p1": a, "p2": b, "construction": False}
    circle = lambda c, r: {"type": "circle", "c": c, "r": r, "construction": False}
    ents = {
        "l3": line("origin", "p2"), "l5": line("p2", "p4"), "l7": line("p4", "p6"), "l9": line("p6", "origin"),
        "l12": line("p10", "p11"), "l14": line("p11", "p13"), "l16": line("p13", "p15"), "l30": line("p10", "p15"),
        "c19": circle("p18", 0.7085740858226107), "c22": circle("p21", 2.25), "c24": circle("p21", 1.5),
    }
    return Sketch.from_dict({"points": pts, "entities": ents, "constraints": []})


def _area_centroid(loop):
    """Signed area and centroid of a closed [u, v] loop (shoelace)."""
    p = np.asarray(loop, float)
    q = np.roll(p, -1, axis=0)
    f = p[:, 0] * q[:, 1] - q[:, 0] * p[:, 1]
    a = f.sum() / 2
    return a, ((p[:, 0] + q[:, 0]) * f).sum() / (6 * a), ((p[:, 1] + q[:, 1]) * f).sum() / (6 * a)


def _outline_area_centroid(loops):
    """Area and centroid of an outline: the outer loop less its holes."""
    parts = [_area_centroid(l) for l in loops]
    a = abs(parts[0][0]) - sum(abs(p[0]) for p in parts[1:])
    cx = (abs(parts[0][0]) * parts[0][1] - sum(abs(p[0]) * p[1] for p in parts[1:])) / a
    cy = (abs(parts[0][0]) * parts[0][2] - sum(abs(p[0]) * p[2] for p in parts[1:])) / a
    return a, cx, cy


def test_every_region_of_crossing_profiles_has_an_outline_that_matches_it():
    plane = K.std_plane("Top")
    regions = K.sketch_regions(plane, _mic_clip().curves())
    assert len(regions) == 9                  # 2 cut quads, 4 ring pieces, the inner disc, 2 halves of the small circle
    for f in regions:
        info = K.face_info(f)
        loops = K.region_outline(plane, f)
        assert loops and all(len(l) >= 3 for l in loops)
        assert len(loops) == K.face_loops(f)
        a, cu, cv = _outline_area_centroid(loops)
        assert math.isclose(a, info["area"], rel_tol=0.02), (a, info["area"])
        u, v = plane.to_local(info["c"])
        assert math.hypot(cu - u, cv - v) < 0.02 * math.sqrt(info["area"]) + 1e-6


def test_a_published_sketch_carries_one_outline_per_region(tmp_path):
    doc = Document()
    f = doc.make_feature("sketch")
    f["params"].update(plane=TOP, sketch=_mic_clip().to_dict())
    doc.add_feature(f)
    assert not doc.errors.get(f["id"])
    path = str(tmp_path / "mic.fshape")
    doc.save(path)
    eng = InProcessEngine()
    try:
        out = eng.outputs(eng.open_tab(path))
        (sk,) = out.sketches
        assert len(sk.regions) == 9 and len(sk.outlines) == len(sk.regions)
        for r, loops in zip(sk.regions, sk.outlines):
            a, _, _ = _outline_area_centroid(loops)
            assert math.isclose(a, r["area"], rel_tol=0.02)
            assert all(isinstance(c, float) for l in loops for p in l for c in p)
    finally:
        eng.close()
