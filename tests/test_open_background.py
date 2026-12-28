"""I3.2: a Document is visible while its tabs load. POST .../open registers the Document as soon as its tab list is read
and answers with every tab "loading"; the tabs open in the background and a `tabs` push says when each is ready. A route
that needs a tab's model waits for that tab's load. The test hook FS_TAB_LOAD_DELAY (with FREESHAPE_TEST=1) holds each
load back so the tests can act while it runs. Each test makes its own root, registry and server, so each passes alone."""
import asyncio
import http.client
import json
import os
import shutil
import threading
import time

import aiohttp
import pytest

from freeshape import doc_registry as R
from freeshape import kernel as K
from freeshape import measure as M
from freeshape import serve as SV
from freeshape.engine import InProcessEngine
from freeshape.engine import process as P
from freeshape.engine import wire

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BRACKET = os.path.join(ROOT, "examples", "documents", "bracket")
DELAY = 5.0
RENAME = {"op": "rename_feature", "feature": "F2", "name": "Plate"}


@pytest.fixture
def slow(monkeypatch):
    monkeypatch.setenv("FREESHAPE_TEST", "1")
    monkeypatch.setenv("FS_TAB_LOAD_DELAY", str(DELAY))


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

    def copy(self, source, name, extra_tab=None):
        """A copy of `source` in the root, registered; with `extra_tab` (file name, bytes) that file is added as the
        first tab, a Part Studio. Its id."""
        path = os.path.join(self.root, name)
        shutil.copytree(source, path)
        manifest_path = os.path.join(path, "document.json")
        with open(manifest_path) as fh:
            manifest = json.load(fh)
        if extra_tab is not None:
            file, data = extra_tab
            with open(os.path.join(path, file), "wb") as fh:
                fh.write(data)
            manifest["tabs"].insert(0, {"id": "T9", "kind": "studio", "file": file, "name": "Broken"})
            with open(manifest_path, "w") as fh:
                json.dump(manifest, fh)
        self.registry.register_created(manifest["id"], path)
        return manifest["id"]

    def request(self, method, path, body=None):
        h = {"Host": f"127.0.0.1:{self.port}"}
        data = None
        if method == "POST":
            h["Content-Type"] = "application/json"
            data = json.dumps(body if body is not None else {}).encode()
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=120)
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

    def ok(self, method, path, body=None):
        status, payload = self.request(method, path, body)
        assert status == 200, (method, path, status, payload)
        return payload

    def states(self, doc):
        return {t["id"]: t["state"] for t in self.ok("GET", f"/documents/{doc}/tabs")["tabs"]}

    def wait_loaded(self, doc, timeout=120):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            tabs = self.ok("GET", f"/documents/{doc}/tabs")["tabs"]
            if all(t["state"] != "loading" for t in tabs):
                return {t["id"]: t for t in tabs}
            time.sleep(0.1)
        raise AssertionError(f"still loading after {timeout} s")

    def close(self):
        try:
            SV.close_all(self.server, None)
        finally:
            P.SPARES.clear()


@pytest.fixture
def root(tmp_path):
    made = []

    def make():
        r = _Root(tmp_path)
        made.append(r)
        return r
    try:
        yield make
    finally:
        for r in made:
            r.close()


def _children():
    """Pids of the live (not zombie) child processes of this process."""
    me, out = os.getpid(), set()
    for p in os.listdir("/proc"):
        if p.isdigit():
            try:
                with open(f"/proc/{p}/stat") as fh:
                    rest = fh.read().rsplit(")", 1)[1].split()
            except OSError:
                continue
            if int(rest[1]) == me and rest[0] != "Z":
                out.add(int(p))
    return out


def test_open_answers_at_once_with_the_tabs_loading_and_they_are_ok_after_the_delay(root, slow):
    r = root()
    doc = r.copy(BRACKET, "Bracket")
    t0 = time.monotonic()
    reply = r.ok("POST", f"/documents/{doc}/open")
    took = time.monotonic() - t0
    assert took < 1.0, took
    assert [(t["id"], t["state"], t["revision"]) for t in reply["tabs"]] == [("T1", "loading", None)]
    t1 = time.monotonic()
    assert r.states(doc) == {"T1": "loading"}                  # the tab list does not wait for the load
    assert time.monotonic() - t1 < 1.0
    tabs = r.wait_loaded(doc)
    assert tabs["T1"]["state"] == "ok" and isinstance(tabs["T1"]["revision"], int)
    assert time.monotonic() - t0 >= DELAY - 0.5                # it was the hook that held it back


def test_an_edit_and_a_measurement_sent_while_loading_both_succeed_after_it(root, slow):
    r = root()
    doc = r.copy(BRACKET, "Bracket")
    t0 = time.monotonic()
    r.ok("POST", f"/documents/{doc}/open")
    eng = InProcessEngine()                                    # the answer key, built here meanwhile
    tab = eng.open_tab(os.path.join(BRACKET, "bracket.fshape"))
    eng.outputs(tab)
    st = eng._get(tab).doc.state
    pid = next(iter(st.parts))
    want = M.measure([("face", K.faces(st.parts[pid].shape)[0])])
    eng.close()
    assert r.states(doc) == {"T1": "loading"}
    got = {}

    def send(name, path, body):
        got[name] = (r.request("POST", path, body), time.monotonic())
    threads = [threading.Thread(target=send, args=("edit", f"/documents/{doc}/tabs/T1/edit", RENAME)),
               threading.Thread(target=send, args=("measure", f"/documents/{doc}/tabs/T1/measure",
                                                   {"picks": [{"part": pid, "kind": "face", "index": 1}]}))]
    for t in threads:
        t.start()
    for t in threads:
        t.join(120)
    (status, edited), at = got["edit"]
    assert status == 200 and edited["rebuilt"] == ["T1"], edited
    assert at - t0 >= DELAY - 0.5
    (status, measured), at = got["measure"]
    assert status == 200, measured
    assert at - t0 >= DELAY - 0.5
    assert measured["measure"]["title"] == want["title"]
    assert [row[0] for row in measured["measure"]["rows"]] == [row[0] for row in want["rows"]]
    assert measured["measure"]["rows"] == [list(row) for row in want["rows"]]
    status, data = r.request("GET", f"/documents/{doc}/tabs/T1/outputs")
    assert status == 200
    out = wire.from_wire(data)
    assert next(f.name for f in out.features if f.id == "F2") == "Plate"
    tabs = r.wait_loaded(doc)
    assert tabs["T1"]["state"] == "ok" and tabs["T1"]["dirty"] is True


def test_a_tab_that_fails_to_load_shows_its_error_and_the_other_tabs_still_load(root, slow):
    r = root()
    doc = r.copy(BRACKET, "Bracket", extra_tab=("broken.fshape", b"{ this is not a Part Studio"))
    reply = r.ok("POST", f"/documents/{doc}/open")
    assert {t["id"]: t["state"] for t in reply["tabs"]} == {"T9": "loading", "T1": "loading"}
    tabs = r.wait_loaded(doc)
    assert tabs["T9"]["state"] == "failed" and tabs["T9"]["error"], tabs["T9"]
    assert tabs["T1"]["state"] == "ok" and tabs["T1"]["error"] is None
    status, body = r.request("POST", f"/documents/{doc}/tabs/T9/measure", {"picks": []})
    assert status != 200 and "did not open" in json.dumps(body)


def test_closing_while_loading_leaves_no_worker_process(root, slow):
    r = root()
    doc = r.copy(BRACKET, "Bracket")
    before = _children()
    r.ok("POST", f"/documents/{doc}/open")
    assert r.states(doc) == {"T1": "loading"}
    t0 = time.monotonic()
    assert r.ok("POST", f"/documents/{doc}/close") == {"closed": True}
    assert time.monotonic() - t0 < DELAY                       # the load waiting on the hook stopped
    end = time.monotonic() + 30
    while _children() - before and time.monotonic() < end:
        time.sleep(0.1)
    assert not _children() - before, _children() - before
    assert not r.server.docs
    assert r.request("GET", f"/documents/{doc}/tabs")[0] == 409            # not open


def test_without_the_hook_a_document_still_opens_and_loads(root, monkeypatch):
    monkeypatch.setenv("FS_TAB_LOAD_DELAY", "30")              # inert without FREESHAPE_TEST=1
    monkeypatch.delenv("FREESHAPE_TEST", raising=False)
    assert SV._tab_load_delay() == 0.0
    r = root()
    doc = r.copy(BRACKET, "Bracket")
    r.ok("POST", f"/documents/{doc}/open")
    status, data = r.request("GET", f"/documents/{doc}/tabs/T1/outputs")       # waits for the load, if it runs still
    assert status == 200 and wire.from_wire(data).kind == "studio"
    assert r.wait_loaded(doc, 60)["T1"]["state"] == "ok"


# ---------------------------------------------------------------------- hosted

@pytest.fixture
def hosted(pg_dsn, s3_endpoint, tmp_path, slow):
    from test_serve_hosted import Hosted
    h = Hosted(pg_dsn, s3_endpoint, tmp_path)
    yield h
    h.close()


async def _next(ws, kind, timeout=60):
    while True:
        msg = await asyncio.wait_for(ws.receive(), timeout)
        assert msg.type == aiohttp.WSMsgType.TEXT, msg
        data = json.loads(msg.data)
        if data.get("type") == kind:
            return data


def test_hosted_open_answers_loading_and_the_socket_hears_when_the_tab_is_ready(hosted):
    proc = hosted.start()
    doc = str(hosted.document)
    t0 = time.monotonic()
    status, body = hosted.request("POST", f"/documents/{doc}/open")
    assert status == 200, body
    assert time.monotonic() - t0 < 1.0
    assert [(t["id"], t["state"]) for t in json.loads(body)["tabs"]] == [("T1", "loading")]

    async def go():
        async with aiohttp.ClientSession() as s, \
                s.ws_connect(f"http://127.0.0.1:{hosted.port}/ws?client=client-aaaa1111&document={doc}") as ws:
            hello = await _next(ws, "hello")
            assert [t["state"] for t in hello["tabs"]] == ["loading"]
            pushed = await _next(ws, "tabs", 120)
            assert [(t["id"], t["state"]) for t in pushed["tabs"]] == [("T1", "ok")]
            assert pushed["workspace"] == "main"
    asyncio.run(asyncio.wait_for(go(), 150))
    assert time.monotonic() - t0 >= DELAY - 0.5
    assert hosted.request("POST", f"/documents/{doc}/close")[0] == 200
    hosted.stop(proc)
