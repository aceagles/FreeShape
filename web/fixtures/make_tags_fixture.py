"""Record one payload that holds every tag of the engine wire format, for the client's decoder tests (FS-78).

    both fs_py web/fixtures/make_tags_fixture.py            (writes the two files below)
    both fs_py web/fixtures/make_tags_fixture.py --check    (rebuilds in memory, fails if the files differ)

Writes, next to this script:
    tags.fsw            `to_wire(sample())`: plain data and one contract dataclass, with every tag in it
    tags.expected.json  the tags the header holds, and the values the Vitest decoder test compares with

This is what keeps the TypeScript decoder (web/src/wire/decode.ts) in step with the Python writer
(freeshape/engine/wire.py). tests/test_wire_web_fixtures.py fails when wire.py knows a tag that `sample()` lacks, and
when the committed files are not what the writer gives now; the Vitest test decodes the committed file, so a tag the
decoder lacks fails there. To add a tag: add it to wire.py, add a value that uses it to `sample()`, run this script,
and teach decode.ts to read it.

Needs numpy and freeshape/engine/contract.py only (no OpenCascade), so the bytes are the same on every OCP build.
"""
import json
import os
import struct
import sys

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, "..", ".."))
sys.path.insert(0, ROOT)

FSW = os.path.join(HERE, "tags.fsw")
EXPECTED = os.path.join(HERE, "tags.expected.json")


def sample():
    """One value per tag. `mesh` and `names` are each held more than once, as the placed copies of a part hold them:
    the writer sends the first as a "share" and the others as a "ref". `outer` is shared and holds the shared `names`."""
    from freeshape.engine import contract
    mesh = contract.MeshOut(
        verts=np.array([[0, 0, 0], [1, 0, 0], [0, 1, 0]], dtype="<f4"),
        normals=np.array([[0, 0, 1], [0, 0, 1], [0, 0, 1]], dtype="<f4"),
        tris=np.array([[0, 1, 2]], dtype="<u4"),
        tri_face=np.array([1], dtype="<i4"),
        edge_polys=[np.array([[0, 0, 0], [1, 0, 0]], dtype="<f4")],
        vertices=np.array([[0, 0, 0], [1, 0, 0], [0, 1, 0]], dtype="<f4"),
        face_ranges=[(0, 1)])
    names = {"face": {1: "Face1"}, "edge": {1: "Edge1", 2: "Edge2"}, "vertex": {}}
    outer = {"names": names, "label": "outer"}
    return {
        "tuple": (1, "a", None),
        "set": {7},
        "frozenset": frozenset({"x"}),
        "dict": {1: "one", (2, 3): "pair"},
        "int": [2 ** 60, -(2 ** 60)],
        "float": [float("nan"), float("inf"), float("-inf")],
        "bytes": b"FreeShape",
        "ndarray": np.arange(6, dtype="<f8").reshape(2, 3),
        "npscalar": [np.float32(1.5), np.int32(-4)],
        "meshes": [mesh, mesh, mesh],
        "names": [names, names],
        "outers": [outer, outer],
    }


def count_tags(node, out):
    """How many nodes of each tag the header holds under `node`."""
    if isinstance(node, dict):
        if "$" in node:
            out[node["$"]] = out.get(node["$"], 0) + 1
        for v in node.values():
            count_tags(v, out)
    elif isinstance(node, list):
        for v in node:
            count_tags(v, out)
    return out


def header(data):
    (hlen,) = struct.unpack_from("<I", data, 4)
    return json.loads(data[8:8 + hlen])


def build():
    from freeshape.engine import wire
    data = wire.to_wire(sample())
    back = wire.from_wire(data)
    assert back["meshes"][0] is back["meshes"][2] and back["names"][0] is back["outers"][1]["names"]
    return data, {"tags": count_tags(header(data)["root"], {})}


def main():
    data, expected = build()
    text = json.dumps(expected, indent=1, sort_keys=True) + "\n"
    if "--check" in sys.argv:
        with open(FSW, "rb") as fh:
            same = fh.read() == data
        with open(EXPECTED) as fh:
            same = same and fh.read() == text
        print("fixture matches" if same else "fixture DIFFERS")
        return 0 if same else 1
    with open(FSW, "wb") as fh:
        fh.write(data)
    with open(EXPECTED, "w") as fh:
        fh.write(text)
    print(f"wrote {FSW} ({len(data)} bytes) and {EXPECTED}")
    print(text, end="")
    return 0


if __name__ == "__main__":
    sys.exit(main())
