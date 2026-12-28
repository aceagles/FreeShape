"""FSM1 mesh blobs and the mesh key (I1.1)."""
import json
import os
import struct
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

import numpy as np  # noqa: E402
import pytest  # noqa: E402
from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox  # noqa: E402
from OCP.gp import gp_Trsf, gp_Vec  # noqa: E402
from OCP.TopLoc import TopLoc_Location  # noqa: E402

from freeshape import display  # noqa: E402
from freeshape.display import decode_mesh, encode_mesh, mesh_key  # noqa: E402
from freeshape.engine.contract import MeshOut  # noqa: E402
from freeshape.engine.encode import Encoder  # noqa: E402


def _mesh(edges, seed=0):
    rng = np.random.default_rng(seed)
    n = 50
    polys = [rng.random((int(rng.integers(0, 6)), 3)).astype(np.float32) for _ in range(edges)]
    return MeshOut(
        verts=rng.random((n, 3)).astype(np.float32), normals=rng.random((n, 3)).astype(np.float32),
        tris=rng.integers(0, n, (30, 3)).astype(np.uint32), tri_face=rng.integers(1, 5, 30).astype(np.int32),
        edge_polys=polys, vertices=rng.random((7, 3)).astype(np.float32),
        face_ranges=[(0, 10), (10, 20), (20, 30)])


def _same(a, b):
    for name in ("verts", "normals", "tris", "tri_face", "vertices"):
        x, y = getattr(a, name), getattr(b, name)
        assert x.dtype == y.dtype and np.array_equal(x, y), name
    assert len(a.edge_polys) == len(b.edge_polys)
    for p, q in zip(a.edge_polys, b.edge_polys):
        assert q.dtype == np.float32 and np.array_equal(p, q)
    assert [tuple(r) for r in a.face_ranges] == list(b.face_ranges)


@pytest.mark.parametrize("edges", [0, 1, 10_000])
def test_decode_of_encode_is_the_mesh(edges):
    m = _mesh(edges)
    blob = encode_mesh(m)
    assert blob[:4] == b"FSM1"
    _same(m, decode_mesh(blob))


def test_header_stays_small_for_10000_edges():
    blob = encode_mesh(_mesh(10_000))
    (hlen,) = struct.unpack_from("<I", blob, 4)
    assert hlen < 2048
    assert json.loads(blob[8:8 + hlen])["version"] == display.FORMAT_VERSION


def test_decode_rejects_other_bytes():
    with pytest.raises(ValueError):
        decode_mesh(b"nope")
    with pytest.raises(ValueError):
        decode_mesh(encode_mesh(_mesh(3))[:-40])


def test_a_real_mesh_round_trips():
    enc = Encoder()
    shape = BRepPrimAPI_MakeBox(10, 20, 30).Shape()
    _, digest = enc.brep(shape)
    _same(enc.mesh(shape, digest), decode_mesh(encode_mesh(enc.mesh(shape, digest))))


# ------------------------------------------------------------------ mesh_key

def _box(x=10.0):
    return BRepPrimAPI_MakeBox(x, 20.0, 30.0).Shape()


def _placed(shape, dx):
    t = gp_Trsf()
    t.SetTranslation(gp_Vec(dx, 0.0, 0.0))
    return shape.Located(TopLoc_Location(t))


def _key(enc, shape):
    _, digest = enc.base(shape)
    return mesh_key(digest, enc.model_diag)


def test_placed_copies_share_a_key_and_model_sizes_differ():
    base = _box()
    a, b = _placed(base, 0), _placed(base, 500)
    enc = Encoder()
    enc.set_model([a, b])
    ka, kb = _key(enc, a.Located(TopLoc_Location())), _key(enc, b.Located(TopLoc_Location()))
    assert ka == kb and len(ka) == 64
    big = Encoder()
    big.set_model([_box(5000.0)])
    assert _key(big, base) != ka


def test_key_depends_on_geometry_and_format_version(monkeypatch):
    assert mesh_key("a" * 64, 8.0) != mesh_key("b" * 64, 8.0)
    k = mesh_key("a" * 64, None)
    monkeypatch.setattr(display, "FORMAT_VERSION", display.FORMAT_VERSION + 1)
    assert mesh_key("a" * 64, None) != k


def test_keys_follow_the_diag_steps_as_they_are_today():
    """Growing a model within one _DIAG_STEPS step keeps every key; crossing a step changes them."""
    part = _box()
    enc = Encoder()
    enc.set_model([_box(1000.0)])
    first, diag = _key(enc, part), enc.model_diag
    enc.set_model([_box(1003.0)])                      # ~0.3% bigger: the same step
    assert enc.model_diag == diag and _key(enc, part) == first
    enc.set_model([_box(1400.0)])                      # ~40% bigger: past a step of 2**(1/4)
    assert enc.model_diag != diag and _key(enc, part) != first
