"""I2.6: Standard parts through the engine and the server.

The Assembly edit `insert_standard` (standard_insert.insert_free with no hole picked; plan_insert then apply_insert with
hole picks), the query `plan_standard`, and GET .../tabs/<tab>/assembly/standard-parts, the catalogue read from the Plugin
registry. The Part Studio is made here: a 40 x 20 x 5 plate with two 5.5 mm holes (M5 clearance), inserted fixed at the
origin of an Assembly. Entry points that start a ProcessEngine need a `__main__` guard (workers import the test module
again); pytest supplies it. Each test builds its own Document, so each passes alone."""
import http.client
import json
import math
import os
import shutil
import threading

import pytest

from conftest import TOP, add, rect_lines, region_refs, sketch_feature
from freeshape import doc_folder as DF
from freeshape import doc_registry as R
from freeshape import kernel as K
from freeshape import serve as SV
from freeshape.engine import EngineError, InProcessEngine, ProcessEngine
from freeshape.engine.contract import BadPick
from freeshape.engine import process as P

ENGINES = {"inprocess": InProcessEngine, "process": ProcessEngine}
SCREW = "sp:fasteners/iso4762"          # Socket head cap screw ISO 4762
THICK = 5.0
HOLE_R = 2.75                            # a 5.5 mm hole: M5 medium clearance
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HINGE = os.path.join(ROOT, "examples", "documents", "hinge")


@pytest.fixture(scope="module", autouse=True)
def _no_spares_left():
    yield
    P.SPARES.clear()


def _plate_sketch(s):
    rect_lines(s, 0, 0, 40, 20)
    s.add_circle(s.add_point(10, 10), HOLE_R)
    s.add_circle(s.add_point(30, 10), HOLE_R)


class Project:
    """A folder Document: Part Studio "Plate" (the holed plate) and an empty Assembly "Asm", saved."""

    def __init__(self, tmp_path):
        self.reg = R.DocRegistry(str(tmp_path / "data" / R.REGISTRY_NAME))
        doc = self.doc = DF.FolderDocument.create(str(tmp_path / "Project"), name="Project", registry=self.reg)
        st = self.st = doc.add_tab("studio", "Plate")
        sid = sketch_feature(st.doc, _plate_sketch, TOP)
        plate = region_refs(st.doc, sid, lambda info: info["area"] > 100)      # the plate, not the two discs
        add(st.doc, "extrude", regions=plate, depth=THICK, op="new")
        assert not st.doc.errors, st.doc.errors
        self.pid = next(iter(st.doc.state.parts))
        self.asm = doc.add_tab("assembly", "Asm")
        doc.save()

    def open(self, e):
        e.use_document(self.doc.id, self.reg)
        st, asm = [e.open_tab(os.path.join(self.doc.path, t.file), tab=t.id) for t in (self.st, self.asm)]
        e.submit_edit(asm, {"op": "insert", "tab": st, "part": self.pid})
        return st, asm


def top_rims(out):
    """(plate instance id, [1-based edge index of each hole's top rim]) in the Assembly outputs `out`."""
    (inst,) = out.instances
    shape = K.shape_from_brep(out.parts[inst.part].brep)
    rims = []
    for i, e in enumerate(K.edges(shape)):
        info = K.edge_info(e)
        if ("r" in info and abs(info["r"] - HOLE_R) < 1e-6 and abs(info["center"][2] - THICK) < 1e-6
                and abs(info["len"] - 2 * math.pi * HOLE_R) < 1e-6):
            rims.append(i + 1)
    assert len(rims) == 2, rims
    return inst.id, rims


def _picks(e, asm):
    iid, rims = top_rims(e.outputs(asm))
    return iid, [{"instance": iid, "kind": "edge", "index": n} for n in rims]


# =========================================================================== the catalogue

def test_catalogue_lists_the_fasteners_types_with_m5():
    types = SV.standard_catalogue()
    fasteners = [t for t in types if t["plugin"] == "fasteners"]
    assert fasteners, [t["type"] for t in types]
    screw = next(t for t in types if t["type"] == SCREW)
    assert screw["label"].startswith("Socket head cap screw") and screw["category"] == "Screws"
    m5 = next(s for s in screw["sizes"] if s["size"] == "M5")
    assert 16 in m5["lengths"] and m5["default_length"] in m5["lengths"]
    assert any(s["lengths"] == [] for t in fasteners for s in t["sizes"])        # a nut or washer has no length
    json.dumps(types)                                                             # plain data for the wire


class _Served:
    def __init__(self, tmp_path):
        self.root = str(tmp_path / "Documents")
        os.makedirs(self.root)
        self.registry = R.DocRegistry(os.path.join(str(tmp_path / "data"), R.REGISTRY_NAME))
        self.server = SV.make_server(None, 0, registry=self.registry, root=self.root)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        assert self.server.wait_started(30)

    def copy(self, source, name):
        path = os.path.join(self.root, name)
        shutil.copytree(source, path)
        with open(os.path.join(path, "document.json")) as fh:
            doc_id = json.load(fh)["id"]
        self.registry.register_created(doc_id, path)
        return doc_id

    def request(self, method, path, body=None):
        port = self.server.port
        c = http.client.HTTPConnection("127.0.0.1", port, timeout=90)
        try:
            c.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
            c.putheader("Host", f"127.0.0.1:{port}")
            if method == "POST":
                data = json.dumps(body if body is not None else {}).encode()
                c.putheader("Content-Type", "application/json")
                c.putheader("Content-Length", str(len(data)))
                c.endheaders(data)
            else:
                c.endheaders()
            r = c.getresponse()
            return r.status, json.loads(r.read())
        finally:
            c.close()

    def close(self):
        try:
            SV.close_all(self.server, None)
        finally:
            P.SPARES.clear()


def test_standard_parts_route_answers_the_catalogue_for_an_assembly_only(tmp_path):
    s = _Served(tmp_path)
    try:
        doc_id = s.copy(HINGE, "Hinge")
        assert s.request("POST", f"/documents/{doc_id}/open")[0] == 200
        status, tabs = s.request("GET", f"/documents/{doc_id}/tabs")
        assert status == 200
        asm = next(t["id"] for t in tabs["tabs"] if t["kind"] == "assembly")
        studio = next(t["id"] for t in tabs["tabs"] if t["kind"] == "studio")
        status, got = s.request("GET", f"/documents/{doc_id}/tabs/{asm}/assembly/standard-parts")
        assert status == 200, got
        assert got["document"] == doc_id and got["tab"] == asm
        assert got["types"] == SV.standard_catalogue()
        screw = next(t for t in got["types"] if t["type"] == SCREW)
        assert "M5" in [x["size"] for x in screw["sizes"]]
        status, got = s.request("GET", f"/documents/{doc_id}/tabs/{studio}/assembly/standard-parts")
        assert status == 400 and "not an assembly" in got["error"]
        status, _ = s.request("POST", f"/documents/{doc_id}/tabs/{asm}/assembly/standard-parts")
        assert status == 405
    finally:
        s.close()


# =========================================================================== insert_standard and plan_standard

@pytest.mark.parametrize("kind", sorted(ENGINES))
def test_insert_standard_free_with_quantity_two_adds_two_instances(tmp_path, kind):
    w = Project(tmp_path)
    e = ENGINES[kind]()
    try:
        _st, asm = w.open(e)
        before = e.outputs(asm)
        e.submit_edit(asm, {"op": "insert_standard", "type": SCREW, "params": {"size": "M5", "length": 16},
                            "quantity": 2})
        out = e.outputs(asm)
        new = out.instances[len(before.instances):]
        assert len(new) == 2 and not out.mates
        assert all(i.source["kind"] == "standard" and i.source["type"] == SCREW for i in new)
        assert all(i.source["params"]["size"] == "M5" and i.source["params"]["length"] == 16 for i in new)
        e.submit_edit(asm, {"op": "undo"})                                         # one undo step takes both
        assert len(e.outputs(asm).instances) == len(before.instances)
        with pytest.raises(EngineError):
            e.submit_edit(asm, {"op": "insert_standard", "type": SCREW, "params": {"size": "M5", "length": 16},
                                "quantity": 0})
        with pytest.raises(EngineError):
            e.submit_edit(asm, {"op": "insert_standard", "type": "sp:nobody/nothing", "params": {}})
        assert len(e.outputs(asm).instances) == len(before.instances)
    finally:
        e.close()


@pytest.mark.parametrize("kind", sorted(ENGINES))
def test_insert_standard_into_two_holes_adds_two_fastened_mates_in_one_undo_step(tmp_path, kind):
    w = Project(tmp_path)
    e = ENGINES[kind]()
    try:
        _st, asm = w.open(e)
        plate, picks = _picks(e, asm)
        rev = e.outputs(asm).revision
        e.submit_edit(asm, {"op": "insert_standard", "type": SCREW, "params": {"size": "M5", "length": 16},
                            "picks": picks})
        out = e.outputs(asm)
        assert out.revision == rev + 1
        screws = [i for i in out.instances if i.id != plate]
        assert len(screws) == 2
        assert all(i.source["params"] == {**i.source["params"], "size": "M5", "length": 16} for i in screws)
        assert len(out.mates) == 2 and all(m.type == "fastened" for m in out.mates)
        assert not out.errors, out.errors
        e.submit_edit(asm, {"op": "undo"})
        out = e.outputs(asm)
        assert [i.id for i in out.instances] == [plate] and not out.mates
    finally:
        e.close()


@pytest.mark.parametrize("kind", sorted(ENGINES))
def test_plan_standard_plans_both_holes_and_changes_nothing(tmp_path, kind):
    w = Project(tmp_path)
    e = ENGINES[kind]()
    try:
        st, asm = w.open(e)
        plate, picks = _picks(e, asm)
        before = e.outputs(asm)
        plan = e.plan_standard(asm, SCREW, picks)
        after = e.outputs(asm)
        assert after.revision == before.revision
        assert [(i.id, i.T) for i in after.instances] == [(i.id, i.T) for i in before.instances]
        assert after.mates == before.mates == []
        assert plan["type"] == SCREW and plan["unmatched"] == []
        (group,) = plan["groups"]
        assert group["size"] == "M5" and 16 in group["lengths"] and group["default_length"] in group["lengths"]
        assert [t["edge"] for t in group["targets"]] == [p["index"] for p in picks]
        assert all(t["instance"] == plate and abs(t["diameter"] - 5.5) < 1e-6 for t in group["targets"])
        assert sorted(round(t["centre"][0], 6) for t in group["targets"]) == [10.0, 30.0]
        assert e.plan_standard(asm, SCREW, []) == {"type": SCREW, "groups": [], "unmatched": []}
        with pytest.raises(BadPick):
            e.plan_standard(asm, SCREW, [{"instance": plate, "kind": "edge", "index": 0}])
        with pytest.raises(BadPick):
            e.plan_standard(asm, SCREW, [{"instance": "nope", "kind": "edge", "index": 1}])
        with pytest.raises(EngineError):
            e.plan_standard(st, SCREW, picks)
        assert e.outputs(asm).revision == before.revision
    finally:
        e.close()


# =========================================================================== I2.8: set_standard_params and standard-plan

def _extent(out, inst):
    """The longest side of the instance's part, in mm (a screw's length plus its head, whatever way it lies)."""
    lo, hi = K.bbox(K.shape_from_brep(out.parts[inst.part].brep))[:2]
    return max(h - l for l, h in zip(lo, hi))


@pytest.mark.parametrize("kind", sorted(ENGINES))
def test_set_standard_params_changes_the_length_and_keeps_the_mates(tmp_path, kind):
    w = Project(tmp_path)
    e = ENGINES[kind]()
    try:
        _st, asm = w.open(e)
        plate, picks = _picks(e, asm)
        e.submit_edit(asm, {"op": "insert_standard", "type": SCREW, "params": {"size": "M5", "length": 16},
                            "picks": picks})
        before = e.outputs(asm)
        screws = [i for i in before.instances if i.id != plate]
        assert len(screws) == 2 and len(before.mates) == 2
        one = screws[0]
        e.submit_edit(asm, {"op": "set_standard_params", "ids": [one.id], "params": {"length": 20}})
        after = e.outputs(asm)
        assert after.revision == before.revision + 1 and not after.errors, after.errors
        changed = next(i for i in after.instances if i.id == one.id)
        other = next(i for i in after.instances if i.id == screws[1].id)
        assert changed.source["params"]["length"] == 20 and other.source["params"]["length"] == 16
        assert abs(_extent(after, changed) - _extent(before, one) - 4) < 1e-3
        assert len(after.mates) == 2 and [(m.id, m.type) for m in after.mates] == [(m.id, m.type) for m in before.mates]
        assert all(not m.suppressed for m in after.mates)
        # the mates still hold the screw in its hole: its placed origin is where it was
        moved = next(i for i in before.instances if i.id == one.id)
        assert [round(v, 6) for v in (r[3] for r in changed.T[:3])] == [round(v, 6) for v in (r[3] for r in moved.T[:3])]
        e.submit_edit(asm, {"op": "undo"})                                         # one undo step
        back = e.outputs(asm)
        assert next(i for i in back.instances if i.id == one.id).source["params"]["length"] == 16
    finally:
        e.close()


@pytest.mark.parametrize("kind", sorted(ENGINES))
def test_set_standard_params_refuses_what_the_type_refuses_and_changes_nothing(tmp_path, kind):
    w = Project(tmp_path)
    e = ENGINES[kind]()
    try:
        _st, asm = w.open(e)
        plate, _picks_ = _picks(e, asm)
        e.submit_edit(asm, {"op": "insert_standard", "type": SCREW, "params": {"size": "M5", "length": 16}})
        out = e.outputs(asm)
        screw = next(i for i in out.instances if i.id != plate)
        for bad in ({"ids": [screw.id], "params": {"length": 7777}}, {"ids": [screw.id], "params": {"size": "M999"}},
                    {"ids": [plate], "params": {"length": 20}}, {"ids": ["nope"], "params": {"length": 20}},
                    {"ids": [screw.id], "params": {}}, {"ids": [], "params": {"length": 20}},
                    {"ids": [screw.id, plate], "params": {"length": 20}}):
            with pytest.raises(EngineError):
                e.submit_edit(asm, {"op": "set_standard_params", **bad})
        again = e.outputs(asm)
        assert again.revision == out.revision
        assert next(i for i in again.instances if i.id == screw.id).source["params"] == screw.source["params"]
    finally:
        e.close()


def test_standard_plan_route_plans_the_holes_and_changes_nothing(tmp_path):
    s = _Served(tmp_path)
    try:
        doc_id = s.copy(HINGE, "Hinge")
        assert s.request("POST", f"/documents/{doc_id}/open")[0] == 200
        status, tabs = s.request("GET", f"/documents/{doc_id}/tabs")
        asm = next(t["id"] for t in tabs["tabs"] if t["kind"] == "assembly")
        studio = next(t["id"] for t in tabs["tabs"] if t["kind"] == "studio")
        path = f"/documents/{doc_id}/tabs/{asm}/assembly/standard-plan"
        status, got = s.request("GET", path)
        assert status == 405
        status, got = s.request("POST", path, {"type": SCREW, "picks": []})
        assert status == 200, got
        assert got["groups"] == [] and got["unmatched"] == [] and got["type"] == SCREW and got["tab"] == asm
        status, got = s.request("POST", path, {"type": SCREW, "picks": [{"instance": "nope", "kind": "edge", "index": 1}]})
        assert status == 400 and "picks[0].instance" in got["error"]
        status, got = s.request("POST", path, {"type": "sp:nobody/nothing", "picks": []})
        assert status == 400 and "no Standard part" in got["error"]
        for body in ({"picks": []}, {"type": SCREW}, {"type": SCREW, "picks": [], "params": 3},
                     {"type": SCREW, "picks": [], "stray": 1}):
            assert s.request("POST", path, body)[0] == 400
        status, got = s.request("POST", f"/documents/{doc_id}/tabs/{studio}/assembly/standard-plan",
                                {"type": SCREW, "picks": []})
        assert status == 400
        assert s.request("GET", f"/documents/{doc_id}/tabs")[0] == 200
    finally:
        s.close()
