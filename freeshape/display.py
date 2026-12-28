"""Display mesh blobs (FSM1): one self-contained binary block for one `MeshOut`, and the key a server files it under.

Layout (all little-endian): magic `FSM1`, u32 header length, a JSON header, zero padding to a multiple of 8, then
each array's bytes in header order, every array starting on a multiple of 8. The header lists `{name, dtype,
shape}` per array and is a few hundred bytes whatever the mesh holds: `edge_polys` (one (k, 3) polyline per
edge) is packed as `edge_points` (all points, end to end) plus `edge_offsets` (edge i is
`edge_points[edge_offsets[i]:edge_offsets[i + 1]]`), so the header does not grow with the edge count.

`mesh_key` names a mesh without the mesh: geometry hash, the model size it is meshed at, and the format version.
"""
import hashlib
import json
import struct

import numpy as np

from .engine.contract import MeshOut

MAGIC = b"FSM1"
FORMAT_VERSION = 1       # bump when the layout or what the arrays mean changes: it is part of `mesh_key`

_ALIGN = 8
# (name, dtype, trailing shape) of the arrays that are a MeshOut field of the same name
_ARRAYS = (
    ("verts", "<f4", (3,)),
    ("normals", "<f4", (3,)),
    ("tris", "<u4", (3,)),
    ("tri_face", "<i4", ()),
    ("vertices", "<f4", (3,)),
    ("face_ranges", "<u4", (2,)),
)


def _pad(n):
    return -n % _ALIGN


def _packed(mesh):
    """[(name, array)] in blob order: the MeshOut arrays, then the packed edges."""
    out = []
    for name, dtype, tail in _ARRAYS:
        a = np.asarray(getattr(mesh, name), dtype=dtype)
        out.append((name, a.reshape((-1,) + tail)))
    polys = [np.asarray(p, dtype="<f4").reshape(-1, 3) for p in mesh.edge_polys]
    counts = np.fromiter((len(p) for p in polys), dtype="<u4", count=len(polys))
    offsets = np.concatenate(([0], np.cumsum(counts, dtype=np.uint64))).astype("<u4")
    points = np.concatenate(polys) if polys else np.zeros((0, 3), "<f4")
    out.append(("edge_points", points))
    out.append(("edge_offsets", offsets))
    return out


def encode_mesh(mesh: MeshOut) -> bytes:
    arrays = _packed(mesh)
    header = json.dumps({"version": FORMAT_VERSION,
                         "arrays": [{"name": n, "dtype": a.dtype.str, "shape": list(a.shape)} for n, a in arrays]},
                        separators=(",", ":")).encode()
    head = MAGIC + struct.pack("<I", len(header)) + header
    parts = [head, b"\0" * _pad(len(head))]
    for _, a in arrays:
        raw = np.ascontiguousarray(a).tobytes()
        parts += [raw, b"\0" * _pad(len(raw))]
    return b"".join(parts)


def decode_mesh(data) -> MeshOut:
    """The MeshOut an `encode_mesh` block holds. Raises ValueError for anything else."""
    data = bytes(data)
    if data[:4] != MAGIC or len(data) < 8:
        raise ValueError("not an FSM1 mesh block")
    (hlen,) = struct.unpack_from("<I", data, 4)
    try:
        header = json.loads(data[8:8 + hlen])
        specs = header["arrays"]
    except (ValueError, KeyError, TypeError) as e:
        raise ValueError(f"bad FSM1 header: {e}") from None
    if header.get("version") != FORMAT_VERSION:
        raise ValueError(f"unsupported FSM1 version {header.get('version')!r}")
    pos = 8 + hlen
    pos += _pad(pos)
    got = {}
    for s in specs:
        dtype = np.dtype(s["dtype"])
        shape = tuple(s["shape"])
        n = int(np.prod(shape, dtype=np.int64)) * dtype.itemsize
        if pos + n > len(data):
            raise ValueError("FSM1 block is truncated")
        got[s["name"]] = np.frombuffer(data, dtype, count=n // dtype.itemsize, offset=pos).reshape(shape).copy()
        pos += n + _pad(n)
    pts, off = got["edge_points"], got["edge_offsets"]
    return MeshOut(
        verts=got["verts"], normals=got["normals"], tris=got["tris"], tri_face=got["tri_face"],
        edge_polys=[pts[off[i]:off[i + 1]] for i in range(len(off) - 1)],
        vertices=got["vertices"],
        face_ranges=[(int(a), int(b)) for a, b in got["face_ranges"]])


def mesh_key(geometry_hash: str, model_diag) -> str:
    """sha256 hex naming the display mesh of one geometry at one model size. `model_diag` is `Encoder.model_diag`
    as it is (already rounded to a step; None for a model with no extent), so a display mesh is the mesh the
    ordinary outputs hold."""
    diag = "none" if model_diag is None else repr(float(model_diag))
    text = f"{FORMAT_VERSION}\0{geometry_hash}\0{diag}"
    return hashlib.sha256(text.encode()).hexdigest()
