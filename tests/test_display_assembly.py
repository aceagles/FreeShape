"""I1.5: `GET .../tabs/<tab>/display` of an Assembly is its outputs with the parts as DisplayParts (mesh keys, no BREP,
no mesh arrays) and the instances as they are; a Drawing and a Variable Studio answer with their outputs' bytes."""
import http.client
import json
import os
import shutil
import threading

import numpy as np
import pytest

from freeshape import display as D
from freeshape import doc_registry as R
from freeshape import serve as SV
from freeshape.engine import AssemblyDisplay, AssemblyOutputs, DisplayPart, process as P, wire

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HINGE = os.path.join(ROOT, "examples", "documents", "hinge")
COPIES = 10


class _Served:
    """A server over a copy of the example hinge Document (opened): its Part Studio T1 has three parts."""

    def __init__(self, tmp_path):
        self.root = str(tmp_path / "Documents")
        os.makedirs(self.root)
        registry = R.DocRegistry(os.path.join(str(tmp_path / "data"), R.REGISTRY_NAME))
        shutil.copytree(HINGE, os.path.join(self.root, "Hinge"))
        with open(os.path.join(self.root, "Hinge", "document.json")) as fh:
            self.doc = json.load(fh)["id"]
        registry.register_created(self.doc, os.path.join(self.root, "Hinge"))
        self.server = SV.make_server(None, 0, registry=registry, root=self.root)
        self.port = self.server.port
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        assert self.server.wait_started(30)
        self.ok("POST", f"/documents/{self.doc}/open")

    def request(self, method, path, body=None):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=300)
        try:
            data = json.dumps(body if body is not None else {}).encode() if method == "POST" else None
            c.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
            c.putheader("Host", f"127.0.0.1:{self.port}")
            if data is not None:
                c.putheader("Content-Type", "application/json")
                c.putheader("Content-Length", str(len(data)))
            c.endheaders(data)
            r = c.getresponse()
            return r.status, r.read()
        finally:
            c.close()

    def ok(self, method, path, body=None, expect=200):
        status, raw = self.request(method, path, body)
        assert status == expect, (method, path, status, raw[:300])
        return json.loads(raw) if raw[:1] in (b"{", b"[") else raw

    def get(self, tab, route):
        return self.ok("GET", f"/documents/{self.doc}/tabs/{tab}/{route}")

    def close(self):
        try:
            SV.close_all(self.server, None)
        finally:
            P.SPARES.clear()


@pytest.fixture
def served(tmp_path):
    s = _Served(tmp_path)
    try:
        yield s
    finally:
        s.close()


@pytest.fixture
def assembly(served):
    """(served, tab): an Assembly of COPIES instances of each of the Part Studio's three parts."""
    s = served
    tab = s.ok("POST", f"/documents/{s.doc}/tabs", {"kind": "assembly", "name": "Many"}, expect=201)["tab"]["id"]
    studio = wire.from_wire(s.get("T1", "outputs"))
    assert len(studio.parts) == 3
    for _ in range(COPIES):
        for p in studio.parts:
            s.ok("POST", f"/documents/{s.doc}/tabs/{tab}/edit", {"op": "insert", "tab": "T1", "part": p.id})
    return s, tab


def test_thirty_instances_of_three_parts_give_three_parts_three_keys_and_no_brep(assembly):
    s, tab = assembly
    out = wire.from_wire(s.get(tab, "display"))
    assert isinstance(out, AssemblyDisplay) and isinstance(out, AssemblyOutputs)
    assert len(out.instances) == 3 * COPIES and len(out.parts) == 3
    assert all(isinstance(p, DisplayPart) for p in out.parts.values())
    assert all(i.part in out.parts for i in out.instances)
    keys = {p.mesh for p in out.parts.values()}
    assert len(keys) == 3
    assert not hasattr(next(iter(out.parts.values())), "brep")
    for key in keys:
        block = s.ok("GET", f"/documents/{s.doc}/meshes/{key}")
        assert D.decode_mesh(block).tris.shape[0] > 0
    raw = s.ok("GET", f"/documents/{s.doc}/tabs/{tab}/display")
    assert b"BREP" not in raw and b"brep" not in raw


def _world(mesh, loc, T):
    pts = np.asarray(mesh.verts, float)
    if loc is not None:
        M = np.asarray(loc, float)
        pts = pts @ M[:3, :3].T + M[:3, 3]
    T = np.asarray(T, float)
    return pts @ T[:3, :3].T + T[:3, 3]


def test_each_instance_placed_by_its_transform_is_where_the_ordinary_outputs_put_it(assembly):
    s, tab = assembly
    disp = wire.from_wire(s.get(tab, "display"))
    plain = wire.from_wire(s.get(tab, "outputs"))
    meshes = {p.hash: D.decode_mesh(s.ok("GET", f"/documents/{s.doc}/meshes/{p.mesh}")) for p in disp.parts.values()}
    assert [i.id for i in disp.instances] == [i.id for i in plain.instances]
    for d, o in zip(disp.instances, plain.instances):
        assert np.array_equal(np.asarray(d.T), np.asarray(o.T))
        assert (d.name, d.hidden, d.fixed, d.color) == (o.name, o.hidden, o.fixed, o.color)
        got = _world(meshes[d.part], disp.parts[d.part].loc, d.T)
        ref = plain.parts[o.part].mesh
        want = _world(ref, plain.parts[o.part].loc, o.T)
        assert got.shape == want.shape
        assert np.max(np.abs(got - want)) <= 1e-6, d.id
    for f in ("mates", "relations", "dof", "errors", "revision"):
        assert getattr(disp, f) == getattr(plain, f), f


def test_a_variable_studio_and_a_drawing_answer_display_with_their_outputs_bytes(served):
    s = served
    for kind in ("variables", "drawing"):
        tab = s.ok("POST", f"/documents/{s.doc}/tabs", {"kind": kind, "name": kind}, expect=201)["tab"]["id"]
        outputs = s.ok("GET", f"/documents/{s.doc}/tabs/{tab}/outputs")
        display = s.ok("GET", f"/documents/{s.doc}/tabs/{tab}/display")
        assert display == outputs and len(outputs) > 0, kind


def test_asking_for_the_assembly_display_leaves_its_outputs_unchanged(assembly):
    s, tab = assembly
    before = s.ok("GET", f"/documents/{s.doc}/tabs/{tab}/outputs")
    s.get(tab, "display")
    assert s.ok("GET", f"/documents/{s.doc}/tabs/{tab}/outputs") == before
