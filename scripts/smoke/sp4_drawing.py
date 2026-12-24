"""SP4 smoke (Browser Parity slice S4): a part drawing made, dimensioned, annotated and exported through the engine.

Gate script of slice S4. On the Bracket example, on both executors (in-process and one worker process per tab), it
makes a drawing of the bracket's part with the drawing edits a browser sends:

  * a base view, two projected views, a section view and a detail view;
  * a linear dimension, a diameter dimension, a note, a balloon and a parts list (BOM);
  * each of them shows in the outputs: views by type, annotations by type, and a non-empty item group per owner;
  * the SVG holds the dimension text, the DXF opens in ezdxf and holds the sheet's entities, and the PDF is one page
    with the title.

Prints "PARITY SP4 OK" last and exits 0, or names the first failure and exits non-zero.

    both fs_py scripts/smoke/sp4_drawing.py

Entry points that start a ProcessEngine need the `__main__` guard: a worker imports this file again.
"""
import os
import re
import sys
import tempfile
import xml.etree.ElementTree as ET

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..")
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tests"))
os.environ["FREESHAPE_NO_RECOVERY"] = "1"
os.environ["FREESHAPE_NO_HOME"] = "1"

import ezdxf  # noqa: E402
from freeshape.engine import EngineError, InProcessEngine, ProcessEngine  # noqa: E402
from freeshape.engine import process as P  # noqa: E402

BRACKET = os.path.join(ROOT, "examples", "documents", "bracket", "bracket.fshape")
FRONT = ([0, -1, 0], [0, 0, 1])
SVG = "{http://www.w3.org/2000/svg}"
TITLE = "SP4 Bracket"


class Failure(Exception):
    pass


def check(cond, msg):
    if not cond:
        raise Failure(msg)


def edit(e, tab, **op):
    try:
        e.submit_edit(tab, op)
    except EngineError as err:
        raise Failure(f"{op['op']} refused: {err}") from err


def make_drawing(e):
    """The bracket's Part Studio and an empty A3 drawing of its part; (drawing tab, view id of the base view)."""
    e.use_document("sp4-doc")
    with open(BRACKET, "rb") as fh:
        studio = e.open_tab_data("studio", fh.read(), tab="T1", name="bracket")
    part = e.outputs(studio).parts[0].id
    dwg = e.new_tab("drawing", "Bracket sheet", tab="T2")
    edit(e, dwg, op="set_source", source={"kind": "studio", "tab": studio, "part": part, "studio_name": "bracket"})
    edit(e, dwg, op="set_sheet", size="A3", orientation="landscape", scale=1)
    edit(e, dwg, op="set_title", fields={"title": TITLE})
    return dwg


def views_of(e, dwg):
    return e.outputs(dwg).views


def add_views(e, dwg):
    edit(e, dwg, op="add_base_view", direction=FRONT[0], up=FRONT[1], centre=[110, 150])
    base = views_of(e, dwg)[0]["id"]
    edit(e, dwg, op="add_projected_view", parent=base, point=[110, 260])
    edit(e, dwg, op="add_projected_view", parent=base, point=[240, 150])
    snap = e.outputs(dwg).snap[base]
    xs = [p[0] for p in snap["points"]]
    ys = [p[1] for p in snap["points"]]
    cx = (min(xs) + max(xs)) / 2
    edit(e, dwg, op="add_section_view", parent=base, a=[cx, min(ys) - 5], b=[cx, max(ys) + 5], place=[330, 80])
    hole = snap["circles"][0] if snap["circles"] else None
    centre = [hole[0], hole[1]] if hole else [cx, (min(ys) + max(ys)) / 2]
    edit(e, dwg, op="add_detail_view", parent=base, centre=centre, radius=8, place=[330, 220], factor=3)
    return base


def add_dimensions(e, dwg):
    """A linear dimension across the longest horizontal drawn edge and a diameter on the first round edge or hole."""
    out = e.outputs(dwg)
    linear = None
    for v in out.views:
        lines = out.snap.get(v["id"], {}).get("lines", [])
        flat = [q for q in lines if abs(q[1] - q[3]) < 1e-6]
        if flat:
            q = max(flat, key=lambda q: abs(q[2] - q[0]))
            linear = (v["id"], q)
            break
    check(linear, "no view has a horizontal drawn edge to dimension")
    view, q = linear
    edit(e, dwg, op="add_dimension", dimension={"type": "linear", "view": view, "orient": "h",
                                                 "pos": [(q[0] + q[2]) / 2, q[1] - 12],
                                                 "a": {"at": q[:2]}, "b": {"at": q[2:]}})
    circled = next((v["id"] for v in out.views if out.snap.get(v["id"], {}).get("circles")), None)
    check(circled, "no view shows a round edge to dimension")
    c = out.snap[circled]["circles"][0]
    edit(e, dwg, op="add_dimension", dimension={"type": "diameter", "view": circled,
                                                 "pos": [c[0] + c[2] + 15, c[1] + c[2] + 10], "a": {"circle": 0}})


def add_annotations(e, dwg, base):
    edit(e, dwg, op="add_note", text="BREAK EDGES\nR0.5 MAX", pos=[20, 60])
    out = e.outputs(dwg)
    lines = out.snap[base]["lines"]
    at = None
    for q in lines:                       # a point just inside the part: the midpoint of each drawn edge, then nudged
        for dx, dy in ((0, 0), (0.5, 0.5), (-0.5, -0.5), (0.5, -0.5), (-0.5, 0.5)):
            cand = [(q[0] + q[2]) / 2 + dx, (q[1] + q[3]) / 2 + dy]
            try:
                e.submit_edit(dwg, {"op": "add_balloon", "view": base, "at": cand, "pos": [cand[0] - 25, cand[1] + 25]})
            except EngineError:
                continue
            at = cand
            break
        if at:
            break
    check(at, "no point of the base view lets a balloon find the part")
    edit(e, dwg, op="add_bom", pos=[410, 60])


def count_by(items, key):
    n = {}
    for x in items:
        n[x[key]] = n.get(x[key], 0) + 1
    return n


def check_outputs(e, dwg):
    out = e.outputs(dwg)
    check(not out.errors, f"errors: {out.errors}")
    check(count_by(out.views, "type") == {"base": 1, "projected": 2, "section": 1, "detail": 1},
          f"views {count_by(out.views, 'type')}")
    ann = count_by(out.annots, "type")
    check(ann.get("lin") == 1 and ann.get("dia") == 1, f"dimensions in annots: {ann}")
    check(ann.get("note") == 1 and ann.get("balloon") == 1 and ann.get("bom") == 1, f"annotations: {ann}")
    groups = {g["owner"]: g["items"] for g in out.items}
    for owner in [None] + [v["id"] for v in out.views] + [a["id"] for a in out.annots]:
        check(groups.get(owner), f"no items on the sheet for owner {owner!r}")
    check(out.paper == [420.0, 297.0], f"paper {out.paper}")
    return out


def export(e, dwg, fmt):
    r = e.export(dwg, fmt, None, {})
    check(r["data"], f"empty {fmt} export")
    return r["data"]


def check_exports(e, dwg, out):
    svg = ET.fromstring(export(e, dwg, "svg").decode("utf-8"))
    check(svg.tag == SVG + "svg", "the SVG export is not an svg document")
    texts = [t.text for t in svg.iter(SVG + "text")]
    dims = [it[4] for g in out.items for it in g["items"]
            if it[0] == "text" and g["owner"] in {a["id"] for a in out.annots if a["type"] in ("lin", "dia")}]
    check(len(dims) == 2, f"two dimension texts expected, got {dims}")
    check(all(d in texts for d in dims), f"SVG lacks dimension text {dims} (has {sorted(set(map(str, texts)))[:12]})")
    check(TITLE in texts and "BREAK EDGES" in texts, "the SVG lacks the title or the note")

    with tempfile.TemporaryDirectory(prefix="sp4_dxf_") as tmp:
        path = os.path.join(tmp, "sheet.dxf")
        with open(path, "wb") as fh:
            fh.write(export(e, dwg, "dxf"))
        n = len(ezdxf.readfile(path).modelspace())
    check(n > 0, "the DXF has no entities")

    pdf = export(e, dwg, "pdf")
    check(pdf.startswith(b"%PDF"), "the PDF export does not start with %PDF")
    check(len(re.findall(rb"/Type /Page\b", pdf)) == 1, "the PDF should have exactly one page")
    check(f"/Title ({TITLE})".encode() in pdf, "the PDF lacks the title")
    print(f"exports: SVG has dimension text {dims}; DXF has {n} entities; PDF is 1 page titled {TITLE!r}")


def run(kind):
    e = kind()
    try:
        dwg = make_drawing(e)
        base = add_views(e, dwg)
        add_dimensions(e, dwg)
        add_annotations(e, dwg, base)
        out = check_outputs(e, dwg)
        print(f"drawing: {count_by(out.views, 'type')} views, annotations {count_by(out.annots, 'type')}")
        check_exports(e, dwg, out)
    finally:
        e.close()


if __name__ == "__main__":
    try:
        for kind in (InProcessEngine, ProcessEngine):
            print(f"-- {kind.__name__}")
            run(kind)
    except Failure as f:
        print(f"SP4 FAIL: {f}")
        sys.exit(1)
    finally:
        P.SPARES.clear()
    print("PARITY SP4 OK")
