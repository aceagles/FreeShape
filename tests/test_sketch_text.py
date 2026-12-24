"""I3.8: text in a sketch session: SketchSession.add_text / set_text, the `sketch.text` and `sketch.text.set`
messages, the outlines every sketch state carries, and GET /fonts. Each test builds what it needs, so each passes alone."""
import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import aiohttp  # noqa: E402
import pytest  # noqa: E402

from freeshape.sketch import Sketch  # noqa: E402
from freeshape.sketch_session import MAX_TEXT, SketchError, SketchSession  # noqa: E402
from test_sketch_session import TOP, _ask, _connect, _open_doc, _run, root  # noqa: E402,F401


def _new():
    return SketchSession("D1", "T1", None, TOP, Sketch().to_dict(), name="Sketch 1")


def _box(loops):
    pts = [p for loop in loops for p in loop]
    xs, ys = [p[0] for p in pts], [p[1] for p in pts]
    return max(xs) - min(xs), max(ys) - min(ys)


def test_add_text_FS_gives_one_text_entity_with_at_least_two_outline_loops():
    s = _new()
    got = s.add_text({"at": [5, 7], "text": "FS"})
    texts = [k for k, e in s.sk.entities.items() if e["type"] == "text"]
    assert texts == [got["entity"]] and len(s.undo_stack) == 1
    v = s.view()
    assert len(v["outlines"][got["entity"]]) >= 2
    assert v["sketch"]["entities"][got["entity"]]["text"] == "FS"
    s.undo()
    assert not s.sk.entities and "outlines" not in s.view()


def test_changing_the_size_scales_the_outline_box():
    s = _new()
    eid = s.add_text({"at": [0, 0], "text": "FS", "size": 10})["entity"]
    w1, h1 = _box(s.view()["outlines"][eid])
    s.set_text({"entity": eid, "size": 20})
    w2, h2 = _box(s.view()["outlines"][eid])
    assert w2 == pytest.approx(2 * w1, rel=0.05) and h2 == pytest.approx(2 * h1, rel=0.05)
    assert len(s.undo_stack) == 2


def test_an_unknown_font_draws_with_the_fallback_and_the_reply_names_it():
    s = _new()
    got = s.add_text({"at": [0, 0], "text": "FS", "font": "NoSuchFontXyz"})
    assert got["font"] == "NoSuchFontXyz" and got["fallback"] is True
    assert got["used"] and got["used"] != "NoSuchFontXyz"
    assert len(s.view()["outlines"][got["entity"]]) >= 2
    known = s.set_text({"entity": got["entity"], "font": got["used"]})
    assert known["fallback"] is False and known["used"] == got["used"]


def test_bad_text_is_refused_and_leaves_the_sketch_as_it_was():
    s = _new()
    eid = s.add_text({"at": [0, 0], "text": "A"})["entity"]
    before, depth = s.view(), len(s.undo_stack)
    for body in ({"at": [0, 0], "text": "x" * (MAX_TEXT + 1)}, {"at": [0, 0], "text": ""}, {"at": [0, 0]},
                 {"at": [0, 0], "text": "A", "size": 0}, {"at": [0, 0], "text": "A", "bold": "yes"},
                 {"at": [0, 0], "text": "A", "font": ""}, {"at": [0, 0], "text": "A", "colour": 1},
                 {"text": "A"}):
        with pytest.raises(SketchError):
            s.add_text(body)
    for body in ({"entity": "zz", "size": 3}, {"entity": eid}, {"entity": eid, "text": "y" * (MAX_TEXT + 1)}):
        with pytest.raises(SketchError):
            s.set_text(body)
    assert s.view() == before and len(s.undo_stack) == depth
    assert s.add_text({"at": [0, 0], "text": "y" * MAX_TEXT})["entity"]


def test_text_served_over_the_socket_and_get_fonts(root):
    r = root()
    _open_doc(r)

    async def go():
        async with aiohttp.ClientSession() as http:
            async with http.get(f"{r.base}/fonts") as resp:
                assert resp.status == 200
                fonts = (await resp.json())["fonts"]
            assert fonts and all(isinstance(f, str) and f for f in fonts)
            async with http.get(f"{r.base}/fonts") as resp:
                assert (await resp.json())["fonts"] == fonts
            ws = await _connect(http, r)
            op = await _ask(ws, {"type": "sketch.open", "document": r.doc, "tab": "T1", "plane": TOP})
            assert op["type"] == "sketch.opened"
            got = await _ask(ws, {"type": "sketch.text", "at": [10, 20], "text": "FS", "font": fonts[0]})
            assert got["type"] == "sketch.changed" and got["made"]["fallback"] is False
            eid = got["made"]["entity"]
            assert len(got["outlines"][eid]) >= 2
            got = await _ask(ws, {"type": "sketch.text.set", "entity": eid, "size": 30, "font": "NoSuchFontXyz"})
            assert got["type"] == "sketch.changed" and got["made"]["fallback"] is True
            state = await _ask(ws, {"type": "sketch.state"})
            assert len(state["outlines"][eid]) >= 2
            bad = await _ask(ws, {"type": "sketch.text", "at": [0, 0], "text": "x" * 201})
            assert bad["type"] == "error" and bad["for"] == "sketch.text"
            bad = await _ask(ws, {"type": "sketch.text.set", "entity": "zz", "size": 3})
            assert bad["type"] == "error" and bad["for"] == "sketch.text.set"
            await ws.close()
    _run(go(), 300)
