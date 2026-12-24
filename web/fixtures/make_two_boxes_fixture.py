"""Record the outputs of a Part Studio that imported a STEP of two solids, for the client's decoder tests (FS-78).

    both fs_py web/fixtures/make_two_boxes_fixture.py            (writes the two files below)
    both fs_py web/fixtures/make_two_boxes_fixture.py --check    (rebuilds in memory, fails if the files differ)

Writes, next to this script:
    two_boxes.outputs.fsw    the outputs of a new Part Studio after importing web/e2e/fixtures/two_boxes.step
    two_boxes.expected.json  what the Vitest decoder test compares with

The two solids name their faces, edges and vertices alike, so the encoder hands both parts ONE name dict
(encode.Encoder.names) and the wire writes it once: a "share" node in the first part and a "ref" node in the second.
A decoder without those two tags cannot read any imported STEP with two like-named solids, which left the viewport
blank. The expected file holds the count of each, so the test fails if the writer stops sharing here and the fixture
no longer covers the tags. tests/test_wire_web_fixtures.py runs the check on OCP 8.0 (the build the committed files
come from).
"""
import json
import os
import shutil
import struct
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, "..", ".."))
sys.path.insert(0, ROOT)

STEP = os.path.join(HERE, "..", "e2e", "fixtures", "two_boxes.step")
FSW = os.path.join(HERE, "two_boxes.outputs.fsw")
EXPECTED = os.path.join(HERE, "two_boxes.expected.json")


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
    from freeshape import step_import
    from freeshape.document import Document
    from freeshape.engine import InProcessEngine, wire
    tmp = tempfile.mkdtemp(prefix="make_two_boxes_fixture_")
    os.environ["FREESHAPE_DATA_DIR"] = os.path.join(tmp, "appdata")
    os.environ["XDG_DATA_HOME"] = os.path.join(tmp, "xdg")
    os.environ["HOME"] = os.path.join(tmp, "home")
    for d in ("appdata", "xdg", "home"):
        os.makedirs(os.path.join(tmp, d), exist_ok=True)
    try:
        with open(STEP, "rb") as fh:
            raw = fh.read()
        doc = Document()
        doc.add_feature(step_import.import_feature("two_boxes.step", raw, doc))
        path = os.path.join(tmp, "two_boxes.fshape")
        doc.save(path)
        eng = InProcessEngine()
        try:
            out = eng.outputs(eng.open_tab(path, tab="T1"))
        finally:
            eng.close()
        assert not out.errors, out.errors
        data = wire.to_wire(out)
        assert type(wire.from_wire(data)) is type(out)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    tags = count_tags(header(data)["root"], {})
    expected = {
        "parts": [{"id": p.id, "name": p.name, "triangles": len(p.mesh.tris),
                   "names": {kind: {str(i): n for i, n in sorted(p.names[kind].items())}
                             for kind in ("face", "edge", "vertex")}} for p in out.parts],
        "one_names_dict": len({id(p.names) for p in out.parts}) == 1,
        "share": tags.get("share", 0),
        "ref": tags.get("ref", 0),
    }
    return data, expected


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
    return 0


if __name__ == "__main__":
    sys.exit(main())
