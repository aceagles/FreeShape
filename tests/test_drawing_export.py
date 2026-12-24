"""I4.10: the Qt-free SVG export (freeshape/drawing_export.py) and the served drawing.svg / drawing.dxf routes.
Each test builds what it needs, so each passes alone."""
import os
import subprocess
import sys
import xml.etree.ElementTree as ET

import ezdxf
import pytest
from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox

from freeshape import drawing_export as DE
from freeshape import kernel as K
from freeshape.drawing import DIRECTIONS, DrawingDoc
from freeshape.engine import wire
from tests.test_serve_tabs import BRACKET, root    # noqa: F401  (root is a fixture)

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SVG = "{http://www.w3.org/2000/svg}"


def bracket_drawing():
    """A plate with a hole on an A4 sheet: a front and a top view, a length dimension and a diameter dimension."""
    shape = K.cut(BRepPrimAPI_MakeBox(60.0, 40.0, 10.0).Shape(), K.cylinder((15, 20, -1), (0, 0, 1), 4.0, 12.0))
    g = DrawingDoc()
    g.source = {"kind": "studio"}
    g.resolver = lambda src: shape
    g.sheet.update(size="A4")
    g.refresh(notify=False)
    top = g.add_view(*DIRECTIONS["Top"], (150, 150), checkpoint=False)
    front = g.add_view(*DIRECTIONS["Front"], (150, 250), checkpoint=False)
    verts = [(P, ex) for kind, P, _xy, ex in g.snap_points(front) if kind == "vertex"]
    lo = min(verts, key=lambda t: (t[0][0], t[0][2]))
    hi = max(verts, key=lambda t: (t[0][0], -t[0][2]))
    end = lambda t: {"kind": "vertex", "p": [float(c) for c in t[0]], "i": t[1]["i"], "n": t[1]["n"]}
    g.add_annot({"type": "lin", "view": front["id"], "a": end(lo), "b": end(hi), "orient": "h", "pos": [150, 230]})
    c, _ax, r, _uv, ci = g.circles_in_view(top)[0]
    g.add_annot({"type": "dia", "view": top["id"], "pos": [180, 180],
                 "a": {"kind": "centre", "p": [float(x) for x in c], "r": r, "i": ci, "n": len(g._snapdata()[1])}})
    return g


def test_to_svg_is_xml_sized_in_mm_and_holds_the_dimension_text():
    g = bracket_drawing()
    root_el = ET.fromstring(DE.to_svg(g))
    W, H = g.sheet_size()
    assert root_el.tag == SVG + "svg"
    assert root_el.get("width") == f"{W:g}mm" and root_el.get("height") == f"{H:g}mm"
    assert [float(x) for x in root_el.get("viewBox").split()] == [0, 0, W, H]
    texts = [t.text for t in root_el.iter(SVG + "text")]
    assert "60" in texts and "Ø8" in texts
    assert any(el.tag in (SVG + "path", SVG + "circle") for el in root_el.iter())
    assert not any(el.get("data-layer") == "TRIM" for el in root_el.iter())


def test_to_svg_portrait_swaps_the_size():
    g = bracket_drawing()
    g.sheet["portrait"] = True
    root_el = ET.fromstring(DE.to_svg(g))
    W, H = g.sheet_size()
    assert W < H and root_el.get("width") == f"{W:g}mm"


def test_importing_drawing_export_loads_no_qt_module():
    code = ("import sys, freeshape.drawing_export;"
            "bad = sorted(m for m in sys.modules if m.split('.')[0].startswith(('PySide', 'PyQt', 'shiboken', 'Qt')));"
            "print(bad); sys.exit(1 if bad else 0)")
    done = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True)
    assert done.returncode == 0, done.stdout + done.stderr


def test_the_desktop_svg_export_writes_the_same_file_as_to_svg(tmp_path):
    from freeshape.ui import drawing_ui as DU
    g = bracket_drawing()
    path = str(tmp_path / "d.svg")
    DU.export_svg(g, path)
    with open(path, encoding="utf-8") as f:
        assert f.read() == DE.to_svg(g)


def test_dxf_bytes_open_with_ezdxf(tmp_path):
    path = tmp_path / "d.dxf"
    path.write_bytes(DE.dxf_bytes(bracket_drawing()))
    assert len(ezdxf.readfile(str(path)).modelspace()) > 0


def _drawing_tab(root_fx):
    r = root_fx()
    doc_id, _ = r.copy(BRACKET, "Bracket")
    r.ok("POST", f"/documents/{doc_id}/open")
    parts = wire.from_wire(r.request("GET", f"/documents/{doc_id}/tabs/T1/outputs")[1]).parts
    tab = r.ok("POST", f"/documents/{doc_id}/tabs", {"kind": "drawing", "name": "Bracket sheet"}, expect=201)["tab"]["id"]
    src = {"kind": "studio", "tab": "T1", "part": parts[0].id, "studio_name": "bracket"}
    r.ok("POST", f"/documents/{doc_id}/tabs/{tab}/edit", {"op": "set_source", "source": src})
    r.ok("POST", f"/documents/{doc_id}/tabs/{tab}/edit", {"op": "auto_layout"})
    return r, doc_id, tab


def test_the_svg_route_downloads_the_sheet_and_writes_nothing_on_the_server(root, tmp_path):
    r, doc_id, tab = _drawing_tab(root)
    before = sorted(os.listdir(r.root))
    status, body = r.request("GET", f"/documents/{doc_id}/tabs/{tab}/drawing.svg")
    assert status == 200
    root_el = ET.fromstring(body)
    assert root_el.get("width").endswith("mm") and list(root_el.iter(SVG + "path"))
    assert sorted(os.listdir(r.root)) == before


def test_the_dxf_route_bytes_open_with_ezdxf(root, tmp_path):
    r, doc_id, tab = _drawing_tab(root)
    status, body = r.request("GET", f"/documents/{doc_id}/tabs/{tab}/drawing.dxf")
    assert status == 200 and isinstance(body, bytes)
    path = tmp_path / "served.dxf"
    path.write_bytes(body)
    assert len(ezdxf.readfile(str(path)).modelspace()) > 0


def test_the_routes_send_an_attachment_named_for_the_tab(root):
    r, doc_id, tab = _drawing_tab(root)
    for ext, ctype in (("svg", "image/svg+xml"), ("dxf", "application/dxf")):
        import http.client
        c = http.client.HTTPConnection("127.0.0.1", r.port, timeout=90)
        try:
            c.putrequest("GET", f"/documents/{doc_id}/tabs/{tab}/drawing.{ext}", skip_host=True)
            c.putheader("Host", f"127.0.0.1:{r.port}")
            c.endheaders()
            resp = c.getresponse()
            resp.read()
            assert resp.status == 200 and resp.getheader("Content-Type") == ctype
            assert resp.getheader("Content-Disposition").startswith(
                f'attachment; filename="Bracket sheet.{ext}"')
        finally:
            c.close()


def test_a_tab_that_is_not_a_drawing_is_refused(root):
    r, doc_id, _tab = _drawing_tab(root)
    status, payload = r.request("GET", f"/documents/{doc_id}/tabs/T1/drawing.svg")
    assert status == 400 and "drawing" in payload["error"]
    status, _ = r.request("GET", f"/documents/{doc_id}/tabs/nope/drawing.dxf")
    assert status == 404


def _pdf_text(data):
    """The text strings of an uncompressed reportlab page stream."""
    import re
    return " ".join(m.decode("latin1") for m in re.findall(rb"\(((?:[^()\\]|\\.)*)\)\s*Tj", data))


def test_to_pdf_is_one_page_the_sheet_size_with_the_title():
    import re
    g = bracket_drawing()
    data = DE.to_pdf(g)
    assert data.startswith(b"%PDF")
    assert len(re.findall(rb"/Type /Page\b", data)) == 1
    box = [float(x) for x in re.search(rb"/MediaBox \[ ([^\]]+) \]", data).group(1).split()]
    W, H = g.sheet_size()
    assert abs(box[2] - box[0] - W * 72 / 25.4) < 1 and abs(box[3] - box[1] - H * 72 / 25.4) < 1
    assert f"/Title ({g.title_value('title')})".encode() in data
    assert str(g.title_value("title")) in _pdf_text(data)
    assert b"/BaseFont /Helvetica" in data


def test_to_pdf_is_the_same_bytes_twice():
    g = bracket_drawing()
    assert DE.to_pdf(g) == DE.to_pdf(g)


def test_the_desktop_pdf_export_writes_the_same_file_as_to_pdf(tmp_path):
    from freeshape.ui import drawing_ui as DU
    g = bracket_drawing()
    path = str(tmp_path / "d.pdf")
    DU.export_pdf(g, path)
    with open(path, "rb") as f:
        assert f.read() == DE.to_pdf(g)


def test_the_pdf_route_downloads_the_sheet(root):
    r, doc_id, tab = _drawing_tab(root)
    import http.client
    c = http.client.HTTPConnection("127.0.0.1", r.port, timeout=90)
    try:
        c.putrequest("GET", f"/documents/{doc_id}/tabs/{tab}/drawing.pdf", skip_host=True)
        c.putheader("Host", f"127.0.0.1:{r.port}")
        c.endheaders()
        resp = c.getresponse()
        data = resp.read()
        assert resp.status == 200 and resp.getheader("Content-Type") == "application/pdf"
        assert resp.getheader("Content-Disposition").startswith('attachment; filename="Bracket sheet.pdf"')
        assert data.startswith(b"%PDF")
    finally:
        c.close()
