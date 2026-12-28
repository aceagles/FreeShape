"""A Part Studio's display manifest (I1.2): `Engine.display(tab, known)` gives the studio with every part placed and
named by mesh key, plus an FSM1 block for each mesh key the caller does not hold."""
import json
import os
import struct
import sys
import base64

import numpy as np
import pytest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox  # noqa: E402
from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt, gp_Trsf, gp_Vec  # noqa: E402
from OCP.TopLoc import TopLoc_Location  # noqa: E402

from freeshape.display import decode_mesh, mesh_key  # noqa: E402
from freeshape.engine import InProcessEngine, ProcessEngine  # noqa: E402
from freeshape.engine.contract import DisplayPart, StudioDisplay, StudioOutputs  # noqa: E402
from freeshape.engine.encode import Encoder  # noqa: E402
from freeshape.engine.wire import to_wire  # noqa: E402
from tests.fixtures import repeated_parts as RP  # noqa: E402

PARTS, SHAPES = 240, 12


def _import(engine, tab, path):
    """Add an Import feature of the STEP at `path` to studio `tab`."""
    f = {"id": "F1", "type": "import", "name": "Import 1", "suppressed": False,
         "params": {"data": base64.b64encode(open(path, "rb").read()).decode(), "filename": "repeated.step"}}
    engine.submit_edit(tab, {"op": "add_feature", "feature": f})


@pytest.fixture(scope="module")
def studio(tmp_path_factory):
    """(engine, tab) holding the 240-part fixture, in an engine made with placed=False (the desktop's)."""
    path = RP.build(tmp_path_factory.mktemp("display") / "repeated.step")
    e = InProcessEngine()
    tab = e.new_tab("studio")
    _import(e, tab, path)
    yield e, tab
    e.close()


def _moved(points, loc):
    """`points` placed by `loc` as kernel.moved_mesh places a copy's mesh."""
    if loc is None:
        return np.asarray(points, np.float32)
    M = np.asarray(loc, float)
    return (np.asarray(points, float) @ M[:3, :3].T + M[:3, 3]).astype(np.float32)


def test_display_names_12_meshes_for_240_parts_and_sends_only_unknown_ones(studio):
    e, tab = studio
    out, blocks = e.display(tab, set())
    assert isinstance(out, StudioDisplay) and isinstance(out, StudioOutputs)
    assert len(out.parts) == PARTS and all(isinstance(p, DisplayPart) for p in out.parts)
    keys = {p.mesh for p in out.parts}
    assert len(keys) == SHAPES
    assert len({p.group for p in out.parts}) == SHAPES
    assert set(blocks) == keys
    assert all(p.tris > 0 for p in out.parts)
    again, none = e.display(tab, keys)
    assert none == {}
    assert [(p.id, p.mesh, p.hash, p.tris) for p in again.parts] == [(p.id, p.mesh, p.hash, p.tris) for p in out.parts]


def test_mesh_key_is_the_group_at_the_model_size(studio):
    e, tab = studio
    out, _ = e.display(tab, set())
    for p in out.parts:
        assert p.mesh == mesh_key(p.group, e.encoder.model_diag)
        assert p.loc is not None             # every copy in the fixture is a move: placed


def test_known_keys_are_not_tessellated(studio):
    e, tab = studio
    saved = e.encoder
    try:
        # An encoder with empty caches, so any tessellation counts. The keys it will compute are read first, with
        # no meshing in between: a BREP hash depends on the TShapes' Checked flag, which meshing changes, so keys
        # taken before some other meshing need not match.
        fresh = e.encoder = Encoder()
        parts = list(e._tabs[tab].doc.state.parts.values())
        fresh.set_model([p.shape for p in parts])
        keys = {mesh_key(fresh.base(p.shape.Located(TopLoc_Location()))[1], fresh.model_diag) for p in parts}
        assert len(keys) == SHAPES
        out, blocks = e.display(tab, keys)
        assert blocks == {} and len(out.parts) == PARTS
        assert fresh.meshes_built == 0
        assert {p.mesh for p in out.parts} == keys
        assert all(p.tris == 0 for p in out.parts)      # never meshed by this encoder: not counted
    finally:
        e.encoder = saved
    keys = {p.mesh for p in e.display(tab, set())[0].parts}
    before = e.encoder.meshes_built          # the warm encoder too: known keys cost nothing
    _, blocks = e.display(tab, keys)
    assert blocks == {} and e.encoder.meshes_built == before


def test_placed_display_mesh_is_the_ordinary_mesh_for_every_part(studio):
    e, tab = studio
    out, blocks = e.display(tab, set())
    plain = {p.id: p for p in e.outputs(tab).parts}
    assert not e.encoder.placed and len(plain) == PARTS
    meshes = {k: decode_mesh(b) for k, b in blocks.items()}
    for p in out.parts:
        m, ref = meshes[p.mesh], plain[p.id].mesh
        assert plain[p.id].loc is None       # the ordinary outputs are unchanged: placed off, parts as they sit
        for name in ("verts", "vertices"):
            got = _moved(getattr(m, name), p.loc)
            assert got.shape == getattr(ref, name).shape
            assert np.max(np.abs(got - getattr(ref, name))) <= 1e-6, (p.id, name)
        assert np.array_equal(m.tris, ref.tris)
        lo, hi = np.asarray(p.bbox[0]), np.asarray(p.bbox[1])
        v = ref.verts
        assert np.all(v >= lo - 1e-3) and np.all(v <= hi + 1e-3), p.id


def _slots(node, out):
    if isinstance(node, dict):
        if node.get("$") in ("bytes", "ndarray"):
            out.append((node["$"], node["len"]))
        for v in node.values():
            _slots(v, out)
    elif isinstance(node, list):
        for v in node:
            _slots(v, out)
    return out


def test_display_carries_no_brep(studio):
    e, tab = studio
    out, _ = e.display(tab, set())
    data = to_wire(out)
    (hlen,) = struct.unpack_from("<I", data, 4)
    slots = _slots(json.loads(data[8:8 + hlen])["root"], [])
    assert not [s for s in slots if s[1] > 1024], slots
    assert not hasattr(out.parts[0], "brep")
    assert len(data) < 0.05 * len(to_wire(e.outputs(tab)))


def test_mirrored_copy_is_its_own_geometry():
    with InProcessEngine() as e:
        tab = e.new_tab("studio")
        studio = e._tabs[tab]
        studio.sync()
        st = studio.doc.state
        box = BRepPrimAPI_MakeBox(4.0, 5.0, 6.0).Shape()
        move, mirror = gp_Trsf(), gp_Trsf()
        move.SetTranslation(gp_Vec(20.0, 0.0, 0.0))
        mirror.SetMirror(gp_Ax2(gp_Pnt(-10.0, 0.0, 0.0), gp_Dir(1.0, 0.0, 0.0)))
        st.new_part(box.Located(TopLoc_Location(move)), "F1")
        st.new_part(box.Located(TopLoc_Location(mirror)), "F1")
        plain = e.outputs(tab).parts
        out, blocks = e.display(tab, set())
    moved, mirrored = out.parts
    assert moved.loc is not None and moved.group != moved.hash
    assert mirrored.loc is None and mirrored.group == mirrored.hash == plain[1].hash
    assert moved.mesh != mirrored.mesh and set(blocks) == {moved.mesh, mirrored.mesh}
    m = decode_mesh(blocks[mirrored.mesh])
    assert np.max(np.abs(m.verts - plain[1].mesh.verts)) <= 1e-6
    assert mirrored.bbox[1][0] < 0           # where the mirror put it, not where the box was made


def test_display_through_a_worker(tmp_path):
    path = RP.build(tmp_path / "small.step", shapes=2, copies=3)
    e = ProcessEngine()
    try:
        tab = e.new_tab("studio")
        _import(e, tab, path)
        out, blocks = e.display(tab, set())
        assert isinstance(out, StudioDisplay) and len(out.parts) == 6
        keys = {p.mesh for p in out.parts}
        assert len(keys) == 2 and set(blocks) == keys
        assert all(decode_mesh(b).tris.shape[0] > 0 for b in blocks.values())
        again, none = e.display(tab, keys)
        assert none == {} and [p.mesh for p in again.parts] == [p.mesh for p in out.parts]
        assert e.outputs(tab).parts[0].brep          # the ordinary outputs still carry BREP
    finally:
        e.close()
