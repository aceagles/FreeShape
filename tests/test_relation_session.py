"""I2.4: the Qt-free relation dialog session (freeshape/relation_session.py), its engine requests (contract.Engine
relation_dialog_open / _update / _result / _close) and its routes (POST .../tabs/<tab>/relations/dialog ...). Each test
builds its own Assembly (two revolute mates, a slider and a cylindrical mate on a plate), so each passes alone by node
id."""
import copy
import http.client
import json
import os
import shutil
import threading

import numpy as np
import pytest

from freeshape import assembly as A
from freeshape import doc_registry as R
from freeshape import relation_session as RS
from freeshape import serve as SV
from freeshape.engine import InProcessEngine, ProcessEngine, wire
from freeshape.engine import process as P
from freeshape.engine.contract import EngineError
from scripts.smoke import mates_common as C

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HINGE = os.path.join(ROOT, "examples", "documents", "hinge")
CLIENT, OTHER = "client-aaaa1111", "client-bbbb2222"


def _scene():
    """A plate with two revolute mates, a slider and a cylindrical mate. Returns (doc, r1, r2, slider, cyl ids)."""
    a, mates = C.mated_blocks("revolute", "revolute", "slider", "cylindrical")
    return (a, *[m["id"] for m in mates])


def _saved(tmp_path):
    a, *ids = _scene()
    path = str(tmp_path / "rel.fasm")
    a.save(path)
    return path, ids


def _snapshot(doc):
    return (copy.deepcopy(doc.mates), copy.deepcopy(doc.relations),
            {i["id"]: np.array(doc.T(i["id"]), float) for i in doc.instances})


def _same(a, b):
    assert a[0] == b[0] and a[1] == b[1] and set(a[2]) == set(b[2])
    for k in a[2]:
        assert np.allclose(a[2][k], b[2][k], atol=1e-9), k


@pytest.fixture(params=[InProcessEngine, ProcessEngine], ids=["inprocess", "process"])
def engine_class(request):
    return request.param


# ------------------------------------------------------------------ the session on an AssemblyDoc
def test_gear_on_two_revolute_mates_with_ratio_2_accepts_into_add_relation():
    a, r1, r2, _, _ = _scene()
    s = RS.RelationSession.start(a, "gear")
    assert s.is_new and s.rel["type"] == "gear" and not s.complete()
    s.apply(RS.parse_changes({"mate_a": r1, "mate_b": r2, "ratio": 2}))
    got = s.view()
    assert got["mate_a"] == r1 and got["mate_b"] == r2 and got["dof_a"] == got["dof_b"] == "rz"
    assert got["ratio"] == 2.0 and got["ratio_unit"] == "turns/turn"
    r = s.result()
    assert r["type"] == "gear" and r["a"] == {"mate": r1, "dof": "rz"} and r["b"] == {"mate": r2, "dof": "rz"}
    assert r["ratio"] == 2.0 and r["reverse"] is False and r["name"] == "Gear 1"
    a.add_relation(r)                                       # what the add_relation edit does
    assert a.drive_mate(r1, "rz", 90.0)[1]
    assert a.mate(r2)["values"]["rz"] == pytest.approx(180.0, abs=1e-6)


def test_a_screw_dialog_offers_only_cylindrical_mates_and_one_mate_fills_both_sides():
    a, r1, r2, slider, cyl = _scene()
    s = RS.RelationSession.start(a, "screw")
    assert [m["mate"] for m in s.view()["offered"]["a"]] == [cyl] == [m["mate"] for m in s.view()["offered"]["b"]]
    for bad in (r1, slider):
        with pytest.raises(RS.RelationSessionError, match="^mate_a: "):
            s.apply({"mate_a": bad})
    assert s.view()["mate_a"] is None
    s.apply(RS.parse_changes({"mate_b": cyl, "ratio": 2}))          # either key fills the one mate
    got = s.view()
    assert got["same_mate"] and got["mate_a"] == got["mate_b"] == cyl and (got["dof_a"], got["dof_b"]) == ("rz", "tz")
    r = s.result()
    assert r["a"] == {"mate": cyl, "dof": "rz"} and r["b"] == {"mate": cyl, "dof": "tz"}


def test_a_slider_offered_as_a_gear_side_is_refused_naming_the_key():
    a, r1, r2, slider, _ = _scene()
    s = RS.RelationSession.start(a, "gear")
    s.apply({"mate_a": r1})
    before = s.view()
    with pytest.raises(RS.RelationSessionError) as e:
        s.apply({"ratio": 3.0, "mate_b": slider})
    assert str(e.value).startswith("mate_b: ") and "rotation" in str(e.value) and "Gear" in str(e.value)
    assert s.view() == before                                         # nothing of the update was applied
    assert slider not in [m["mate"] for m in s.view()["offered"]["b"]]
    with pytest.raises(RS.RelationSessionError, match="^mate_b: no mate 'M99'"):
        s.apply({"mate_b": "M99"})


def test_rack_and_pinion_takes_a_rotation_on_a_and_a_translation_on_b():
    a, r1, r2, slider, cyl = _scene()
    s = RS.RelationSession.start(a, "rack_pinion")
    assert {m["mate"] for m in s.view()["offered"]["a"]} == {r1, r2, cyl}
    assert {m["mate"] for m in s.view()["offered"]["b"]} == {slider, cyl}
    with pytest.raises(RS.RelationSessionError, match="^mate_a: "):
        s.apply({"mate_a": slider})
    with pytest.raises(RS.RelationSessionError, match="^mate_b: "):
        s.apply({"mate_b": r1})
    s.apply({"mate_a": r1, "mate_b": slider, "ratio": 40.0})
    assert s.result()["ratio"] == 40.0 and s.view()["ratio_unit"] == "mm/rev"


def test_a_freedom_is_chosen_with_dof_keys_and_defaults_to_the_first_of_the_kind():
    a, r1, _, _, cyl = _scene()
    s = RS.RelationSession.start(a, "linear")
    with pytest.raises(RS.RelationSessionError, match="^dof_a: "):
        s.apply({"dof_a": "tz"})                                     # no mate yet
    s.apply({"mate_a": cyl})
    assert s.view()["dof_a"] == "tz"
    with pytest.raises(RS.RelationSessionError, match="^dof_a: "):
        s.apply({"dof_a": "rz"})                                     # a linear relation needs a translation


def test_changing_the_type_clears_sides_that_no_longer_fit_and_renames_a_default_name():
    a, r1, r2, slider, cyl = _scene()
    s = RS.RelationSession.start(a, "gear")
    s.apply({"mate_a": r1, "mate_b": r2})
    s.apply({"type": "linear"})
    assert (s.view()["mate_a"], s.view()["mate_b"]) == (None, None) and s.view()["name"] == "Linear 1"
    s.apply({"mate_a": cyl})
    s.apply({"type": "screw"})
    assert s.view()["mate_a"] == s.view()["mate_b"] == cyl
    s.apply({"type": "gear"})                                         # leaving a same_mate type keeps a only
    assert (s.view()["mate_a"], s.view()["mate_b"]) == (cyl, None)
    s.apply({"name": "Mine"})
    s.apply({"type": "linear"})
    assert s.view()["name"] == "Mine"


def test_accept_is_refused_while_a_side_is_empty_or_the_relation_is_not_storable():
    a, r1, _, _, cyl = _scene()
    s = RS.RelationSession.start(a, "gear")
    with pytest.raises(RS.RelationSessionError, match=RS.NEED_BOTH):
        s.result()
    s.apply({"mate_a": r1, "mate_b": r1})
    with pytest.raises(RS.RelationSessionError, match="two different freedoms"):
        s.result()
    assert s.preview_detached()["error"] == "A relation needs two different freedoms"
    assert RS.RelationSession.start(a, "screw").view()["mate_a"] is None
    with pytest.raises(RS.RelationSessionError, match=RS.NEED_ONE):
        RS.RelationSession.start(a, "screw").result()


def test_start_refuses_an_unknown_type_or_relation_and_an_assembly_without_mates():
    a, *_ = _scene()
    with pytest.raises(RS.RelationSessionError, match="^type: "):
        RS.RelationSession.start(a, "glue")
    with pytest.raises(RS.RelationSessionError, match="no relation 'R9'"):
        RS.RelationSession.start(a, relation="R9")
    a.mates = []
    with pytest.raises(RS.RelationSessionError, match=RS.NEED_A_MATE):
        RS.RelationSession.start(a, "gear")


def test_the_preview_solves_with_the_relation_and_puts_the_assembly_back():
    a, r1, r2, _, _ = _scene()
    s = RS.RelationSession.start(a, "gear")
    s.apply({"mate_a": r1, "mate_b": r2, "ratio": 2.0})
    before = _snapshot(a)
    got = s.preview_detached()
    assert got["error"] is None and set(got["placements"]) == {i["id"] for i in a.instances}
    assert isinstance(got["dof"], int)
    _same(_snapshot(a), before)
    assert a.relations == []
    s.apply({"mate_b": None})
    assert s.preview_detached()["error"] is None
    _same(_snapshot(a), before)


def test_parse_changes_names_the_field_it_refuses():
    for body, field in (({"colour": 1}, "colour"), ({"ratio": 0}, "ratio"), ({"ratio": True}, "ratio"),
                        ({"ratio": float("nan")}, "ratio"), ({"reverse": "yes"}, "reverse"),
                        ({"type": "glue"}, "type"), ({"name": " "}, "name"), ({"mate_a": 3}, "mate_a"),
                        ({"dof_b": ""}, "dof_b")):
        with pytest.raises(ValueError, match=f"^{field}: "):
            RS.parse_changes(body)
    with pytest.raises(ValueError):
        RS.parse_changes([])
    assert RS.parse_changes({"ratio": 2, "mate_a": None, "reverse": True}) == {"ratio": 2.0, "mate_a": None,
                                                                               "reverse": True}


# ------------------------------------------------------------------ the engine requests
def test_engine_gear_dialog_accepts_into_add_relation_and_cancel_changes_nothing(tmp_path, engine_class):
    path, (r1, r2, slider, cyl) = _saved(tmp_path)
    eng = engine_class()
    try:
        tab = eng.open_tab(path)
        before = eng.outputs(tab)
        got = eng.relation_dialog_open(tab, "d1", {"type": "gear"})
        assert got["new"] and got["type"] == "gear" and got["error"] is None
        got = eng.relation_dialog_update(tab, "d1", RS.parse_changes({"mate_a": r1, "mate_b": r2, "ratio": 2}))
        assert got["error"] is None and got["mate_a"] == r1 and len(got["placements"]) == 5
        with pytest.raises(EngineError, match="^mate_b: "):
            eng.relation_dialog_update(tab, "d1", {"mate_b": slider})
        assert eng.outputs(tab).relations == []                         # a preview stores nothing
        assert eng.outputs(tab).revision == before.revision
        edit = eng.relation_dialog_result(tab, "d1")
        assert edit["op"] == "add_relation" and edit["relation"]["ratio"] == 2.0
        eng.relation_dialog_close(tab, "d1")
        with pytest.raises(EngineError, match="no relation dialog"):
            eng.relation_dialog_update(tab, "d1", {})
        # cancel: open, change, close, and the Assembly is as it was
        eng.relation_dialog_open(tab, "d2", {"type": "gear"})
        eng.relation_dialog_update(tab, "d2", {"mate_a": r1, "mate_b": r2})
        eng.relation_dialog_close(tab, "d2")
        after = eng.outputs(tab)
        assert after.relations == [] and after.revision == before.revision
        assert [(i.id, i.T) for i in after.instances] == [(i.id, i.T) for i in before.instances]
        # submit the accepted edit: it lands, one undo step
        eng.submit_edit(tab, edit)
        rel = eng.outputs(tab).relations
        assert len(rel) == 1 and rel[0].type == "gear" and rel[0].ratio == 2.0 and rel[0].a["mate"] == r1
        eng.submit_edit(tab, {"op": "undo"})
        assert eng.outputs(tab).relations == []
    finally:
        eng.close()


def test_engine_editing_a_relation_accepts_into_replace_relation(tmp_path, engine_class):
    path, (r1, r2, _, _) = _saved(tmp_path)
    eng = engine_class()
    try:
        tab = eng.open_tab(path)
        rel = {"id": "R50", "type": "gear", "name": "Drive", "a": {"mate": r1, "dof": "rz"},
               "b": {"mate": r2, "dof": "rz"}, "ratio": 2.0, "reverse": False, "suppressed": False}
        eng.submit_edit(tab, {"op": "add_relation", "relation": rel})
        got = eng.relation_dialog_open(tab, "d1", {"relation": "R50"})
        assert not got["new"] and got["relation"] == "R50" and got["name"] == "Drive" and got["ratio"] == 2.0
        assert got["mate_a"] == r1 and got["mate_b"] == r2
        eng.relation_dialog_update(tab, "d1", {"ratio": 3.0, "reverse": True})
        edit = eng.relation_dialog_result(tab, "d1")
        assert edit["op"] == "replace_relation" and edit["relation"]["id"] == "R50"
        eng.submit_edit(tab, edit)
        eng.relation_dialog_close(tab, "d1")
        rels = eng.outputs(tab).relations
        assert [(r.id, r.name, r.ratio, r.reverse) for r in rels] == [("R50", "Drive", 3.0, True)]
        with pytest.raises(EngineError, match="no relation 'R9'"):
            eng.relation_dialog_open(tab, "d2", {"relation": "R9"})
        eng.relation_dialog_open(tab, "d3", {"relation": "R50"})
        eng.submit_edit(tab, {"op": "delete_relation", "relation": "R50"})
        with pytest.raises(EngineError, match="was deleted"):
            eng.relation_dialog_result(tab, "d3")
    finally:
        eng.close()


# ------------------------------------------------------------------ the routes
class _Root:
    def __init__(self, tmp_path):
        self.root = str(tmp_path / "Documents")
        self.data = str(tmp_path / "data")
        os.makedirs(self.root)
        self.registry = R.DocRegistry(os.path.join(self.data, R.REGISTRY_NAME))
        self.server = SV.make_server(None, 0, registry=self.registry, root=self.root)
        self.port = self.server.port
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        assert self.server.wait_started(30)

    def copy(self, source, name):
        path = os.path.join(self.root, name)
        shutil.copytree(source, path)
        with open(os.path.join(path, "document.json")) as fh:
            doc_id = json.load(fh)["id"]
        self.registry.register_created(doc_id, path)
        return doc_id

    def request(self, method, path, body=None, client=CLIENT):
        h = {"Host": f"127.0.0.1:{self.port}"}
        if client is not None:
            h["X-Client-Id"] = client
        data = None
        if method == "POST":
            h["Content-Type"] = "application/json"
            data = json.dumps(body if body is not None else {}).encode()
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=90)
        try:
            c.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
            for k, v in h.items():
                c.putheader(k, v)
            if data is not None:
                c.putheader("Content-Length", str(len(data)))
            c.endheaders(data)
            r = c.getresponse()
            payload = r.read()
            if r.getheader("Content-Type", "").startswith("application/json"):
                payload = json.loads(payload)
            return r.status, payload
        finally:
            c.close()

    def ok(self, method, path, body=None, expect=200, client=CLIENT):
        status, payload = self.request(method, path, body, client=client)
        assert status == expect, (method, path, status, payload)
        return payload

    def close(self):
        try:
            SV.close_all(self.server, None)
        finally:
            P.SPARES.clear()


ASM = "T2"


def _rels(doc_id, did=None, verb=None):
    base = f"/documents/{doc_id}/tabs/{ASM}/relations/dialog"
    return base if did is None else f"{base}/{did}/{verb}"


@pytest.fixture
def served(tmp_path):
    """A server with a copy of the hinge open and its revolute mate M5 made cylindrical: (root, Document id)."""
    r = _Root(tmp_path)
    try:
        doc_id = r.copy(HINGE, "Hinge")
        r.ok("POST", f"/documents/{doc_id}/open")
        mate = r.ok("POST", f"/documents/{doc_id}/tabs/{ASM}/mates/dialog", {"mate": "M5"}, expect=201)
        r.ok("POST", f"/documents/{doc_id}/tabs/{ASM}/mates/dialog/{mate['dialog']}/update", {"type": "cylindrical"})
        r.ok("POST", f"/documents/{doc_id}/tabs/{ASM}/mates/dialog/{mate['dialog']}/accept")
        yield r, doc_id
    finally:
        r.close()


def _outputs(r, doc_id):
    status, data = r.request("GET", f"/documents/{doc_id}/tabs/{ASM}/outputs")
    assert status == 200, data
    return wire.from_wire(data)


def test_screw_dialog_over_http_offers_the_cylindrical_mate_and_accepts_then_edits_it(served):
    r, doc_id = served
    got = r.ok("POST", _rels(doc_id), {"type": "screw"}, expect=201)
    did = got["dialog"]
    assert got["document"] == doc_id and got["tab"] == ASM and got["new"] and got["type"] == "screw"
    assert [m["mate"] for m in got["offered"]["a"]] == ["M5"] and got["ratio_unit"] == "mm/rev"
    status, body = r.request("POST", _rels(doc_id, did, "update"), {"mate_a": "M4"})      # the fastened mate
    assert status == 400 and "mate_a: " in body["error"]
    status, body = r.request("POST", _rels(doc_id, did, "accept"))
    assert status == 400 and RS.NEED_ONE in body["error"]                                   # the dialog stays open
    got = r.ok("POST", _rels(doc_id, did, "update"), {"mate_a": "M5", "ratio": 2.5, "name": "Lead screw"})
    assert got["mate_b"] == "M5" and (got["dof_a"], got["dof_b"]) == ("rz", "tz") and got["error"] is None
    assert _outputs(r, doc_id).relations == []                                            # an update is a preview
    acc = r.ok("POST", _rels(doc_id, did, "accept"))
    assert acc["relation"] == got["relation"] and ASM in acc["rebuilt"]
    rel = _outputs(r, doc_id).relations
    assert [(x.id, x.type, x.name, x.ratio) for x in rel] == [(acc["relation"], "screw", "Lead screw", 2.5)]
    assert r.request("POST", _rels(doc_id, did, "update"), {})[0] == 404                   # closed with the accept
    # edit it: replace_relation, same id
    got = r.ok("POST", _rels(doc_id), {"relation": acc["relation"]}, expect=201)
    assert not got["new"] and got["ratio"] == 2.5
    r.ok("POST", _rels(doc_id, got["dialog"], "update"), {"ratio": 4.0, "reverse": True})
    assert r.ok("POST", _rels(doc_id, got["dialog"], "accept"))["relation"] == acc["relation"]
    rel = _outputs(r, doc_id).relations
    assert [(x.id, x.ratio, x.reverse) for x in rel] == [(acc["relation"], 4.0, True)]


def test_relation_dialog_routes_cancel_ownership_and_refusals(served):
    r, doc_id = served
    before = _outputs(r, doc_id)
    did = r.ok("POST", _rels(doc_id), {"type": "linear"}, expect=201)["dialog"]
    for verb in ("update", "accept", "cancel"):
        assert r.request("POST", _rels(doc_id, did, verb), {}, client=OTHER)[0] == 404, verb
    assert r.request("POST", _rels(doc_id, did, "update"), {}, client=None)[0] == 400
    status, body = r.request("POST", _rels(doc_id, did, "update"), {"colour": "red"})
    assert status == 400 and body["error"] == "colour: unknown field"
    status, body = r.request("POST", _rels(doc_id, did, "update"), {"ratio": 0})
    assert status == 400 and body["error"].startswith("ratio: ")
    r.ok("POST", _rels(doc_id, did, "update"), {"mate_a": "M5"})
    assert r.ok("POST", _rels(doc_id, did, "cancel")) == {"cancelled": True}
    after = _outputs(r, doc_id)
    assert after.relations == [] and after.revision == before.revision
    assert r.request("POST", _rels(doc_id, did, "update"), {})[0] == 404
    status, body = r.request("POST", _rels(doc_id), {"type": "glue"})
    assert status == 400 and "type" in body["error"]
    status, body = r.request("POST", _rels(doc_id), {"type": "gear", "relation": "R1"})
    assert status == 400
    status, body = r.request("POST", f"/documents/{doc_id}/tabs/T1/relations/dialog", {"type": "gear"})
    assert status == 400 and "Assembly" in body["error"]
