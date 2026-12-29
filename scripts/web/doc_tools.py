"""Helpers for scripts/web (common.sh, the browser specs): they build and change the Documents root the served
client runs against, using the app's own modules (doc_registry, doc_lock). No Qt. Run from the repo root.

    doc_tools.py registry <root> <data dir>      register every Document folder of <root> the way the desktop does
    doc_tools.py hold <root> <folder> <program>  write a live lock on <root>/<folder> for <program> (e.g. desktop)
    doc_tools.py release <root> <folder>         remove that lock again
    doc_tools.py remove <root> <data dir> <folder>   delete a Document folder a spec made, and forget it
    doc_tools.py repeated <out.step> [shapes copies seed]   write the generated repeated-parts STEP assembly
                                                 (tests/fixtures/repeated_parts.py) to <out.step>; prints the path
    doc_tools.py spacing                         print the repeated-parts fixture's distance between copy 0 and copy 1, mm
    doc_tools.py microversions <document id>     hosted: print the Document's Microversions, oldest first, as JSON
                                                 [{"person": email, "ops": [op names]}]; reads $FS_PG_DSN
    doc_tools.py measure                         read a tab's /outputs body on stdin and print each part's volume, face
                                                 count and straight edges (index, centre, length, direction) as JSON
"""
import json
import os
import shutil
import sys

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..")))

from freeshape import doc_lock  # noqa: E402
from freeshape import doc_registry as R  # noqa: E402


def manifest_id(folder):
    with open(os.path.join(folder, R.MANIFEST_NAME)) as fh:
        return json.load(fh)["id"]


def measure(body):
    """What a spec cannot read off the view: each part of a tab's outputs, measured by the kernel."""
    from freeshape import kernel as K
    from freeshape.engine import wire
    out = wire.from_wire(body)
    parts = []
    for part in out.parts:
        shape = K.shape_from_brep(part.brep)
        edges = []
        for i, e in enumerate(K.edges(shape), 1):
            info = K.edge_info(e)
            if "d" in info:
                edges.append({"index": i, "centre": info["c"], "length": info["len"], "direction": info["d"]})
        parts.append({"id": part.id, "volume": K.volume(shape), "faces": len(part.names["face"]), "edges": edges})
    return {"parts": parts}


def main(argv):
    cmd, args = argv[1], argv[2:]
    if cmd == "registry":
        root, data = args
        registry = R.DocRegistry(os.path.join(data, R.REGISTRY_NAME))
        for name in sorted(os.listdir(root)):
            folder = os.path.join(root, name)
            if os.path.isfile(os.path.join(folder, R.MANIFEST_NAME)):
                registry.register_created(manifest_id(folder), folder)
    elif cmd == "hold":
        root, name, program = args
        doc_lock.acquire(os.path.join(root, name), program, timeout=3600)
    elif cmd == "release":
        root, name = args
        folder = os.path.join(root, name)
        held = doc_lock.holder(folder, timeout=3600)
        if held is not None:
            doc_lock.Lock(folder, held.program, held.instance).release()
    elif cmd == "remove":
        root, data, name = args
        folder = os.path.join(root, name)
        if os.path.isfile(os.path.join(folder, R.MANIFEST_NAME)):
            R.DocRegistry(os.path.join(data, R.REGISTRY_NAME)).forget(manifest_id(folder), folder)
        shutil.rmtree(folder, ignore_errors=True)
    elif cmd == "repeated":
        from tests.fixtures import repeated_parts as RP
        shapes, copies, seed = (int(a) for a in args[1:4]) if len(args) == 4 else (12, 20, 1)
        if len(args) not in (1, 4):
            print(__doc__)
            return 2
        print(RP.build(args[0], shapes=shapes, copies=copies, seed=seed))
    elif cmd == "spacing":
        from tests.fixtures import repeated_parts as RP
        print(RP.spacing())
    elif cmd == "microversions":
        if len(args) != 1:
            print(__doc__)
            return 2
        from freeshape.hosted import db
        with db.connect(os.environ["FS_PG_DSN"]) as conn:
            rows = conn.execute("SELECT p.email, m.ops FROM microversion m LEFT JOIN person p ON p.id = m.person "
                                "WHERE m.document = %s ORDER BY m.created", (args[0],)).fetchall()
        print(json.dumps([{"person": email, "ops": [o.get("op") for o in ops]} for email, ops in rows]))
    elif cmd == "measure":
        print(json.dumps(measure(sys.stdin.buffer.read())))
    else:
        print(__doc__)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
