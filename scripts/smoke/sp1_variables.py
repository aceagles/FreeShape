"""SP1 smoke (Browser Parity slice S1): variables and configurations, driven through the engine.

Gate script of slice S1. Four claims, each on both executors (in-process and one worker process per tab):

  * a Variable w = 20 and an Extrude of depth #w give a part 20 high;
  * a Variable Studio row h, brought in by a Variable Studio reference, sets an Extrude's height, and set_row on h
    changes the height to match;
  * set_active_config from A to B changes the outputs (part height 10 to 30);
  * an Assembly `insert` with config B holds B's shape while the Part Studio itself stays in A.

Prints "PARITY SP1 OK" last and exits 0, or names the first failure and exits non-zero.

    both fs_py scripts/smoke/sp1_variables.py

Entry points that start a ProcessEngine need the `__main__` guard: a worker imports this file again.
"""
import os
import sys
import tempfile

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..")
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tests"))
os.environ["FREESHAPE_NO_RECOVERY"] = "1"
os.environ["FREESHAPE_NO_HOME"] = "1"

from conftest import TOP, add, rect_lines, region_refs, sketch_feature  # noqa: E402
from freeshape import doc_folder as DF  # noqa: E402
from freeshape import doc_registry as R  # noqa: E402
from freeshape import kernel as K  # noqa: E402
from freeshape.document import PartStudioDoc  # noqa: E402
from freeshape.engine import InProcessEngine, ProcessEngine  # noqa: E402
from freeshape.engine import process as P  # noqa: E402
from freeshape.variable_studio import VariableStudioDoc  # noqa: E402

ROWS = [{"name": "A", "vars": {"len": "10"}}, {"name": "B", "vars": {"len": "30"}}]


class Failure(Exception):
    pass


def check(cond, msg):
    if not cond:
        raise Failure(msg)


def height_of(brep):
    lo, hi = K.bbox(K.shape_from_brep(brep))
    return round(float(hi[2] - lo[2]), 6)


def part_height(engine, tab):
    out = engine.outputs(tab)
    check(not out.errors, f"errors: {out.errors}")
    check(len(out.parts) == 1, f"expected one part, got {len(out.parts)}")
    return height_of(out.parts[0].brep)


def extrude_doc(depth, before=None):
    """A Part Studio with a 20 x 10 sketch extruded by `depth`; `before(doc)` adds features first."""
    doc = PartStudioDoc()
    if before:
        before(doc)
    sid = sketch_feature(doc, lambda s: rect_lines(s, 0, 0, 20, 10), TOP)
    add(doc, "extrude", regions=region_refs(doc, sid), depth=depth, op="new")
    check(not doc.errors, doc.errors)
    return doc


def check_variable(e, tmp):
    doc = extrude_doc("#w", lambda d: add(d, "variable", name="w", expr="20"))
    path = os.path.join(tmp, "var.fshape")
    doc.save(path)
    check(part_height_open(e, path) == 20, "Variable w = 20 and Extrude #w should give height 20")
    print("variable: Extrude depth #w with w = 20 gives height 20")


def part_height_open(e, path):
    return part_height(e, e.open_tab(path))


def check_studio_ref(e, tmp):
    v = VariableStudioDoc()
    v.add_row("h", "15")
    vpath = os.path.join(tmp, "V.fvars")
    v.save(vpath)
    ref = {"id": "R1", "type": "variable_studio_ref", "name": "Variables", "suppressed": False,
           "params": {"source": {"kind": "variables", "path": vpath, "name": "V"}}}

    def before(d):
        d.var_inputs = lambda src: {"h": 15.0}          # only to build the file; the engine resolves it for real
        d.add_feature(ref)

    doc = extrude_doc("#h", before)
    apath = os.path.join(tmp, "A.fshape")
    doc.save(apath)
    vt, at = e.open_tab(vpath), e.open_tab(apath)
    check(part_height(e, at) == 15, "a Variable Studio reference should set the height to 15")
    e.submit_edit(vt, {"op": "set_row", "index": 0, "expression": "42"})
    check(part_height(e, at) == 42, "set_row on h should change the height to 42")
    print("variable studio: reference sets height 15; set_row h = 42 gives height 42")


def check_configs(e, tmp):
    doc = extrude_doc("#len", lambda d: add(d, "variable", name="len", expr="40"))
    path = os.path.join(tmp, "cfg.fshape")
    doc.save(path)
    tab = e.open_tab(path)
    e.submit_edit(tab, {"op": "set_configs", "rows": ROWS, "active": 0})
    check(part_height(e, tab) == 10, "config A should give height 10")
    e.submit_edit(tab, {"op": "set_active_config", "config": "B"})
    out = e.outputs(tab)
    check(out.active_config == 1 and out.config_names == ["A", "B"], "active config should be B")
    check(part_height(e, tab) == 30, "set_active_config B should give height 30")
    print("configurations: A gives height 10, B gives height 30")


def check_insert(e, tmp):
    reg = R.DocRegistry(os.path.join(tmp, "data", R.REGISTRY_NAME))
    fd = DF.FolderDocument.create(os.path.join(tmp, "Project"), name="Project", registry=reg)
    st = fd.add_tab("studio", "Spacer")
    add(st.doc, "variable", name="len", expr="40")
    sid = sketch_feature(st.doc, lambda s: rect_lines(s, 0, 0, 20, 10), TOP)
    add(st.doc, "extrude", regions=region_refs(st.doc, sid), depth="#len", op="new")
    pid = next(iter(st.doc.state.parts))
    st.doc.set_configs([dict(r) for r in ROWS], 0)
    asm = fd.add_tab("assembly", "Asm")
    fd.save()
    e.use_document(fd.id, reg)
    stab = e.open_tab(os.path.join(fd.path, st.file), tab=st.id)
    atab = e.open_tab(os.path.join(fd.path, asm.file), tab=asm.id)
    e.submit_edit(atab, {"op": "insert", "tab": stab, "part": pid, "config": "B"})
    out = e.outputs(atab)
    check(not out.errors, f"errors: {out.errors}")
    check(len(out.instances) == 1, "one instance expected")
    check(out.instances[0].source.get("config") == "B", "the instance should record config B")
    check(height_of(out.parts[out.instances[0].part].brep) == 30, "insert with config B should give B's height 30")
    check(part_height(e, stab) == 10, "the Part Studio itself should stay in A (height 10)")
    print("insert: config B gives height 30 in the Assembly; the Part Studio stays at 10")


def run(kind):
    """Each claim gets its own engine: the tab ids a Folder Document hands out would collide."""
    with tempfile.TemporaryDirectory(prefix="sp1_variables_") as tmp:
        for n, fn in enumerate((check_variable, check_studio_ref, check_configs, check_insert)):
            d = os.path.join(tmp, str(n))
            os.makedirs(d)
            e = kind()
            try:
                fn(e, d)
            finally:
                e.close()


if __name__ == "__main__":
    try:
        for kind in (InProcessEngine, ProcessEngine):
            print(f"-- {kind.__name__}")
            run(kind)
    except Failure as f:
        print(f"SP1 FAIL: {f}")
        sys.exit(1)
    finally:
        P.SPARES.clear()
    print("PARITY SP1 OK")
