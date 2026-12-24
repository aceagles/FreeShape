"""I1.8: a configuration in the Assembly `insert` edit and in the browser's Derived dialog.

`insert` takes `config` (a configuration name of the source Part Studio) and writes it into each new instance's source,
as the desktop's Insert panel does (ui/assembly_ui.py insert_studio_parts); a name the studio does not have is refused
and nothing changes. The Derived dialog the server describes (dialog_schema.derived_describe) gains a Configuration
row listing the source's names; derived_set writes the choice into the source the same way.

The studio is a 20 x 10 block extruded by #len, with configurations Short (len 10, active) and Long (len 20), so a
part's height says which configuration it was built in. Entry points that start a ProcessEngine need a `__main__`
guard (workers import the test module again); pytest supplies it."""
import http.client
import json
import os
import threading

import pytest

from conftest import TOP, add, rect_lines, region_refs, sketch_feature
from freeshape import doc_folder as DF
from freeshape import doc_registry as R
from freeshape import kernel as K
from freeshape import links as L
from freeshape import serve as SV
from freeshape.engine import EngineError, InProcessEngine, ProcessEngine
from freeshape.engine import process as P
from freeshape.engine import wire

ENGINES = {"inprocess": InProcessEngine, "process": ProcessEngine}
ROWS = [{"name": "Short", "vars": {"len": "10"}}, {"name": "Long", "vars": {"len": "20"}}]


@pytest.fixture(scope="module", autouse=True)
def _no_spares_left():
    yield
    P.SPARES.clear()


class Project:
    """A folder Document: Part Studio "Spacer" (configurations Short, active, and Long), an empty Assembly "Asm" and an
    empty Part Studio "Use", saved."""

    def __init__(self, tmp_path):
        os.makedirs(tmp_path, exist_ok=True)
        self.reg = R.DocRegistry(str(tmp_path / "data" / R.REGISTRY_NAME))
        doc = self.doc = DF.FolderDocument.create(str(tmp_path / "Project"), name="Project", registry=self.reg)
        st = self.st = doc.add_tab("studio", "Spacer")
        add(st.doc, "variable", name="len", expr="40")
        sid = sketch_feature(st.doc, lambda s: rect_lines(s, 0, 0, 20, 10), TOP)
        add(st.doc, "extrude", regions=region_refs(st.doc, sid), depth="#len", op="new")
        assert not st.doc.errors, st.doc.errors
        self.pid = next(iter(st.doc.state.parts))
        st.doc.set_configs([dict(r) for r in ROWS], 0)
        self.asm = doc.add_tab("assembly", "Asm")
        self.use = doc.add_tab("studio", "Use")
        doc.save()

    def open(self, e):
        return [e.open_tab(os.path.join(self.doc.path, t.file), tab=t.id) for t in (self.st, self.asm)]


def height(brep):
    lo, hi = K.bbox(K.shape_from_brep(brep))
    return round(hi[2] - lo[2], 6)


@pytest.mark.parametrize("kind", sorted(ENGINES))
def test_inserting_long_gives_a_long_instance_while_the_studio_stays_short(tmp_path, kind):
    w = Project(tmp_path)
    e = ENGINES[kind]()
    try:
        e.use_document(w.doc.id, w.reg)
        st, asm = w.open(e)
        e.submit_edit(asm, {"op": "insert", "tab": st, "part": w.pid, "config": "Long"})
        out = e.outputs(asm)
        assert not out.errors, out.errors
        (inst,) = out.instances
        assert inst.source == {**L.studio_source(w.st, w.pid), "config": "Long"}
        assert height(out.parts[inst.part].brep) == 20.0                    # Long's bounding box
        e.submit_edit(asm, {"op": "insert", "tab": st, "part": w.pid})     # no configuration: the active one
        out = e.outputs(asm)
        assert [i.source.get("config") for i in out.instances] == ["Long", None]
        assert [height(out.parts[i.part].brep) for i in out.instances] == [20.0, 10.0]
        studio = e.outputs(st)
        assert studio.active_config == 0 and studio.config_names == ["Short", "Long"]
        assert [height(p.brep) for p in studio.parts] == [10.0]             # the studio itself stays in Short
    finally:
        e.close()


@pytest.mark.parametrize("kind", sorted(ENGINES))
def test_an_unknown_configuration_is_refused_and_nothing_changes(tmp_path, kind):
    w = Project(tmp_path)
    e = ENGINES[kind]()
    try:
        e.use_document(w.doc.id, w.reg)
        st, asm = w.open(e)
        before = e.outputs(asm)
        saved = bytes(e.tab_data(asm))
        for bad in ("Huge", 1, ["Long"]):
            with pytest.raises(EngineError, match="configuration"):
                e.submit_edit(asm, {"op": "insert", "tab": st, "part": w.pid, "config": bad})
        after = e.outputs(asm)
        assert after.instances == [] and after.revision == before.revision
        assert bytes(e.tab_data(asm)) == saved
        assert e.outputs(st).active_config == 0
    finally:
        e.close()


# --------------------------------------------------------------------------------------------------------------------
# the Derived dialog, served


class Server:
    """A server holding the Document folder `path` (registered and opened)."""

    def __init__(self, tmp, path):
        os.makedirs(tmp, exist_ok=True)
        registry = R.DocRegistry(str(tmp / "data" / R.REGISTRY_NAME))
        self.server = SV.make_server(None, 0, registry=registry, root=os.path.dirname(path))
        self.port = self.server.port
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        assert self.server.wait_started(30)
        with open(os.path.join(path, "document.json")) as fh:
            self.doc = json.load(fh)["id"]
        registry.register_created(self.doc, path)
        self.call("POST", f"/documents/{self.doc}/open")

    def close(self):
        try:
            SV.close_all(self.server, None)
        finally:
            P.SPARES.clear()

    def call(self, method, path, body=None, expect=200):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=180)
        try:
            data = json.dumps(body if body is not None else {}).encode() if method == "POST" else None
            c.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
            c.putheader("Host", f"127.0.0.1:{self.port}")
            c.putheader("X-Client-Id", "client-insert-config")
            if data is not None:
                c.putheader("Content-Type", "application/json")
                c.putheader("Content-Length", str(len(data)))
            c.endheaders(data)
            r = c.getresponse()
            payload = r.read()
            if r.getheader("Content-Type", "").startswith("application/json"):
                payload = json.loads(payload)
            assert r.status == expect, (method, path, r.status, payload)
            return payload
        finally:
            c.close()

    def tab(self, tab, tail):
        return f"/documents/{self.doc}/tabs/{tab}/{tail}"

    def outputs(self, tab):
        return wire.from_wire(self.call("GET", self.tab(tab, "outputs")))


def field(view, key):
    return next(f for f in view["description"]["fields"] if f["key"] == key)


def test_a_derived_set_to_long_saves_the_desktop_bytes_and_builds_long(tmp_path):
    w = Project(tmp_path / "w")
    s = Server(tmp_path / "srv", w.doc.path)
    try:
        use = w.use.id
        got = s.call("POST", s.tab(use, "features/dialog"), {"type": "derived"}, expect=201)
        did = got["dialog"]
        assert field(got, "config")["visible"] is False                    # no source yet: nothing to choose from
        up = s.call("POST", s.tab(use, f"dialog/{did}/update"), {"values": {"source": w.st.id}})
        cfg = field(up, "config")
        assert cfg["kind"] == "choice" and cfg["visible"] is True
        assert cfg["options"] == [["", "Active configuration"], ["Short", "Short"], ["Long", "Long"]]
        assert up["values"]["config"]["value"] == ""
        up = s.call("POST", s.tab(use, f"dialog/{did}/update"), {"values": {"config": "Long"}})
        assert not up["errors"] and up["values"]["config"]["value"] == "Long"
        assert field(up, "parts")["options"] == [[w.pid, w.st.doc.state.parts[w.pid].name]]
        up = s.call("POST", s.tab(use, f"dialog/{did}/update"), {"values": {"parts": [w.pid]}})
        assert not up["errors"]
        s.call("POST", s.tab(use, f"dialog/{did}/accept"))
        (part,) = s.outputs(use).parts
        assert height(part.brep) == 20.0                                   # Long's shape, built by the server
        assert s.outputs(w.st.id).active_config == 0
        again = s.call("POST", s.tab(use, f"features/{s.outputs(use).features[0].id}/dialog"), {}, expect=201)
        assert again["values"]["config"]["value"] == "Long"
        s.call("POST", s.tab(use, f"dialog/{again['dialog']}/cancel"))
        s.call("POST", f"/documents/{s.doc}/save")
    finally:
        s.close()
    with open(os.path.join(w.doc.path, w.use.file), "rb") as fh:
        saved = json.loads(fh.read())
    (f,) = saved["features"]
    # what the desktop writes for the same choice: its Derived dialog's source (ui/dialogs.py _make_derived_source,
    # links.studio_source of the chosen tab), with the configuration added after it as the desktop adds one to every
    # source that names one (ui/assembly_ui.py insert_studio_parts: src["config"] = config)
    desk = L.studio_source(w.st)
    desk["config"] = "Long"
    want = {"source": desk, "parts": [w.pid], "sketches": [], "connectors": []}
    assert json.dumps(f["params"], indent=1).encode() == json.dumps(want, indent=1).encode()
    # and the desktop's own Document code builds Long's shape from those bytes
    back = DF.FolderDocument.open(w.doc.path, registry=R.DocRegistry(str(tmp_path / "data2" / R.REGISTRY_NAME)))
    (dpart,) = back.tab(w.use.id).doc.state.parts.values()
    lo, hi = K.bbox(dpart.shape)
    assert round(hi[2] - lo[2], 6) == 20.0
