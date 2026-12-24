"""Drawing exports that need no Qt (I4.10, I4.11): the sheet as SVG, as DXF bytes and as a PDF.

`to_svg(doc)` writes `DrawingDoc.items()` (paper-space items in mm, y up) as an SVG sized in millimetres, one user
unit per mm. The desktop's `export_svg` and the server's `drawing.svg` route both call it, so they write the same
file. `dxf_bytes(doc)` runs `drawing.export_dxf` into a temporary file and reads the bytes back, so the server's
`drawing.dxf` route writes nothing outside the system temp folder. `to_pdf(doc)` draws the same items with reportlab
(BSD) onto one page the size of the sheet, in the base PDF font Helvetica, so text looks the same on every machine.
"""
from __future__ import annotations

import math
import os
import io
import tempfile
from xml.sax.saxutils import escape, quoteattr

from . import drawing as DW

# layer -> stroke colour (the same values as the desktop canvas)
LAYER_COLOR = {
    "TRIM": "#bec2c8", "BORDER": "#14161a", "BORDER_THIN": "#14161a", "BORDER_TEXT": "#282c32", "TITLE": "#14161a",
    "TITLE_THIN": "#282c32", "TITLE_LABEL": "#787e86", "TITLE_TEXT": "#14161a", "VISIBLE": "#0e1014",
    "HIDDEN": "#464c56", "TANGENT": "#8c929a", "CENTER": "#464c56", "DIM": "#0e1014", "DIM_LOST": "#d93025",
    "NOTE": "#0e1014", "BEND": "#c82828", "HATCH": "#464c56", "CUT": "#0e1014", "CUT_THICK": "#0e1014",
    "DETAIL": "#0e1014", "BOM": "#0e1014", "BOM_THICK": "#0e1014", "BALLOON": "#0e1014",
}
_BLACK = "#000000"
_CAP_RATIO = 0.716      # Arial's capital height / font size
_DESCENT = 0.212        # Arial's descent / font size
_ANCHOR = {"left": "start", "center": "middle", "right": "end"}


def _n(v):
    s = f"{float(v):.4f}".rstrip("0").rstrip(".")
    return "0" if s in ("", "-0") else s


def _arc_path(c, r, a0, a1, H):
    if a1 < a0:
        a1 += 360.0
    span = a1 - a0
    if span >= 360.0:
        span = 359.999
    p0 = (c[0] + r * math.cos(math.radians(a0)), c[1] + r * math.sin(math.radians(a0)))
    p1 = (c[0] + r * math.cos(math.radians(a0 + span)), c[1] + r * math.sin(math.radians(a0 + span)))
    large = 1 if span > 180.0 else 0
    return (f"M{_n(p0[0])} {_n(H - p0[1])}A{_n(r)} {_n(r)} 0 {large} 0 {_n(p1[0])} {_n(H - p1[1])}")


def _text(it, H):
    _k, layer, _o, pos, txt, h, ang, ha, va = it
    fs = h / _CAP_RATIO
    dy = {"baseline": 0.0, "bottom": -_DESCENT * fs, "middle": h / 2, "top": h}.get(va, 0.0)
    x, y = pos[0], H - pos[1]
    rot = f' transform="rotate({_n(-ang)} {_n(x)} {_n(y)})"' if ang else ""
    return (f'<text x="{_n(x)}" y="{_n(y + dy)}" font-size="{_n(fs)}" text-anchor="{_ANCHOR.get(ha, "start")}"'
            f' fill="{LAYER_COLOR.get(layer, _BLACK)}"{rot}>{escape(str(txt))}</text>')


def to_svg(doc) -> str:
    """The sheet as an SVG document: width/height in mm, viewBox in mm (1 user unit = 1 mm), white background."""
    W, H = doc.sheet_size()
    strokes, fills, texts = {}, {}, []
    for it in doc.items():
        kind, layer = it[0], it[1]
        if kind == "text":
            texts.append(_text(it, H))
        elif kind == "tri":
            pts = " ".join(f"{_n(p[0])},{_n(H - p[1])}" for p in it[3:6])
            fills.setdefault(layer, []).append(f'<polygon points="{pts}"/>')
        elif layer == "TRIM":
            continue                                    # print mode: the trim line is not drawn
        elif kind == "line":
            a, b = it[3], it[4]
            strokes.setdefault(layer, []).append(
                f'<path d="M{_n(a[0])} {_n(H - a[1])}L{_n(b[0])} {_n(H - b[1])}"/>')
        elif kind == "circle":
            c, r = it[3], it[4]
            strokes.setdefault(layer, []).append(f'<circle cx="{_n(c[0])}" cy="{_n(H - c[1])}" r="{_n(r)}"/>')
        elif kind == "arc":
            strokes.setdefault(layer, []).append(f'<path d="{_arc_path(it[3], it[4], it[5], it[6], H)}"/>')
        elif kind == "poly":
            pts = " ".join(f"{_n(p[0])},{_n(H - p[1])}" for p in it[3])
            strokes.setdefault(layer, []).append(f'<polyline points="{pts}"/>')
    out = [f'<?xml version="1.0" encoding="UTF-8"?>\n'
           f'<svg xmlns="http://www.w3.org/2000/svg" width="{_n(W)}mm" height="{_n(H)}mm" '
           f'viewBox="0 0 {_n(W)} {_n(H)}">',
           f'<title>{escape(str(doc.title_value("title")))}</title>', "<desc>FreeShape drawing</desc>",
           f'<rect x="0" y="0" width="{_n(W)}" height="{_n(H)}" fill="#ffffff"/>']
    for layer, parts in strokes.items():
        wd, dash, _c, _lt = DW.LAYER_STYLE.get(layer, (0.25, None, 7, ""))
        extra = f' stroke-dasharray="{" ".join(_n(x) for x in dash)}" stroke-linecap="butt"' if dash \
            else ' stroke-linecap="round"'
        out.append(f'<g data-layer={quoteattr(layer)} fill="none" stroke="{LAYER_COLOR.get(layer, _BLACK)}" '
                   f'stroke-width="{_n(wd)}" stroke-linejoin="round"{extra}>')
        out.extend(parts)
        out.append("</g>")
    for layer, parts in fills.items():
        out.append(f'<g data-layer={quoteattr(layer)} fill="{LAYER_COLOR.get(layer, _BLACK)}" stroke="none">')
        out.extend(parts)
        out.append("</g>")
    if texts:
        out.append('<g font-family="Arial, Helvetica, sans-serif">')
        out.extend(texts)
        out.append("</g>")
    out.append("</svg>\n")
    return "\n".join(out)


def dxf_bytes(doc, full_size=False) -> bytes:
    """`drawing.export_dxf` into a temporary file, read back and removed."""
    fd, path = tempfile.mkstemp(suffix=".dxf")
    os.close(fd)
    try:
        DW.export_dxf(doc, path, full_size=full_size)
        with open(path, "rb") as f:
            return f.read()
    finally:
        os.unlink(path)


_MM = 72.0 / 25.4       # PDF points per millimetre
_PDF_FONT = "Helvetica"


def _hex_rgb(h):
    return tuple(int(h[i:i + 2], 16) / 255.0 for i in (1, 3, 5))


def to_pdf(doc) -> bytes:
    """The sheet as a one-page PDF: the page is the sheet's size in points, the document title is the title block's
    title, drawn from `doc.items()` in Helvetica. Page streams are left uncompressed so the file is the same bytes
    for the same drawing and its text can be read back."""
    from reportlab.pdfgen import canvas

    W, H = doc.sheet_size()
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=(W * _MM, H * _MM), pageCompression=0, invariant=1)
    title = str(doc.title_value("title"))
    c.setTitle(title)
    c.setCreator("FreeShape")
    c.setAuthor("")
    c.scale(_MM, _MM)                                   # user units are mm, y up, as the items are
    c.setLineJoin(1)
    last_layer = None
    for it in doc.items():
        kind, layer = it[0], it[1]
        if kind != "text" and kind != "tri" and layer == "TRIM":
            continue                                    # print mode: the trim line is not drawn
        rgb = _hex_rgb(LAYER_COLOR.get(layer, _BLACK))
        if layer != last_layer:
            wd, dash, _c, _lt = DW.LAYER_STYLE.get(layer, (0.25, None, 7, ""))
            c.setLineWidth(wd)
            c.setDash(list(dash) if dash else [])
            c.setLineCap(0 if dash else 1)
            last_layer = layer
        c.setStrokeColorRGB(*rgb)
        c.setFillColorRGB(*rgb)
        if kind == "text":
            _k, _l, _o, pos, txt, h, ang, ha, va = it
            fs = h / _CAP_RATIO
            dy = {"baseline": 0.0, "bottom": _DESCENT * fs, "middle": -h / 2, "top": -h}.get(va, 0.0)
            c.saveState()
            c.translate(pos[0], pos[1])
            c.rotate(ang)
            c.setFont(_PDF_FONT, fs)
            {"left": c.drawString, "center": c.drawCentredString, "right": c.drawRightString}.get(
                ha, c.drawString)(0, dy, str(txt))
            c.restoreState()
        elif kind == "tri":
            p = c.beginPath()
            p.moveTo(*it[3][:2])
            p.lineTo(*it[4][:2])
            p.lineTo(*it[5][:2])
            p.close()
            c.drawPath(p, stroke=0, fill=1)
        elif kind == "line":
            c.line(it[3][0], it[3][1], it[4][0], it[4][1])
        elif kind == "circle":
            c.circle(it[3][0], it[3][1], it[4], stroke=1, fill=0)
        elif kind == "arc":
            ctr, r, a0, a1 = it[3], it[4], it[5], it[6]
            if a1 < a0:
                a1 += 360.0
            p = c.beginPath()
            p.arc(ctr[0] - r, ctr[1] - r, ctr[0] + r, ctr[1] + r, startAng=a0, extent=min(a1 - a0, 359.999))
            c.drawPath(p, stroke=1, fill=0)
        elif kind == "poly":
            pts = it[3]
            if len(pts) > 1:
                p = c.beginPath()
                p.moveTo(*pts[0][:2])
                for q in pts[1:]:
                    p.lineTo(*q[:2])
                c.drawPath(p, stroke=1, fill=0)
    c.showPage()
    c.save()
    return buf.getvalue()


def export_bytes(doc, fmt):
    """`{"data": bytes, "skipped": []}` for fmt "svg", "dxf" or "pdf" (the engine's export shape)."""
    if fmt == "svg":
        return {"data": to_svg(doc).encode("utf-8"), "skipped": []}
    if fmt == "dxf":
        return {"data": dxf_bytes(doc), "skipped": []}
    if fmt == "pdf":
        return {"data": to_pdf(doc), "skipped": []}
    raise ValueError(f"a drawing exports to svg, dxf or pdf, not {fmt!r}")
