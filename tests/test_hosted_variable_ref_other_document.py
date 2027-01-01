"""hosted-versions I4.4: a Variable Studio reference to another hosted Document. D1 holds a Variable Studio (w = 20 at
v1, 30 at v2); D2, which C may edit, references it and extrudes #w. C has no grant on D1."""
import json

import pytest

from conftest import rect_lines, region_refs, sketch_feature
from test_hosted_link_sources import Dialog
from test_hosted_resolver import BOB, CAROL, _json, _outputs, _req, hosted  # noqa: F401

from freeshape import kernel as K
from freeshape.document import PartStudioDoc

REF = "variable_studio_ref"


def _height(h, doc, tab):
    out = _outputs(h, doc, tab)
    assert [f.error for f in out.features if f.error] == []
    lo, hi = K.bbox(K.shape_from_brep(out.parts[0].brep))
    return round(float(hi[2] - lo[2]), 6)


class World:
    def __init__(self, h):
        self.h = h
        h.start()
        self.d1 = str(h.document)
        _json(h, "POST", f"/documents/{self.d1}/open")
        self.vs = self.tab(self.d1, "variables", "Dims")
        self.edit(self.d1, self.vs, {"op": "add_row", "name": "w", "expression": "20 mm"})
        self.version("v1")
        made = _json(h, "POST", "/documents", body={"name": "Linker"}, expect=201)
        self.d2 = made["id"] if "id" in made else made["document"]["id"]
        _json(h, "POST", f"/documents/{self.d2}/open")
        self.t2 = self.tab(self.d2, "studio", "Use")
        h.grant(CAROL, "edit", self.d2)

    def tab(self, doc, kind, name):
        return _json(self.h, "POST", f"/documents/{doc}/tabs", body={"kind": kind, "name": name},
                     expect=201)["tab"]["id"]

    def edit(self, doc, tab, body, who=None, expect=200):
        return _json(self.h, "POST", f"/documents/{doc}/tabs/{tab}/edit", who, body, expect=expect)

    def version(self, name):
        _json(self.h, "POST", f"/documents/{self.d1}/versions", body={"name": name}, expect=201)

    def widen(self):
        self.edit(self.d1, self.vs, {"op": "set_row", "index": 0, "expression": "30 mm"})
        self.version("v2")

    def extrude(self):
        """A square sketch in D2 and an Extrude of depth #w, both after the reference."""
        local = PartStudioDoc()
        sid = sketch_feature(local, lambda s: rect_lines(s, 0, 0, 10, 10))
        self.edit(self.d2, self.t2, {"op": "add_feature", "feature": local.feature(sid)})
        ext = {"id": "X1", "type": "extrude", "name": "Extrude", "suppressed": False,
               "params": {"regions": region_refs(local, sid), "depth": "#w", "op": "new"}}
        self.edit(self.d2, self.t2, {"op": "add_feature", "feature": ext})

    def feature(self):
        return {"id": "R1", "type": REF, "name": "Variables", "suppressed": False,
                "params": {"source": {"kind": "variables", "tab": self.vs, "name": "Dims", "document": self.d1,
                                      "version": "v1"}}}

    def dialog(self, who=None, feature=None):
        base = f"/documents/{self.d2}/tabs/{self.t2}"
        if feature:
            got = _json(self.h, "POST", f"{base}/features/{feature}/dialog", who, {}, expect=201)
        else:
            got = _json(self.h, "POST", f"{base}/features/dialog", who, {"type": REF}, expect=201)
        return Dialog(self.h, f"{base}/dialog/{got['dialog']}", who, got)


@pytest.fixture
def world(hosted):
    return World(hosted)


def test_d2_uses_w_from_v1_and_the_update_takes_it_to_v2(world):
    d = world.dialog()
    assert d.got["values"]["document"]["value"] == "this" and not d.row("source_document")["visible"]
    d.set(document="other")
    assert d.options("source_document") == [world.d1] and d.options("source_version") == ["v1"]
    assert d.options("source") == [world.vs] and d.got["values"]["source"]["value"] == world.vs
    assert d.options("names") == ["w"]
    d.accept()
    world.extrude()
    assert _height(world.h, world.d2, world.t2) == 20

    world.widen()
    path = f"/documents/{world.d2}/link-updates"
    (entry,) = _json(world.h, "GET", path)["links"]
    assert (entry["pinned"], entry["latest"], entry["update_available"], entry["tabs"]) == \
        ("v1", "v2", True, [world.t2])
    assert _height(world.h, world.d2, world.t2) == 20
    assert _json(world.h, "POST", path, body={"document": world.d1})["updated"] == 1
    assert _height(world.h, world.d2, world.t2) == 30
    d = world.dialog(feature=entry["sources"][0]["id"])
    assert d.got["values"]["source_version"]["value"] == "v2" and d.options("source") == [world.vs]
    d.set(source_version="v1").accept()
    assert _height(world.h, world.d2, world.t2) == 20


def test_c_cannot_list_d1_or_link_it(world):
    d = world.dialog(CAROL)
    got = _json(world.h, "POST", f"{d.path}/update", CAROL, {"values": {"document": "other"}})
    assert "document" in got["errors"]
    assert world.d1 not in json.dumps(got) and "Bracket" not in json.dumps(got)
    status, raw = _req(world.h, "POST", f"/documents/{world.d2}/tabs/{world.t2}/edit", CAROL,
                       {"op": "add_feature", "feature": world.feature()})
    assert status == 403 and b"Bracket" not in raw, (status, raw)
    assert REF not in [f.type for f in _outputs(world.h, world.d2, world.t2).features]


def test_c_sees_only_the_stored_studio_of_a_link_someone_else_made(world):
    world.edit(world.d2, world.t2, {"op": "add_feature", "feature": world.feature()})
    d = world.dialog(CAROL, feature="R1")
    assert "Bracket" not in json.dumps(d.got)
    assert d.options("source_version") == ["v1"] and d.options("source") == [world.vs]
    assert d.options("names") == []
