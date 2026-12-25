"""I3.10: POST /documents/<id>/tabs/<tab>/sketch/import, a DXF or SVG file into the client's open sketch as one step
(shapes in the serve.py docstring, "Sketch sessions"). Each test opens its own Document and sketch, so each passes alone."""
import io
import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import aiohttp  # noqa: E402
import pytest  # noqa: E402

from freeshape import kernel as K  # noqa: E402
from freeshape.sketch import Sketch  # noqa: E402
from test_sketch_session import A, RECT, TOP, _ask, _connect, _open_doc, _run, root  # noqa: E402,F401

ezdxf = pytest.importorskip("ezdxf", reason="ezdxf is not installed")


def _dxf_square(side=10.0):
    doc = ezdxf.new("R2010")
    doc.header["$INSUNITS"] = 4
    pts = [(0, 0), (side, 0), (side, side), (0, side)]
    for i in range(4):
        doc.modelspace().add_line(pts[i], pts[(i + 1) % 4])
    out = io.StringIO()
    doc.write(out)
    return out.getvalue().encode("utf-8")


SVG_SQUARE = (b'<svg xmlns="http://www.w3.org/2000/svg" width="10mm" height="10mm" viewBox="0 0 10 10">'
              b'<path d="M0 0H10V10H0Z"/></svg>')


def _lines(sketch):
    return [k for k, e in sketch["entities"].items() if e["type"] == "line"]


def _regions(sketch):
    return len(K.sketch_regions(K.std_plane("Top"), Sketch.from_dict(sketch).curves()))


async def _upload(s, r, query, data, client=A, ctype="application/octet-stream", tab="T1"):
    headers = {"Content-Type": ctype}
    if client is not None:
        headers["X-Client-Id"] = client
    async with s.post(f"{r.base}/documents/{r.doc}/tabs/{tab}/sketch/import{query}", data=data, headers=headers) as resp:
        return resp.status, await resp.json()


async def _sketch(s, r):
    ws = await _connect(s, r)
    got = await _ask(ws, {"type": "sketch.open", "document": r.doc, "tab": "T1", "plane": TOP})
    assert got["type"] == "sketch.opened"
    return ws


def test_a_dxf_square_gives_four_lines_and_one_region_as_one_undo_step(root):
    r = root()
    _open_doc(r)

    async def go():
        async with aiohttp.ClientSession() as s:
            ws = await _sketch(s, r)
            status, got = await _upload(s, r, "?name=square.dxf", _dxf_square())
            assert status == 200, got
            assert got["type"] == "sketch.changed" and len(_lines(got["sketch"])) == 4 and _regions(got["sketch"]) == 1
            assert len(got["made"]["entities"]) == 4 and got["can_undo"] is True
            state = await _ask(ws, {"type": "sketch.state"})
            assert len(_lines(state["sketch"])) == 4
            back = await _ask(ws, {"type": "sketch.undo"})
            assert _lines(back["sketch"]) == [] and back["can_undo"] is False        # the one step
            await ws.close()
    _run(go())


def test_an_svg_square_gives_four_lines_and_one_region_as_one_undo_step(root):
    r = root()
    _open_doc(r)

    async def go():
        async with aiohttp.ClientSession() as s:
            ws = await _sketch(s, r)
            status, got = await _upload(s, r, "?name=square.svg", SVG_SQUARE)
            assert status == 200, got
            assert len(_lines(got["sketch"])) == 4 and _regions(got["sketch"]) == 1
            back = await _ask(ws, {"type": "sketch.undo"})
            assert _lines(back["sketch"]) == [] and back["can_undo"] is False
            await ws.close()
    _run(go())


def test_scale_and_a_placement_point_move_the_square(root):
    r = root()
    _open_doc(r)

    async def go():
        async with aiohttp.ClientSession() as s:
            ws = await _sketch(s, r)
            status, got = await _upload(s, r, "?name=square.dxf&scale=2&x=100&y=50", _dxf_square())
            assert status == 200, got
            x0, y0, x1, y1 = got["made"]["bbox"]
            assert (x0, y0, x1, y1) == pytest.approx((90, 40, 110, 60))               # 20 mm wide, centred on (100, 50)
            await ws.close()
    _run(go())


def test_a_file_that_is_neither_is_refused_and_nothing_changes(root):
    r = root()
    _open_doc(r)

    async def go():
        async with aiohttp.ClientSession() as s:
            ws = await _sketch(s, r)
            await _ask(ws, {"type": "sketch.add", **RECT})
            before = await _ask(ws, {"type": "sketch.state"})
            for query, data in (("?name=notes.txt", b"hello\n"), ("?name=bad.dxf", b"not a drawing\nat all\n"),
                                ("?name=bad.svg", b"<html></html>"), ("?name=no_lines.dxf", b"0\nSECTION\n0\nENDSEC\n0\nEOF\n"),
                                ("?name=one.dxf", b"x"), ("", b"x"), ("?name=a.dxf&scale=0", _dxf_square()),
                                ("?name=a.dxf&scale=abc", _dxf_square()), ("?name=a.dxf&x=1", _dxf_square())):
                status, got = await _upload(s, r, query, data)
                assert status == 400 and "error" in got, (query, status, got)
            after = await _ask(ws, {"type": "sketch.state"})
            assert after["sketch"] == before["sketch"] and len(after["sketch"]["entities"]) == 4
            await ws.close()
    _run(go())


def test_a_name_holding_a_path_is_cut_to_its_last_part_and_never_opened(root, tmp_path):
    r = root()
    _open_doc(r)
    planted = tmp_path / "secret.dxf"
    planted.write_bytes(_dxf_square(50.0))               # a file on the server that a path name could reach

    async def go():
        async with aiohttp.ClientSession() as s:
            ws = await _sketch(s, r)
            status, got = await _upload(s, r, f"?name={planted}", b"junk\nnot dxf\n")
            assert status == 400 and _lines((await _ask(ws, {"type": "sketch.state"}))["sketch"]) == []
            for name in ("../../etc/dir/square.dxf", "C:\\\\drawings\\\\square.dxf"):
                status, got = await _upload(s, r, "?name=" + name.replace("\\", "%5C"), _dxf_square())
                assert status == 200, got
                assert got["made"]["name"] == "square.dxf"
            await ws.close()
    _run(go())


def test_no_open_sketch_a_wrong_type_and_a_missing_client_id_are_refused(root):
    r = root()
    _open_doc(r)

    async def go():
        async with aiohttp.ClientSession() as s:
            status, got = await _upload(s, r, "?name=a.dxf", _dxf_square())
            assert status == 400 and "sketch" in got["error"]
            ws = await _sketch(s, r)
            assert (await _upload(s, r, "?name=a.dxf", _dxf_square(), ctype="application/json"))[0] == 415
            assert (await _upload(s, r, "?name=a.dxf", _dxf_square(), client=None))[0] == 400
            assert (await _upload(s, r, "?name=a.dxf", _dxf_square(), tab="T9"))[0] == 404
            await ws.close()
    _run(go())
