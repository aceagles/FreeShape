#!/usr/bin/env python3
"""Golden bytes for the client's display decoders (web/src/wire/display.test.ts), written from the server.

    python scripts/web/display_fixtures.py           write web/src/wire/fixtures/
    python scripts/web/display_fixtures.py --check   rebuild and compare with what is committed; exit 1 on a difference

Builds the repeated-parts fixture (tests/fixtures/repeated_parts.py: 2 shapes, 4 copies each), imports it into a Part
Studio in process, and writes what `Engine.display` answers: the Part Studio's manifest (studio.display.fsw, 8 parts and
2 mesh keys), one FSM1 block per mesh key (<key>.fsm1), an Assembly of those 8 parts (assembly.display.fsw) and
expected.json (the counts the Python writer saw: per mesh key its triangles, edges and edge points, plus the manifest's
parts, mesh keys and placements). Needs OCP: run it in the harness image.

The manifest carries no timestamp, but it does carry the tab's `revision` and the tab / part ids, which come from the
engine's counters; the STEP bytes and the meshes are deterministic. `--check` compares every file byte for byte, so a
nondeterministic field would fail it: none does today (run twice in a row to see).
"""
import argparse
import base64
import json
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)

OUT = os.path.join(ROOT, "web", "src", "wire", "fixtures")
SHAPES, COPIES = 2, 4


def build():
    """{file name: bytes} of every golden file."""
    from freeshape import display as D
    from freeshape.engine import InProcessEngine
    from freeshape.engine.wire import to_wire
    from tests.fixtures import repeated_parts as RP

    files = {}
    with tempfile.TemporaryDirectory() as tmp:
        path = RP.build(os.path.join(tmp, "repeated.step"), shapes=SHAPES, copies=COPIES)
        e = InProcessEngine()
        try:
            tab = e.new_tab("studio")
            feature = {"id": "F1", "type": "import", "name": "Import 1", "suppressed": False,
                       "params": {"data": base64.b64encode(open(path, "rb").read()).decode(), "filename": "repeated.step"}}
            e.submit_edit(tab, {"op": "add_feature", "feature": feature})
            out, blocks = e.display(tab, set())
            asm = e.new_tab("assembly")
            for p in out.parts:
                e.submit_edit(asm, {"op": "insert", "tab": tab, "part": p.id})
            asm_out, asm_blocks = e.display(asm, set())
            assert set(asm_blocks) == set(blocks), "the assembly names the studio's meshes"
        finally:
            e.close()
    files["studio.display.fsw"] = to_wire(out)
    files["assembly.display.fsw"] = to_wire(asm_out)
    meshes = {}
    for key, block in sorted(blocks.items()):
        files[f"{key}.fsm1"] = block
        m = D.decode_mesh(block)
        meshes[key] = {"tris": len(m.tris), "edges": len(m.edge_polys), "edge_points": sum(len(p) for p in m.edge_polys),
                       "faces": len(m.face_ranges), "verts": len(m.verts)}
    expected = {
        "tab": tab, "assembly_tab": asm, "meshes": meshes,
        "parts": [{"id": p.id, "mesh": p.mesh, "group": p.group, "tris": p.tris, "loc": p.loc, "bbox": p.bbox}
                  for p in out.parts],
        "instances": [{"id": i.id, "part": i.part, "T": [list(r) for r in i.T]} for i in asm_out.instances],
        "assembly_parts": sorted(asm_out.parts),
        "shapes": SHAPES, "copies": COPIES,
    }
    files["expected.json"] = (json.dumps(expected, indent=1, sort_keys=True) + "\n").encode()
    return files


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--check", action="store_true", help="compare with the committed files instead of writing")
    args = ap.parse_args()
    files = build()
    if args.check:
        have = sorted(os.listdir(OUT)) if os.path.isdir(OUT) else []
        bad = [n for n in sorted(set(have) | set(files)) if n not in files or n not in have
               or open(os.path.join(OUT, n), "rb").read() != files[n]]
        if bad:
            print("display fixtures differ from what the server writes now: " + ", ".join(bad), file=sys.stderr)
            print("run: python scripts/web/display_fixtures.py", file=sys.stderr)
            return 1
        print(f"display fixtures OK ({len(files)} files)")
        return 0
    os.makedirs(OUT, exist_ok=True)
    for n in os.listdir(OUT):
        if n not in files:
            os.remove(os.path.join(OUT, n))
    for n, data in files.items():
        with open(os.path.join(OUT, n), "wb") as fh:
            fh.write(data)
    print(f"wrote {len(files)} files to {os.path.relpath(OUT, ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
