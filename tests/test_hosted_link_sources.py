"""hosted-versions I4.1: choosing another hosted Document in the Derived dialog, the update offer when it has a newer
Version, the update itself and the view rule. D1 (the Bracket, owned by the dev person A) and D2 are those of
test_hosted_resolver; C may edit D2 and has no grant on D1."""
import json

import pytest

from test_hosted_resolver import (BOB, CAROL, DEEPER, _json, _outputs, _req, _volume, hosted)  # noqa: F401

from freeshape.hosted import db

CLIENT = "client-links-001"


class World:
    def __init__(self, h):
        self.h = h
        h.start()
        self.d1, self.t1 = str(h.document), "T1"
        _json(h, "POST", f"/documents/{self.d1}/open")
        (self.part,) = _outputs(h, self.d1, self.t1).parts
        self.v1 = _volume(self.part)
        self.version("v1")
        made = _json(h, "POST", "/documents", body={"name": "Linker"}, expect=201)
        self.d2 = made["id"] if "id" in made else made["document"]["id"]
        _json(h, "POST", f"/documents/{self.d2}/open")
        self.t2 = self.studio("Use")
        h.grant(CAROL, "edit", self.d2)

    def version(self, name):
        _json(self.h, "POST", f"/documents/{self.d1}/versions", body={"name": name}, expect=201)

    def deepen(self):
        _json(self.h, "POST", f"/documents/{self.d1}/tabs/{self.t1}/edit", body=DEEPER)
        (part,) = _outputs(self.h, self.d1, self.t1).parts
        self.v2 = _volume(part)
        assert abs(self.v1 - self.v2) > 1
        self.version("v2")

    def studio(self, name):
        return _json(self.h, "POST", f"/documents/{self.d2}/tabs", body={"kind": "studio", "name": name},
                     expect=201)["tab"]["id"]

    def source(self, version="v1"):
        return {"kind": "studio", "tab": self.t1, "part": None, "studio_name": "bracket", "document": self.d1,
                "version": version}

    def feature(self, fid="F1", source=None):
        return {"id": fid, "type": "derived", "name": "Derived 1", "suppressed": False,
                "params": {"source": source or self.source(), "parts": [self.part.id], "sketches": [],
                           "connectors": []}}

    def edit(self, body, tab=None, who=None):
        return _req(self.h, "POST", f"/documents/{self.d2}/tabs/{tab or self.t2}/edit", who, body)

    def link(self, tab=None, who=None, source=None):
        return self.edit({"op": "add_feature", "feature": self.feature(source=source)}, tab, who)

    def updates(self, who=None):
        return _json(self.h, "GET", f"/documents/{self.d2}/link-updates", who)["links"]

    def update(self, who=None):
        return _req(self.h, "POST", f"/documents/{self.d2}/link-updates", who, {"document": self.d1})

    def volumes(self, tab=None):
        out = _outputs(self.h, self.d2, tab or self.t2)
        assert [f.error for f in out.features if f.type == "derived" and f.error] == []
        return [_volume(p) for p in out.parts]

    def microversions(self):
        with db.connect(self.h.dsn) as conn:
            return conn.execute("SELECT count(*) FROM microversion WHERE document = %s", (self.d2,)).fetchone()[0]

    # ---- the Derived dialog
    def dialog(self, who=None, feature=None, tab=None):
        base = f"/documents/{self.d2}/tabs/{tab or self.t2}"
        if feature:
            got = _json(self.h, "POST", f"{base}/features/{feature}/dialog", who, {}, expect=201)
        else:
            got = _json(self.h, "POST", f"{base}/features/dialog", who, {"type": "derived"}, expect=201)
        return Dialog(self.h, f"{base}/dialog/{got['dialog']}", who, got)


class Dialog:
    def __init__(self, h, path, who, got):
        self.h, self.path, self.who, self.got = h, path, who, got

    def set(self, **values):
        self.got = _json(self.h, "POST", f"{self.path}/update", self.who, {"values": values})
        assert not self.got["errors"], self.got["errors"]
        return self

    def row(self, key):
        return next(f for f in self.got["description"]["fields"] if f["key"] == key)

    def options(self, key):
        return [o[0] for o in self.row(key)["options"]]

    def accept(self, expect=200):
        return _json(self.h, "POST", f"{self.path}/accept", self.who, {}, expect=expect)


@pytest.fixture
def world(hosted):
    return World(hosted)


def test_the_describer_lists_d1_and_its_versions_and_accept_links_it(world):
    world.deepen()
    d = world.dialog()
    assert "other" not in d.row("document")["disabled"] and not d.row("source_document")["visible"]
    d.set(document="other")
    assert d.row("source_document")["visible"] and d.options("source_document") == [world.d1]
    assert d.options("source_version") == ["v2", "v1"] and d.got["values"]["source_version"]["value"] == "v2"
    d.set(source_version="v1")
    assert d.options("source") == ["", world.t1]
    d.set(source=world.t1)
    assert d.options("parts") == [world.part.id]
    d.set(parts=[world.part.id])
    d.accept()
    assert world.volumes() == [pytest.approx(world.v1, rel=1e-9)]


def test_c_sees_no_d1_row_and_cannot_change_the_link(world):
    d = world.dialog(CAROL)
    _json(world.h, "POST", f"{d.path}/update", CAROL, {"values": {"document": "other"}})
    d.set(document="this")
    assert world.d1 not in d.options("source_document") and "Bracket" not in json.dumps(d.got)
    assert world.link()[0] == 200
    d = world.dialog(CAROL, feature="F1")
    assert "Bracket" not in json.dumps(d.got) and d.options("source_version") == ["v1"]
    assert d.options("source") == ["", world.t1]


def test_link_updates_offers_v2_and_the_post_is_one_microversion(world):
    other = world.studio("Also")
    assert world.link()[0] == 200 and world.link(other)[0] == 200
    (entry,) = world.updates()
    assert entry["update_available"] is False and entry["error"] is None
    world.deepen()
    (entry,) = world.updates()
    assert (entry["document"], entry["name"], entry["pinned"], entry["latest"], entry["update_available"]) == \
        (world.d1, "Bracket", "v1", "v2", True)
    assert sorted(entry["tabs"]) == sorted([world.t2, other])
    before = world.microversions()
    status, raw = world.update()
    assert status == 200 and json.loads(raw)["updated"] == 2, raw
    assert world.microversions() == before + 1
    for tab in (world.t2, other):
        assert world.volumes(tab) == [pytest.approx(world.v2, rel=1e-9)]
    assert world.updates()[0]["update_available"] is False
    assert json.loads(world.update()[1])["updated"] == 0 and world.microversions() == before + 1


def test_an_update_in_one_tab_can_be_undone(world):
    assert world.link()[0] == 200
    world.deepen()
    assert world.update()[0] == 200
    assert world.edit({"op": "undo"})[0] == 200
    assert world.volumes() == [pytest.approx(world.v1, rel=1e-9)]


def test_c_without_view_on_d1_is_refused_and_changes_nothing(world):
    assert world.link()[0] == 200
    world.deepen()
    (entry,) = world.updates(CAROL)
    assert entry["name"] is None and entry["latest"] is None and entry["error"] and not entry["update_available"]
    local = {"kind": "studio", "tab": world.studio("Local"), "part": None, "studio_name": "Local"}
    feature = world.feature("F2", local)                       # a source in D2 itself
    feature["params"]["parts"] = []
    assert world.edit({"op": "add_feature", "feature": feature})[0] == 200
    before, vols = world.microversions(), world.volumes()
    for status, raw in (
            world.update(CAROL),
            world.link(who=CAROL),
            world.edit({"op": "replace_feature", "feature": world.feature(source=world.source("v2"))}, who=CAROL),
            world.edit({"op": "set_param", "feature": "F1", "key": "source", "value": world.source("v2")}, who=CAROL),
            world.edit({"op": "set_param", "feature": "F1", "key": ["source", "version"], "value": "v2"}, who=CAROL),
            world.edit({"op": "set_param", "feature": "F2", "key": ["source", "document"], "value": world.d1},
                       who=CAROL)):
        assert status == 403 and b"Bracket" not in raw, (status, raw)
    assert world.microversions() == before and world.volumes() == vols


def test_view_only_on_d2_cannot_update(world):
    assert world.link()[0] == 200
    world.deepen()
    world.h.grant(BOB, "view", world.d2)
    world.h.grant(BOB, "view", world.d1)
    assert world.update(BOB)[0] == 403
    assert world.updates(BOB)[0]["update_available"] is True


def test_an_assembly_instance_of_d1_is_refused_to_c_and_updated_for_a(world):
    asm = _json(world.h, "POST", f"/documents/{world.d2}/tabs", body={"kind": "assembly", "name": "Asm"},
                expect=201)["tab"]["id"]
    item = {"id": "I1", "name": "bracket 1", "source": dict(world.source(), part=world.part.id),
            "T": [[1, 0, 0, 0], [0, 1, 0, 0], [0, 0, 1, 0], [0, 0, 0, 1]], "fixed": True, "hidden": False}
    add = {"op": "add_item", "list": "instances", "item": item}
    assert world.edit(add, asm, CAROL)[0] == 403
    status, raw = world.edit(add, asm)
    assert status == 200, raw
    world.deepen()
    (entry,) = world.updates()
    assert entry["tabs"] == [asm] and entry["update_available"] is True
    status, raw = world.update()
    assert status == 200 and json.loads(raw)["updated"] == 1, raw
    out = _outputs(world.h, world.d2, asm)
    assert out.errors == {} and out.instances[0].source["version"] == "v2"
    assert [_volume(p) for p in out.parts.values()] == [pytest.approx(world.v2, rel=1e-9)]


def test_a_mate_connector_of_another_document_can_be_ticked(world):
    params = {"name": "Top", "ref": {"origin": True}, "kind": "face", "click": None, "snap": None, "x_ref": None,
              "flip": False, "owner": world.part.id}
    _json(world.h, "POST", f"/documents/{world.d1}/tabs/{world.t1}/edit",
          body={"op": "add_feature", "feature": {"id": "F9", "type": "mate_connector", "name": "Top",
                                                 "suppressed": False, "params": params}})
    world.version("with-connector")
    d = world.dialog().set(document="other")
    d.set(source=world.t1)
    assert d.options("connectors") == ["F9"]
    d.set(parts=[world.part.id])
    d.set(connectors=["F9"])
    d.accept()
    out = _outputs(world.h, world.d2, world.t2)
    assert [f.error for f in out.features if f.error] == []
    assert [c.name for c in out.connectors] == ["Top"]


def test_an_update_in_a_workspace_leaves_main_and_a_past_state_is_read_only(world):
    assert world.link()[0] == 200
    world.deepen()
    _json(world.h, "POST", f"/documents/{world.d2}/workspaces", body={"name": "try"}, expect=201)
    _json(world.h, "POST", f"/documents/{world.d2}/open?workspace=try")
    path = f"/documents/{world.d2}/link-updates"
    assert _json(world.h, "POST", f"{path}?workspace=try", body={"document": world.d1})["updated"] == 1
    assert _json(world.h, "GET", f"{path}?workspace=try")["links"][0]["update_available"] is False
    assert world.updates()[0]["update_available"] is True
    assert world.volumes() == [pytest.approx(world.v1, rel=1e-9)]
    with db.connect(world.h.dsn) as conn:
        head = conn.execute("SELECT head FROM workspace WHERE document = %s AND name = 'main'",
                            (world.d2,)).fetchone()[0]
    past = _json(world.h, "POST", f"/documents/{world.d2}/open?at={head}")["workspace"]
    assert _json(world.h, "GET", f"{path}?workspace={past}")["links"][0]["pinned"] == "v1"
    refused = _json(world.h, "POST", f"{path}?workspace={past}", body={"document": world.d1}, expect=409)
    assert refused["error"] == "read_only"


def test_an_uploaded_archive_may_not_link_a_document_the_person_cannot_view(world):
    """C may edit D2, whose Derived reads D1. Uploading D2's archive would make a Document of C's own that reads D1."""
    from test_hosted_archive_upload import _rows, _upload
    assert world.link()[0] == 200
    status, archive = world.h.request("GET", f"/documents/{world.d2}/archive", {"X-Dev-Person": CAROL})
    assert status == 200, archive
    before = _rows(world.h)
    status, body = _upload(world.h, archive, headers={"X-Dev-Person": CAROL})
    assert status == 422 and b"may not view" in body, body
    assert _rows(world.h) == before
    world.h.grant(CAROL, "view", world.d1)
    status, body = _upload(world.h, archive, headers={"X-Dev-Person": CAROL})
    assert status == 201, body
