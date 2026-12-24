"""Browser parity slice S2 gate: mate limits, relations and Standard parts, through the engine requests the browser's
dialogs send (the served mate and relation dialog sessions, then the edits their accept returns).

  1. A revolute Mate limited to 0 to 90 through the mate dialog, its arm driven to 120, holds at 90; the dialog's own
     preview past the bound names the hold.
  2. A gear Relation of ratio 2 made through the relation dialog turns the other Mate 20 degrees for 10.
  3. M5 x 16 inserted onto 2 holes gives 2 instances and 2 Mates; resizing one changes its shape and leaves the other.

Prints "PARITY SP2 OK" and exits 0, or "PARITY SP2 FAILED: <first failure>" on stderr and exits 1.

    both fs_py scripts/smoke/sp2_assembly.py
"""
import math
import os
import shutil
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.join(HERE, "..", "..")
sys.path.insert(0, ROOT)
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(ROOT, "tests"))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("FREESHAPE_NO_RECOVERY", "1")

import numpy as np  # noqa: E402

import mates_common as C  # noqa: E402
from conftest import EXAMPLES_DIR, TOP, add, rect_lines, region_refs, sketch_feature  # noqa: E402
from freeshape import assembly as A  # noqa: E402
from freeshape import doc_folder as DF  # noqa: E402
from freeshape import doc_registry as R  # noqa: E402
from freeshape import kernel as K  # noqa: E402
from freeshape import mate_session as MS  # noqa: E402
from freeshape.engine import InProcessEngine  # noqa: E402

SCREW = "sp:fasteners/iso4762"
THICK, HOLE_R = 5.0, 2.75              # a 5 mm plate with two 5.5 mm holes: M5 medium clearance


class Failure(Exception):
    pass


def check(cond, msg):
    if not cond:
        raise Failure(msg)


def near(x, want, tol=1e-3):
    return abs(x - want) < tol


def drag(eng, tab, iid, frame, deg, steps=6):
    """Turn instance `iid` about the frame's axis by `deg`, in `steps` moves of one drag (as the browser's gizmo does)."""
    eng.submit_edit(tab, {"op": "move_begin", "instance": iid})
    for k in range(1, steps + 1):
        T = A.rot_about(frame["z"], math.radians(deg * k / steps), frame["o"]).tolist()
        eng.submit_edit(tab, {"op": "move_to", "T": T})
    eng.submit_edit(tab, {"op": "move_end"})


def check_hinge_limit_holds():
    eng = InProcessEngine()
    try:
        tab = eng.open_tab(os.path.join(EXAMPLES_DIR, "hinge.fasm"))
        eng.submit_edit(tab, {"op": "delete_mates", "ids": [m.id for m in eng.outputs(tab).mates]})
        picks = MS.parse_picks([{"instance": "I1", "kind": "edge", "index": 15}, {"instance": "I2", "kind": "edge", "index": 14}])
        eng.mate_dialog_open(tab, "d1", {"type": "revolute", "picks": picks})
        got = eng.mate_dialog_update(tab, "d1", MS.parse_changes({"limit.rz.min": 0, "limit.rz.max": 90}))
        check(got["limits"][0]["min"] == 0.0 and got["limits"][0]["max"] == 90.0, f"the dialog lost the limits: {got['limits']}")
        eng.submit_edit(tab, eng.mate_dialog_result(tab, "d1"))
        eng.mate_dialog_close(tab, "d1")
        (mate,) = eng.outputs(tab).mates
        stored = eng._get(tab).doc.mate(mate.id).get("limits")
        check(stored == {"rz": [0.0, 90.0]}, f"the Mate did not store the limit: {stored}")
        doc = eng._get(tab).doc
        arm = next(i["id"] for i in doc.instances if not i.get("fixed"))
        frame = doc.world_frame(doc.mate(mate.id)["a"])
        drag(eng, tab, arm, frame, 120.0)
        v = doc.mate(mate.id)["values"]["rz"]
        check(near(v, 90.0), f"driven to 120 the limited hinge reads {v}, not 90")
        check(not eng.outputs(tab).errors, f"errors after the drive: {eng.outputs(tab).errors}")
        # the dialog reopened on the Mate with the arm forced past the bound names the hold it ends on
        s = MS.MateSession.start(doc, mate=mate.id)
        doc.mate(mate.id).pop("limits")
        doc.move_instance(arm, A.rot_about(frame["z"], math.radians(120.0), frame["o"]), checkpoint=False)
        view = s.preview_detached()
        check(view["limit_holds"] == {"rz": 90.0} and view["limits_active"], f"the preview did not name the hold: {view['limit_holds']}")
    finally:
        eng.close()


def check_gear_relation_through_dialog():
    a, (m1, m2) = C.mated_blocks("revolute", "revolute")
    d = tempfile.mkdtemp(prefix="sp2_gear_")
    try:
        path = os.path.join(d, "gear.fasm")
        a.save(path)
        eng = InProcessEngine()
        try:
            tab = eng.open_tab(path)
            got = eng.relation_dialog_open(tab, "r1", {"type": "gear"})
            check(got["new"] and got["type"] == "gear", f"the relation dialog opened as {got['type']}")
            got = eng.relation_dialog_update(tab, "r1", {"mate_a": m1["id"], "mate_b": m2["id"], "ratio": 2.0})
            check(got["error"] is None, f"the gear preview is refused: {got['error']}")
            edit = eng.relation_dialog_result(tab, "r1")
            check(edit["op"] == "add_relation" and edit["relation"]["ratio"] == 2.0, f"accept sent {edit}")
            eng.submit_edit(tab, edit)
            eng.relation_dialog_close(tab, "r1")
            check(len(eng.outputs(tab).relations) == 1, "the relation was not stored")
            doc = eng._get(tab).doc
            first, second = doc.mates[0], doc.mates[1]
            drag(eng, tab, first["b"]["inst"], doc.world_frame(first["a"]), 10.0, steps=2)
            v1, v2 = first["values"]["rz"], second["values"]["rz"]
            check(near(v1, 10.0, 0.05) and near(v2, 20.0, 0.1), f"10 degrees on the first Mate gave {v1} and {v2}, not 10 and 20")
        finally:
            eng.close()
    finally:
        shutil.rmtree(d, ignore_errors=True)


def extent(out, inst):
    lo, hi = K.bbox(K.shape_from_brep(out.parts[inst.part].brep))[:2]
    return max(h - l for l, h in zip(lo, hi))


def check_standard_screws_on_two_holes(tmp):
    reg = R.DocRegistry(os.path.join(tmp, "data", R.REGISTRY_NAME))
    doc = DF.FolderDocument.create(os.path.join(tmp, "Project"), name="Project", registry=reg)
    st = doc.add_tab("studio", "Plate")

    def sk(s):
        rect_lines(s, 0, 0, 40, 20)
        s.add_circle(s.add_point(10, 10), HOLE_R)
        s.add_circle(s.add_point(30, 10), HOLE_R)

    sid = sketch_feature(st.doc, sk, TOP)
    add(st.doc, "extrude", regions=region_refs(st.doc, sid, lambda info: info["area"] > 100), depth=THICK, op="new")
    check(not st.doc.errors, f"the plate failed: {st.doc.errors}")
    pid = next(iter(st.doc.state.parts))
    asm_tab = doc.add_tab("assembly", "Asm")
    doc.save()
    eng = InProcessEngine()
    try:
        eng.use_document(doc.id, reg)
        st_t, asm = [eng.open_tab(os.path.join(doc.path, t.file), tab=t.id) for t in (st, asm_tab)]
        eng.submit_edit(asm, {"op": "insert", "tab": st_t, "part": pid})
        out = eng.outputs(asm)
        (plate,) = out.instances
        shape = K.shape_from_brep(out.parts[plate.part].brep)
        rims = [i + 1 for i, e in enumerate(K.edges(shape)) if (info := K.edge_info(e)).get("r") is not None
                and abs(info["r"] - HOLE_R) < 1e-6 and abs(info["center"][2] - THICK) < 1e-6]
        check(len(rims) == 2, f"the plate has {len(rims)} hole rims, not 2")
        picks = [{"instance": plate.id, "kind": "edge", "index": n} for n in rims]
        eng.submit_edit(asm, {"op": "insert_standard", "type": SCREW, "params": {"size": "M5", "length": 16}, "picks": picks})
        out = eng.outputs(asm)
        screws = [i for i in out.instances if i.id != plate.id]
        check(len(screws) == 2, f"{len(screws)} screws, not 2")
        check(len(out.mates) == 2 and all(m.type == "fastened" for m in out.mates), f"mates: {[m.type for m in out.mates]}")
        check(not out.errors, f"errors after the insert: {out.errors}")
        one, other = screws
        before = {i.id: extent(out, i) for i in screws}
        eng.submit_edit(asm, {"op": "set_standard_params", "ids": [one.id], "params": {"length": 20}})
        after = eng.outputs(asm)
        grown = {i.id: extent(after, i) for i in after.instances if i.id in before}
        check(near(grown[one.id] - before[one.id], 4.0), f"resized screw changed by {grown[one.id] - before[one.id]}, not 4")
        check(near(grown[other.id], before[other.id]), "the other screw changed too")
        check(len(after.mates) == 2 and not after.errors, f"the resize broke the mates: {after.errors}")
    finally:
        eng.close()


def main():
    tmp = tempfile.mkdtemp(prefix="sp2_asm_")
    try:
        check_hinge_limit_holds()
        check_gear_relation_through_dialog()
        check_standard_screws_on_two_holes(tmp)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print("PARITY SP2 OK")


if __name__ == "__main__":
    try:
        main()
    except Failure as e:
        print(f"PARITY SP2 FAILED: {e}", file=sys.stderr)
        sys.exit(1)
