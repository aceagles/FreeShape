"""I1.2: `POST /documents/<id>/tabs` adds a Variable Studio ("variables") and a Drawing ("drawing") as well as a Part
Studio and an Assembly. Each test builds its own root, registry and server, so each passes alone."""
import json
import os

import pytest

from freeshape.engine import wire
from tests.test_serve_tabs import _hinge, _manifest, root    # noqa: F401  (root is a fixture)


def test_a_variables_and_a_drawing_tab_are_added_decode_and_survive_save_and_reopen(root):
    r, doc_id, folder = _hinge(root)
    var = r.ok("POST", f"/documents/{doc_id}/tabs", {"kind": "variables"}, expect=201)
    draw = r.ok("POST", f"/documents/{doc_id}/tabs", {"kind": "drawing"}, expect=201)
    assert var["tab"]["kind"] == "variables" and draw["tab"]["kind"] == "drawing"
    vid, did = var["tab"]["id"], draw["tab"]["id"]
    out = wire.from_wire(r.request("GET", f"/documents/{doc_id}/tabs/{vid}/outputs")[1])
    assert out.kind == "variables" and out.rows == [] and out.variables == {} and not out.errors
    out = wire.from_wire(r.request("GET", f"/documents/{doc_id}/tabs/{did}/outputs")[1])
    assert out.kind == "drawing" and out.source is None and not out.errors
    r.ok("POST", f"/documents/{doc_id}/save")
    kinds = {e["id"]: e["kind"] for e in _manifest(folder)["tabs"]}
    assert kinds[vid] == "variables" and kinds[did] == "drawing"
    r.ok("POST", f"/documents/{doc_id}/close")
    r.ok("POST", f"/documents/{doc_id}/open")
    again = {t["id"]: t["kind"] for t in r.ok("GET", f"/documents/{doc_id}/tabs")["tabs"]}
    assert again[vid] == "variables" and again[did] == "drawing"
    listed = {e["id"]: e["kind"] for e in _manifest(folder)["tabs"]}
    assert listed == again


def test_an_unknown_tab_kind_is_refused_naming_the_accepted_kinds(root):
    r, doc_id, _ = _hinge(root)
    status, payload = r.request("POST", f"/documents/{doc_id}/tabs", {"kind": "sketch"})
    assert status == 400
    text = json.dumps(payload)
    for kind in ("studio", "assembly", "variables", "drawing"):
        assert kind in text
    assert [t["id"] for t in r.ok("GET", f"/documents/{doc_id}/tabs")["tabs"]] == ["T1", "T2"]
