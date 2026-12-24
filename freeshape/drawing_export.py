"""Drawing exports that need no Qt (I4.10): the sheet as SVG and as DXF bytes.

`to_svg(doc)` writes `DrawingDoc.items()` (paper-space items in mm, y up) as an SVG sized in millimetres, one user
unit per mm. The desktop's `export_svg` and the server's `drawing.svg` route both call it, so they write the same
file. `dxf_bytes(doc)` runs `drawing.export_dxf` into a temporary file and reads the bytes back, so the server's
`drawing.dxf` route writes nothing outside the system temp folder.
"""
from __future__ import annotations

import math
import os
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


def export_bytes(doc, fmt):
    """`{"data": bytes, "skipped": []}` for fmt "svg" or "dxf" (the engine's export shape)."""
    if fmt == "svg":
        return {"data": to_svg(doc).encode("utf-8"), "skipped": []}
    if fmt == "dxf":
        return {"data": dxf_bytes(doc), "skipped": []}
    raise ValueError(f"a drawing exports to svg or dxf, not {fmt!r}")
