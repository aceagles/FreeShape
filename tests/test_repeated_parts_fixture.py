"""The generated repeated-parts assembly (tests/fixtures/repeated_parts.py): 12 shapes x 20 placed copies."""
import base64
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from freeshape import blobstore
from freeshape.document import Document
from tests.fixtures import repeated_parts as RP

DEFLECTION = 0.01       # mm, one fixed BRepMesh linear deflection (angular 0.5 rad) for the triangle counts


def _imported(path):
    doc = Document()
    f = doc.make_feature("import")
    with open(path, "rb") as fh:
        f["params"] = {"data": base64.b64encode(fh.read()).decode(), "filename": "repeated.step"}
    doc.add_feature(f)
    assert not doc.errors, doc.errors
    return doc


def _unplaced(shape):
    return shape.Located(type(shape.Location())())


def test_import_gives_240_parts_from_12_shapes(tmp_path):
    t0 = time.time()
    path = RP.build(tmp_path / "repeated.step")
    built = time.time() - t0
    print(f"fixture build: {built:.2f} s")
    assert built < 20
    doc = _imported(path)
    parts = list(doc.state.parts.values())
    assert len(parts) == 240
    assert len({blobstore.geometry_key(_unplaced(p.shape)) for p in parts}) == 12


def test_same_seed_same_bytes(tmp_path):
    # other builds first, so the writer's process-wide counters are well past their starting values
    RP.build(tmp_path / "warm1.step", shapes=3, copies=7, seed=9)
    RP.build(tmp_path / "warm2.step", shapes=5, copies=20, seed=2)
    a = RP.build(tmp_path / "a.step", seed=3)
    RP.build(tmp_path / "warm3.step", shapes=12, copies=20, seed=4)
    b = RP.build(tmp_path / "b.step", seed=3)
    assert open(a, "rb").read() == open(b, "rb").read()


def test_triangle_counts_span_10x():
    from OCP.BRepMesh import BRepMesh_IncrementalMesh
    from OCP.BRep import BRep_Tool
    from OCP.TopLoc import TopLoc_Location
    from freeshape import kernel as K
    counts = []
    for s in RP.solids():
        BRepMesh_IncrementalMesh(s, DEFLECTION, False, 0.5, True)
        n = 0
        for f in K.faces(s):
            tri = BRep_Tool.Triangulation_s(f, TopLoc_Location())
            n += tri.NbTriangles() if tri is not None else 0
        counts.append(n)
    print("triangles per shape:", counts)
    assert max(counts) >= 10 * min(counts)


def test_spacing_between_copy_0_and_1(tmp_path):
    from freeshape import kernel as K
    doc = _imported(RP.build(tmp_path / "r.step", shapes=2, copies=2))
    cs = []
    for p in doc.state.parts.values():
        props = K.mass_props(p.shape)
        cs.append(props["centroid"])
    d = sum((a - b) ** 2 for a, b in zip(cs[0], cs[1])) ** 0.5
    assert abs(d - RP.spacing()) < 1e-6
