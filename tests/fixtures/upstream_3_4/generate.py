"""Makes the files in this folder with UPSTREAM FreeShape's own code (richiewillmott/FreeShape 3.4, commit 0793d56).

Not run by the tests: the saved files are the fixtures (tests/test_migrate_upstream.py loads them with the fork).
To make them again, check upstream out and run this with its code on the path, from the upstream checkout:

    git worktree add --detach <dir> 0793d56
    docker run --rm -u 1000:1000 -v /home/ncr/freeshape/test-venvs:/venvs:ro -v <dir>:/up -w /up \
        -v <this folder>:/out -e QT_QPA_PLATFORM=offscreen -e HOME=/tmp \
        --entrypoint /venvs/ocp8.0.1.1.0/bin/python freeshape-selkies:local /out/generate.py /out

Writes plate.fshape (a Part Studio: plate with a hole and a filleted corner, a pin, a mate connector on the
plate's top face), pin_in_plate.fasm (an Assembly: plate fixed, pin held in the hole by a revolute mate),
geared_pins.fasm (two plates, two pins, the two revolute mates linked by a gear relation), plate.fdwg (a Drawing of the plate) and expected.json (what upstream itself measured, for the tests to compare).
"""
import json
import os
import sys

import numpy as np

sys.path.insert(0, os.getcwd())

from freeshape import assembly as A, features as F, kernel as K  # noqa: E402
from freeshape.document import Document  # noqa: E402
from freeshape.drawing import DIRECTIONS, DrawingDoc  # noqa: E402
from freeshape.sketch import Sketch  # noqa: E402

TOP = {"kind": "std", "name": "Top"}


def sketch(doc, build):
    s = Sketch()
    build(s)
    s.solve()
    f = doc.make_feature("sketch")
    f["params"]["sketch"] = s.to_dict()
    f["params"]["plane"] = TOP
    doc.add_feature(f)
    return f["id"], doc.state.sketches[f["id"]]


def rect(x0, y0, x1, y1):
    def b(s):
        p = [s.add_point(x0, y0), s.add_point(x1, y0), s.add_point(x1, y1), s.add_point(x0, y1)]
        for a, c in zip(p, p[1:] + p[:1]):
            s.add_line(a, c)
    return b


def circ(x, y, r):
    return lambda s: s.add_circle(s.add_point(x, y), r)


def extrude(doc, sid, sr, **kw):
    e = doc.make_feature("extrude")
    e["params"].update(regions=[F.region_ref(sr, sid, r) for r in sr.regions], **kw)
    doc.add_feature(e)
    assert not doc.errors, doc.errors
    return e


def studio(out):
    doc = Document()
    doc.name = "Plate"
    sid, sr = sketch(doc, rect(0, 0, 40, 30))
    e1 = extrude(doc, sid, sr, depth=10, op="new")
    plate = next(p for p in doc.state.parts if p.startswith(e1["id"]))
    sid, sr = sketch(doc, circ(10, 15, 4))
    extrude(doc, sid, sr, depth=10, op="remove")
    shape = doc.state.parts[plate].shape
    corner = next(e for e in K.edges(shape) if np.allclose(np.add(*K.bbox(e)) / 2, (40, 30, 5)))
    fi = doc.make_feature("fillet")
    fi["params"].update(edges=[F.make_ref(plate, corner, "edge", shape)], radius=3.0)
    doc.add_feature(fi)
    assert not doc.errors, doc.errors
    sid, sr = sketch(doc, circ(60, 15, 4))
    e2 = extrude(doc, sid, sr, depth=30, op="new")
    pin = next(p for p in doc.state.parts if p.startswith(e2["id"]))
    shape = doc.state.parts[plate].shape
    top = max(K.faces(shape), key=lambda f_: K.face_info(f_)["c"][2])
    mc = doc.make_feature("mate_connector")
    mc["params"].update(on={"kind": "face", "ref": F.make_ref(plate, top, "face", shape)}, point=0)
    doc.add_feature(mc)
    assert not doc.errors, doc.errors
    doc.save(os.path.join(out, "plate.fshape"), version=False)
    return doc, plate, pin, fi, mc


def assembly(out, doc, plate, pin):
    a = A.AssemblyDoc()
    a.name = "Pin in plate"
    a.resolver = lambda src: doc.state.parts[src["part"]]
    path = os.path.abspath(doc.path)
    i1 = a.insert({"kind": "studio", "uid": doc.uid, "part": plate, "path": path, "studio_name": doc.name},
                  checkpoint=False)
    T = np.eye(4)
    T[:3, 3] = (5, 40, 20)
    i2 = a.insert({"kind": "studio", "uid": doc.uid, "part": pin, "path": path, "studio_name": doc.name}, T,
                  checkpoint=False)
    a.instance(i1)["fixed"] = True

    def face(iid, pred):
        return next(i for i, f in enumerate(K.faces(a.parts[iid].shape)) if pred(K.face_info(f)))
    hole = face(i1, lambda i: abs(i.get("r", 0) - 4) < 1e-6)       # (the filleted corner is r = 3)
    shank = face(i2, lambda i: abs(i.get("r", 0) - 4) < 1e-6)
    m = a.make_mate("revolute")
    m["a"], m["b"] = a.connector(i2, "face", shank), a.connector(i1, "face", hole)
    a.add_mate(m, checkpoint=False)
    a.solve()
    assert not a.errors, a.errors
    a.save(os.path.join(out, "pin_in_plate.fasm"))
    return a, i1, i2, m


def _turn_about_z(T0, T1):
    """Degrees `T1` is turned about world Z from `T0`."""
    R = np.asarray(T1, float)[:3, :3] @ np.asarray(T0, float)[:3, :3].T
    return float(np.degrees(np.arctan2(R[1, 0], R[0, 0])))


def geared(out, doc, plate, pin):
    """Two fixed plates, a pin turning in each, and a gear relation (ratio 2) between the two revolute mates.
    Saved as upstream leaves it after add_relation; then upstream turns the first mate 10 degrees and the turn
    of each pin is returned, so the tests can check the converted relation turns the same way."""
    a = A.AssemblyDoc()
    a.name = "Geared pins"
    a.resolver = lambda src: doc.state.parts[src["part"]]
    path = os.path.abspath(doc.path)

    def put(part, x, y, z):
        T = np.eye(4)
        T[:3, 3] = (x, y, z)
        return a.insert({"kind": "studio", "uid": doc.uid, "part": part, "path": path, "studio_name": doc.name}, T,
                        checkpoint=False)

    def face(iid):
        return next(i for i, f in enumerate(K.faces(a.parts[iid].shape)) if abs(K.face_info(f).get("r", 0) - 4) < 1e-6)
    mates, pins = [], []
    for y in (0, 50):
        pl, pn = put(plate, 0, y, 0), put(pin, 3, y + 7, 12)
        a.instance(pl)["fixed"] = True
        m = a.make_mate("revolute")
        m["a"], m["b"] = a.connector(pn, "face", face(pn)), a.connector(pl, "face", face(pl))
        a.add_mate(m, checkpoint=False)
        mates.append(m["id"])
        pins.append(pn)
    a.solve()
    rel = a.add_relation("gear", mates[0], mates[1], ratio=2.0, checkpoint=False)
    assert not a.errors, a.errors
    a.save(os.path.join(out, "geared_pins.fasm"))
    before = [a.T(i).copy() for i in pins]
    a.turn_mate(mates[0], degrees=10)
    assert not a.errors, a.errors
    turned = [round(_turn_about_z(t0, a.T(i)), 6) for t0, i in zip(before, pins)]
    return {"mates": mates, "pins": pins, "relation": rel["id"], "ratio": 2.0, "reverse": rel["reverse"],
            "turned_by_upstream": turned}


def drawing(out, doc, plate):
    g = DrawingDoc()
    g.name = "Plate drawing"
    g.source = {"kind": "studio", "uid": doc.uid, "part": plate, "path": os.path.abspath(doc.path),
                "studio_name": doc.name}
    g.resolver = lambda src: doc.state.parts[src["part"]].shape
    g.refresh(notify=False)
    g.add_view(*DIRECTIONS["Front"], (100, 150), checkpoint=False)
    g.save(os.path.join(out, "plate.fdwg"))
    return g


def main(out):
    doc, plate, pin, fi, mc = studio(out)
    a, i1, i2, m = assembly(out, doc, plate, pin)
    gear = geared(out, doc, plate, pin)
    drawing(out, doc, plate)
    fr = doc.state.connectors[mc["id"]]
    expected = {
        "upstream_commit": "0793d56",
        "parts": {pid: {"volume": round(K.volume(p.shape), 6), "faces": len(K.faces(p.shape)),
                        "edges": len(K.edges(p.shape))} for pid, p in doc.state.parts.items()},
        "plate": plate, "pin": pin, "fillet": fi["id"], "connector": mc["id"],
        "connector_frame": {k: np.round(np.asarray(fr[k], float), 6).tolist() for k in ("o", "x", "y", "z")},
        "instances": {i["id"]: {"part": i["source"]["part"], "T": np.round(a.T(i["id"]), 6).tolist()}
                      for i in a.instances},
        "mate": m["id"],
        "geared": gear,
    }
    with open(os.path.join(out, "expected.json"), "w", encoding="utf-8") as fh:
        json.dump(expected, fh, indent=1, sort_keys=True)
    print(json.dumps(expected, indent=1, sort_keys=True))


if __name__ == "__main__":
    main(sys.argv[1])
