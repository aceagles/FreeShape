"""FS-78: the Browser client's Mate connector on sketch geometry.

The engine's mate_connector takes an ADR 0011 sketch reference ({sketch, entity, role, etype, sig}) and the desktop's
dialog writes one from a click on a sketch line, circle, arc or point (tests/test_ui_sketch_connector.py). Here the
refs route answers the same reference for a pick of sketch geometry by a field that wants an element, the click point
choosing where on the entity, and the dialog accepts it. Driven the way the client drives it, on a copy of the bracket
example: F1 has lines on Front, F4 two points on Top, F6 two arcs on Right."""
from types import SimpleNamespace

import numpy as np
import pytest

from conftest import FRONT, sketch_feature
from freeshape import dialog_schema as DSC
from freeshape import sketchref
from freeshape.document import Document
from test_mate_connector_served import BRACKET, Server, field, item_of, value, face_where, Z


@pytest.fixture
def bracket(tmp_path):
    s = Server(tmp_path, BRACKET)
    try:
        yield s
    finally:
        s.close()


def sketch_of(s, sid):
    return next(k for k in s.outputs().sketches if k.id == sid)


def frame_of(sk, eid, role):
    return sketchref.frame(sk.plane, sk.sketch, eid, role)


def entity(sk, etype):
    return next(e for e, v in sk.sketch["entities"].items() if v["type"] == etype)


def pick(sid, eid, point=None, kind="sketch_line"):
    p = {"part": sid, "kind": kind, "entity": eid}
    return p if point is None else dict(p, point=[float(c) for c in point])


def toward(a, b, t):
    a, b = np.asarray(a, float), np.asarray(b, float)
    return a + (b - a) * t


# ------------------------------------------------------------------------------------------------ the refs route


def test_the_element_row_says_it_takes_sketch_geometry(bracket):
    got = bracket.new()
    label = field(got, "element")["label"]
    assert label == DSC.MATE_ELEMENT_LABEL and "sketch" in label and "Face" in label and "hover" not in label


def test_a_line_pick_takes_the_end_or_the_middle_nearest_the_click(bracket):
    s = bracket
    sk = sketch_of(s, "F1")
    eid = entity(sk, "line")
    o1, o2, om = (frame_of(sk, eid, r)["o"] for r in ("end1", "end2", "mid"))
    got = s.new()
    for point, role in ((toward(o1, om, 0.2), "end1"), (toward(o2, om, 0.2), "end2"), (toward(om, o1, 0.2), "mid"),
                        (None, "mid")):
        ans = s.refs(got["dialog"], pick("F1", eid, point))
        d = sketchref.describe(sk.sketch, eid, role)
        assert ans["kind"] == "sketch", ans
        assert ans["ref"] == {"sketch": "F1", "entity": eid, "role": role, "etype": "line", "sig": d["sig"]}
        assert ans["stamp"] == {"click": None, "snap": None, "x_ref": None} and ans["name"] is None


def test_a_point_pick_is_the_point_and_an_arc_pick_its_centre_unless_the_click_is_at_an_end(bracket):
    s = bracket
    got = s.new()
    top = sketch_of(s, "F4")
    pid = entity(top, "point")
    ans = s.refs(got["dialog"], pick("F4", pid, kind="sketch_point"))
    assert ans["kind"] == "sketch" and ans["ref"]["role"] == "point" and ans["ref"]["entity"] == pid
    slot = sketch_of(s, "F6")
    aid = entity(slot, "arc")
    e1, e2 = (np.array(frame_of(slot, aid, r)["o"]) for r in ("end1", "end2"))
    c = np.array(frame_of(slot, aid, "centre")["o"])
    middle = c + np.linalg.norm(e1 - c) * _unit(np.cross(slot.plane["normal"], e2 - e1))
    for point, role in ((middle, "centre"), (None, "centre"), (e1, "end1"), (toward(e2, e1, 0.05), "end2")):
        ans = s.refs(got["dialog"], pick("F6", aid, point))
        assert ans["ref"]["role"] == role and ans["ref"]["etype"] == "arc", (role, ans)


def _unit(v):
    v = np.asarray(v, float)
    return v / np.linalg.norm(v)


def test_an_entity_the_sketch_does_not_have_is_refused(bracket):
    s = bracket
    got = s.new()
    body = {"picks": [dict(pick("F1", "l999"), want=["element"])], "dialog": got["dialog"]}
    s.call("POST", s.tab("T1", "refs"), body, expect=400)


# ------------------------------------------------------------------------------------------------ the dialog


def test_a_sketch_pick_is_accepted_and_the_connector_sits_on_the_sketch_owned_by_it(bracket):
    s = bracket
    sk = sketch_of(s, "F1")
    eid = entity(sk, "line")
    got = s.new()
    ans = s.refs(got["dialog"], pick("F1", eid, frame_of(sk, eid, "end2")["o"]))
    up = s.update(got["dialog"], {"element": [item_of(ans)], "name": "Layout", "flip": True})
    assert not up["errors"] and up["fields"]["element"][0]["kind"] == "sketch"
    assert up["fields"]["element"][0]["ref"]["role"] == "end2"
    assert field(up, "owner")["options"][0] == ["", DSC.OWNER_SAME_SKETCH] and value(up, "owner") == ""
    s.accept(got["dialog"])
    (c,) = s.connectors()
    want = frame_of(sk, eid, "end2")
    assert np.allclose(c.frame["o"], want["o"], atol=1e-9) and np.allclose(c.frame["x"], want["x"], atol=1e-9)
    assert np.allclose(c.frame["z"], -np.array(want["z"]), atol=1e-9)          # flipped
    assert c.sketch == "F1" and c.part == "" and c.name == "Layout"
    (f,) = [f for f in s.outputs().features if f.type == "mate_connector"]
    assert f.error is None
    again = s.open(f.id)                                 # edited: the row shows the sketch geometry it sits on
    assert again["fields"]["element"][0]["kind"] == "sketch" and again["fields"]["element"][0]["ref"] == ans["ref"]
    assert field(again, "owner")["options"][0] == ["", DSC.OWNER_SAME_SKETCH]


def test_a_part_can_own_a_connector_on_a_sketch_and_a_face_pick_replaces_the_sketch_pick(bracket):
    s = bracket
    (part,) = s.outputs().parts
    sk = sketch_of(s, "F4")
    pid = entity(sk, "point")
    got = s.new()
    ans = s.refs(got["dialog"], pick("F4", pid, kind="sketch_point"))
    s.update(got["dialog"], {"element": [item_of(ans)], "owner": part.id})
    face = s.refs(got["dialog"], {"part": part.id, "kind": "face", "index": face_where(part, Z)})
    up = s.update(got["dialog"], {"element": [item_of(face)]})
    assert up["fields"]["element"][0]["kind"] == "face"
    assert field(up, "owner")["options"][0] == ["", DSC.OWNER_SAME]
    up = s.update(got["dialog"], {"element": [item_of(ans)]})
    assert field(up, "owner")["options"][0] == ["", DSC.OWNER_SAME_SKETCH]
    s.accept(got["dialog"])
    (c,) = s.connectors()
    assert c.part == part.id and c.sketch == ""          # the chosen owner part, the frame still on the sketch point
    assert np.allclose(c.frame["o"], frame_of(sk, pid, "point")["o"], atol=1e-9)


# ------------------------------------------------------------------------------------------------ the role rule


def _layout(s):
    a, b = s.add_point(0, 0), s.add_point(30, 0)
    s.add_line(a, b, construction=True)
    s.add_circle(s.add_point(10, 10), 4.0, construction=True)


def test_a_circle_gives_its_centre_wherever_it_was_clicked():
    doc = Document()
    sid = sketch_feature(doc, _layout, FRONT)
    sr = doc.state.sketches[sid]
    cid = next(e for e, v in sr.sketch.entities.items() if v["type"] == "circle")
    plane = {"origin": sr.plane.origin, "xdir": sr.plane.xdir, "normal": sr.plane.normal}
    centre = sketchref.frame(plane, sr.sketch.to_dict(), cid, "centre")
    for point in (None, [14.0, 0.0, 10.0], centre["o"]):
        kind, ref = DSC.mate_sketch_item(sr, sid, cid, point)
        assert kind == "sketch" and ref["role"] == "centre" and ref["etype"] == "circle" and ref["sig"]["r"] == 4.0
    assert DSC.mate_sketch_item(sr, sid, "l999", None) is None
    assert DSC.mate_sketch_item(SimpleNamespace(sketch=sr.sketch, plane=sr.plane), sid, cid, None)[1]["sketch"] == sid
