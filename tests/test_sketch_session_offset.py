"""FS-78: the sketch Offset tool on the server (SketchSession.offset and the `sketch.offset` message; shape in the
serve.py docstring, "Mirror and patterns"). sketch_ops.offset, the desktop's Offset, does the geometry. Each test
builds what it needs, so each passes alone."""
import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import aiohttp  # noqa: E402
import pytest  # noqa: E402

from freeshape.sketch_session import SketchError, SketchSession  # noqa: E402
from test_sketch_session import (TOP, _ask, _connect, _open_doc, _run, root)  # noqa: E402,F401


def _new(variables=None):
    s = SketchSession("D1", "T1", None, TOP, None, name="Sketch 1")
    s.variables = dict(variables or {})
    return s


def _line(s, a, b):
    return s.add({"shape": "line", "picks": [list(a), list(b)]})["entities"][0]


def _ends(s, eid):
    e = s.sk.entities[eid]
    return sorted((round(float(s.sk.P(e[k])[0]), 6), round(float(s.sk.P(e[k])[1]), 6)) for k in ("p1", "p2"))


def _snapshot(s):
    return s.sk.to_dict(), s._status, list(s.undo_stack), list(s.redo_stack)


def _offsets(s):
    return [c for c in s.sk.constraints if c["type"] == "offset"]


def test_a_line_offsets_to_its_left_for_a_positive_distance_and_to_its_right_for_a_negative_one():
    s = _new()
    lid = _line(s, (0, 0), (10, 0))
    made = s.offset({"entity": lid, "distance": 3})
    assert len(made["entities"]) == 1
    assert _ends(s, made["entities"][0]) == [(0.0, 3.0), (10.0, 3.0)]
    dim = next(c for c in s.sk.constraints if c["id"] == made["constraint"])
    assert dim["type"] == "offset" and dim["value"] == pytest.approx(3.0)
    other = s.offset({"entity": lid, "distance": -2})
    assert _ends(s, other["entities"][0]) == [(0.0, -2.0), (10.0, -2.0)]
    # each offset is one undo step
    s.undo()
    assert other["entities"][0] not in s.sk.entities and made["entities"][0] in s.sk.entities
    s.undo()
    assert list(s.sk.entities) == [lid]


def test_both_sides_makes_two_copies_held_by_one_dimension():
    s = _new()
    lid = _line(s, (0, 0), (10, 0))
    made = s.offset({"entity": lid, "distance": 4, "both": True})
    assert len(made["entities"]) == 2
    assert sorted(_ends(s, e)[0][1] for e in made["entities"]) == [-4.0, 4.0]
    assert [c["id"] for c in _offsets(s)] == [made["constraint"]]
    # the one dimension drives both copies
    s.dimension_set({"constraint": made["constraint"], "value": 1.5})
    assert sorted(_ends(s, e)[0][1] for e in made["entities"]) == [-1.5, 1.5]


def test_a_closed_chain_offsets_as_a_whole_outward_for_positive_and_inward_for_negative():
    s = _new()
    rect = s.add({"shape": "rect", "picks": [[0, 0], [20, 10]]})["entities"]
    out = s.offset({"entity": rect[0], "distance": 2})
    assert len(out["entities"]) == 4
    pts = {p for e in out["entities"] for p in _ends(s, e)}
    assert pts == {(-2.0, -2.0), (22.0, -2.0), (22.0, 12.0), (-2.0, 12.0)}
    inn = s.offset({"entity": rect[2], "distance": -3})
    pts = {p for e in inn["entities"] for p in _ends(s, e)}
    assert pts == {(3.0, 3.0), (17.0, 3.0), (17.0, 7.0), (3.0, 7.0)}


def test_a_circle_grows_for_positive_shrinks_for_negative_and_refuses_a_distance_past_its_centre():
    s = _new()
    cid = s.add({"shape": "circle", "picks": [[0, 0]], "radius": 10})["entities"][0]
    big = s.offset({"entity": cid, "distance": 2})["entities"][0]
    small = s.offset({"entity": cid, "distance": -4})["entities"][0]
    assert s.sk.radius(big) == pytest.approx(12.0) and s.sk.radius(small) == pytest.approx(6.0)
    before = _snapshot(s)
    with pytest.raises(SketchError, match="offset.distance: Offset is too large"):
        s.offset({"entity": cid, "distance": -10})
    assert _snapshot(s) == before


def test_a_distance_that_names_a_variable_keeps_its_text_on_the_dimension():
    s = _new({"gap": 2.5})
    lid = _line(s, (0, 0), (10, 0))
    made = s.offset({"entity": lid, "distance": "#gap*2"})
    dim = next(c for c in s.sk.constraints if c["id"] == made["constraint"])
    assert dim["value"] == pytest.approx(5.0) and dim["expr"] == "#gap*2"
    plain = s.offset({"entity": lid, "distance": "2+1"})
    assert "expr" not in next(c for c in s.sk.constraints if c["id"] == plain["constraint"])


def test_a_preview_changes_nothing_and_names_the_entities_the_real_call_makes():
    s = _new()
    lid = _line(s, (0, 0), (10, 0))
    before = _snapshot(s)
    seen = s.offset({"entity": lid, "distance": 3, "preview": True})
    assert _snapshot(s) == before
    assert [sorted(map(tuple, line)) for line in seen["outlines"]] == [[(0.0, 3.0), (10.0, 3.0)]]
    made = s.offset({"entity": lid, "distance": 3})
    assert made == seen["made"]


def test_bad_input_is_refused_naming_the_field_and_the_sketch_is_as_it_was():
    s = _new()
    lid = _line(s, (0, 0), (10, 0))
    pt = s.add({"shape": "point", "picks": [[5, 5]]})["entities"][0]
    before = _snapshot(s)
    for body, word in (({"entity": "zz", "distance": 1}, "offset.entity"),
                       ({"entity": pt, "distance": 1}, "offset.entity"),
                       ({"entity": lid}, "offset.distance"),
                       ({"entity": lid, "distance": 0}, "offset.distance"),
                       ({"entity": lid, "distance": "#nope"}, "offset.distance"),
                       ({"entity": lid, "distance": 1, "both": 1}, "offset.both"),
                       ({"entity": lid, "distance": 1, "preview": "yes"}, "preview"),
                       ({"entity": lid, "distance": 1, "side": "left"}, "offset.side")):
        with pytest.raises(SketchError, match=word):
            s.offset(body)
        assert _snapshot(s) == before, body


def test_sketch_offset_over_the_socket_previews_then_makes_one_undo_step(root):
    r = root()
    _open_doc(r)

    async def go():
        async with aiohttp.ClientSession() as http:
            ws = await _connect(http, r)
            op = await _ask(ws, {"type": "sketch.open", "document": r.doc, "tab": "T1", "plane": TOP})
            assert op["type"] == "sketch.opened"
            line = await _ask(ws, {"type": "sketch.add", "shape": "line", "picks": [[1000, 1000], [1010, 1000]]})
            lid = line["made"]["entities"][0]
            count = len(line["sketch"]["entities"])
            seen = await _ask(ws, {"type": "sketch.offset", "entity": lid, "distance": 2, "preview": True})
            assert seen["type"] == "sketch.previewed" and seen["for"] == "sketch.offset"
            assert sorted(map(tuple, seen["outlines"][0])) == [(1000.0, 1002.0), (1010.0, 1002.0)]
            got = await _ask(ws, {"type": "sketch.offset", "entity": lid, "distance": 2, "both": True})
            assert got["type"] == "sketch.changed" and len(got["made"]["entities"]) == 2
            assert len(got["sketch"]["entities"]) == count + 2 and got["can_undo"] is True
            assert any(c["id"] == got["made"]["constraint"] and c["type"] == "offset"
                       for c in got["sketch"]["constraints"])
            bad = await _ask(ws, {"type": "sketch.offset", "entity": lid, "distance": 0})
            assert bad["type"] == "error" and bad["for"] == "sketch.offset" and "distance" in bad["message"]
            undone = await _ask(ws, {"type": "sketch.undo"})
            assert len(undone["sketch"]["entities"]) == count
            await ws.close()
    _run(go(), 300)
