"""F42: opening a Document over `freeshape serve` -- where the time goes is reported (a `[serve] open` log line and
Server-Timing headers). Each test makes its own root, registry and server, so it passes alone."""
import http.client
import json
import os
import shutil
import threading
import time

import pytest

from freeshape import doc_registry as R
from freeshape import serve as SV
from freeshape.engine import process as P
from freeshape.session import DocumentSession

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BRACKET = os.path.join(ROOT, "examples", "documents", "bracket")
HINGE = os.path.join(ROOT, "examples", "documents", "hinge")
OPEN_STAGES = ["lock", "read", "worker", "load", "outputs", "tabs", "total"]


class _Root:
    """A Documents root and data directory under tmp_path, and an in-process server over their registry."""

    def __init__(self, tmp_path, **kw):
        self.root = str(tmp_path / "Documents")
        self.data = str(tmp_path / "data")
        os.makedirs(self.root)
        self.registry = R.DocRegistry(os.path.join(self.data, R.REGISTRY_NAME))
        self.server = SV.make_server(None, 0, registry=self.registry, root=self.root, **kw)
        self.port = self.server.port
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        assert self.server.wait_started(30)

    def add(self, source, name):
        """A copy of an example Document in the root, registered as the desktop would; its id."""
        path = os.path.join(self.root, name)
        shutil.copytree(source, path)
        with open(os.path.join(path, "document.json")) as fh:
            doc_id = json.load(fh)["id"]
        self.registry.register_created(doc_id, path)
        return doc_id

    def request(self, method, path, headers=None):
        """(status, headers, parsed JSON or bytes)."""
        h = {"Host": f"127.0.0.1:{self.port}"}
        data = None
        if method == "POST":
            h["Content-Type"] = "application/json"
            data = b"{}"
        h.update(headers or {})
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
            return r.status, dict(r.getheaders()), payload
        finally:
            c.close()

    def ok(self, method, path, headers=None):
        status, h, payload = self.request(method, path, headers)
        assert status == 200, (method, path, status, payload)
        return h, payload

    def close(self):
        try:
            SV.close_all(self.server, None)
        finally:
            P.SPARES.clear()


@pytest.fixture
def root(tmp_path):
    made = []

    def make(**kw):
        r = _Root(tmp_path, **kw)
        made.append(r)
        return r
    try:
        yield make
    finally:
        for r in made:
            r.close()


def _timing(headers):
    """{stage: milliseconds} of a Server-Timing header, in order."""
    out = {}
    for item in headers["Server-Timing"].split(","):
        name, dur = item.strip().split(";dur=")
        out[name] = float(dur)
    return out


def test_an_open_reports_its_stages_in_server_timing_and_one_log_line(root, capsys):
    r = root()
    doc = r.add(BRACKET, "Bracket")
    capsys.readouterr()
    h, _reply = r.ok("POST", f"/documents/{doc}/open")
    got = _timing(h)
    assert list(got) == OPEN_STAGES
    assert all(ms >= 0 for ms in got.values())
    assert got["load"] == 0 and got["outputs"] == 0       # I3.2: the tabs load after the open answers
    assert sum(ms for name, ms in got.items() if name != "total") <= got["total"] + 1.0
    err = capsys.readouterr().err
    lines = [ln for ln in err.splitlines() if ln.startswith("[serve] open ")]
    assert len(lines) == 1 and lines[0].startswith(f"[serve] open {doc} ")
    for name in OPEN_STAGES[:-1]:
        assert f" {name}=" in lines[0]
    assert "(ms; 1 tabs)" in lines[0]
    # the background load writes its own line when every tab is in: where the tabs' time went
    end, loaded = time.monotonic() + 120, []
    while not loaded and time.monotonic() < end:
        time.sleep(0.1)
        err += capsys.readouterr().err
        loaded = [ln for ln in err.splitlines() if ln.startswith(f"[serve] loaded {doc} ")]
    assert len(loaded) == 1, err
    stages = dict(part.split("=") for part in loaded[0].split(": ", 1)[1].split(" (")[0].split())
    assert list(stages) == ["worker", "load", "outputs"] and float(stages["load"]) > 0
    assert loaded[0].endswith("(ms; 1 tabs)")


def test_opening_an_open_document_again_logs_no_open_line_and_reports_only_the_total(root, capsys):
    r = root()
    doc = r.add(BRACKET, "Bracket")
    r.ok("POST", f"/documents/{doc}/open")
    capsys.readouterr()
    h, _reply = r.ok("POST", f"/documents/{doc}/open")
    assert list(_timing(h)) == ["total"]
    assert not [ln for ln in capsys.readouterr().err.splitlines() if ln.startswith("[serve] open ")]


def test_every_response_carries_a_total_and_outputs_splits_engine_from_encode(root):
    r = root()
    doc = r.add(BRACKET, "Bracket")
    h, _docs = r.ok("GET", "/documents")
    assert list(_timing(h)) == ["total"]
    _h, reply = r.ok("POST", f"/documents/{doc}/open")
    tab = reply["tabs"][0]["id"]
    h, body = r.ok("GET", f"/documents/{doc}/tabs/{tab}/outputs")
    assert list(_timing(h)) == ["engine", "encode", "total"] and isinstance(body, bytes) and body
    status, h, _body = r.request("GET", "/nope")
    assert status == 404 and list(_timing(h)) == ["total"]


def test_a_session_records_where_its_open_went_for_every_tab(tmp_path):
    s = DocumentSession(shutil.copytree(HINGE, str(tmp_path / "Hinge")))
    try:
        t = s.open_timing
        assert t["manifest"] >= 0 and t["read"] >= 0 and t["total"] > 0
        assert [(row["tab"], row["kind"]) for row in t["tabs"]] == [("T1", "studio"), ("T2", "assembly")]
        for row in t["tabs"]:
            assert row["open"] > 0 and row["outputs"] > 0
            assert row["worker_wait"] is not None and 0 <= row["worker_wait"] <= row["open"]
        assert sum(row["open"] + row["outputs"] for row in t["tabs"]) <= t["total"]
    finally:
        s.close()
        P.SPARES.clear()


def test_open_stages_sums_the_tabs_and_keeps_the_worker_wait_out_of_the_load():
    timing = {"manifest": 0.001, "read": 0.002, "tabs": [{"open": 1.5, "worker_wait": 1.2, "outputs": 0.25},
                                                         {"open": 0.5, "worker_wait": None, "outputs": 0.5}]}
    got = dict(SV.open_stages(0.004, timing))
    assert got == pytest.approx({"lock": 0.004, "read": 0.003, "worker": 1.2, "load": 0.8, "outputs": 0.75})
    assert dict(SV.open_stages(0.0, {})) == {"lock": 0.0, "read": 0.0, "worker": 0.0, "load": 0.0, "outputs": 0.0}
