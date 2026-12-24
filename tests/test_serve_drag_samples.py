"""I0.1: POST /diagnostics/drag (freeshape/serve.py) appends a client's drag timings to
<data dir>/diagnostics/drag-rtt.jsonl, and scripts/hosted/drag_rtt.py summarises that file. Each test makes its own
server and data directory."""
import http.client
import json
import os
import shutil
import subprocess
import sys
import threading

import pytest

from freeshape import doc_registry as R
from freeshape import serve as SV
from freeshape.engine import process as P
from freeshape.session import DocumentSession

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BRACKET = os.path.join(ROOT, "examples", "documents", "bracket")
SCRIPT = os.path.join(ROOT, "scripts", "hosted", "drag_rtt.py")


def batch(n=3, **over):
    body = {"session": "s1", "client": "c1", "ua": "test-agent",
            "samples": [{"rtt_ms": 10.0 + i, "solve_ms": 2, "t": 100.5 + i} for i in range(n)]}
    body.update(over)
    return body


class _Served:
    def __init__(self, tmp_path, mode):
        self.mode = mode
        self.data = str(tmp_path / "data")
        self.session = None
        if mode == "single":
            folder = str(tmp_path / "doc")
            shutil.copytree(BRACKET, folder)
            self.session = DocumentSession(folder, spares=0)
            self.server = SV.make_server(self.session, 0, data_dir=self.data)
        else:
            root = str(tmp_path / "Documents")
            os.makedirs(root)
            registry = R.DocRegistry(os.path.join(self.data, R.REGISTRY_NAME))
            self.server = SV.make_server(None, 0, registry=registry, root=root, data_dir=self.data)
        self.port = self.server.port
        self.file = os.path.join(self.data, "diagnostics", "drag-rtt.jsonl")
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        assert self.server.wait_started(30)

    def post(self, body=None, raw=None, headers=None):
        h = {"Host": f"127.0.0.1:{self.port}", "Content-Type": "application/json"}
        h.update(headers or {})
        data = raw if raw is not None else json.dumps(body).encode()
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=60)
        try:
            c.putrequest("POST", "/diagnostics/drag", skip_host=True, skip_accept_encoding=True)
            for k, v in h.items():
                c.putheader(k, v)
            c.putheader("Content-Length", str(len(data)))
            c.endheaders(data)
            r = c.getresponse()
            return r.status, r.read()
        finally:
            c.close()

    def lines(self):
        if not os.path.exists(self.file):
            return []
        with open(self.file, encoding="utf-8") as fh:
            return fh.read().splitlines()

    def close(self):
        try:
            SV.close_all(self.server, self.session)
        finally:
            P.SPARES.clear()


@pytest.fixture(params=["single", "root"])
def srv(tmp_path, request):
    s = _Served(tmp_path, request.param)
    try:
        yield s
    finally:
        s.close()


def test_a_batch_is_appended_as_one_line_and_answered_204(srv):
    body = batch(3)
    status, reply = srv.post(body)
    assert (status, reply) == (204, b"")
    lines = srv.lines()
    assert len(lines) == 1
    assert json.loads(lines[0]) == body
    assert srv.post(batch(1))[0] == 204
    assert len(srv.lines()) == 2


def test_a_64_kib_limit_a_500_sample_limit_and_numbers_only(srv):
    assert srv.post(raw=b" " * (65 * 1024 - 2) + b"{}")[0] == 400
    assert srv.post(batch(501))[0] == 400
    assert srv.post(batch(500))[0] == 204
    srv_lines = len(srv.lines())
    bad = [
        batch(1, samples=[{"rtt_ms": "5", "solve_ms": 1, "t": 1}]),
        batch(1, samples=[{"rtt_ms": -1, "solve_ms": 1, "t": 1}]),
        batch(1, samples=[{"rtt_ms": True, "solve_ms": 1, "t": 1}]),
        batch(1, samples=[{"rtt_ms": 1, "solve_ms": 1}]),
        batch(1, samples=[5]),
        batch(1, samples="x"),
        batch(1, session=3),
    ]
    for b in bad:
        assert srv.post(b)[0] == 400, b
    assert srv.post(raw=b'{"session":"a","client":"b","ua":"c","samples":[{"rtt_ms":NaN,"solve_ms":1,"t":1}]}')[0] == 400
    assert srv.post(raw=b'{"session":"a","client":"b","ua":"c","samples":[{"rtt_ms":Infinity,"solve_ms":1,"t":1}]}')[0] == 400
    assert len(srv.lines()) == srv_lines


def test_the_size_and_value_refusals_append_nothing(srv):
    assert srv.post(batch(501))[0] == 400
    assert srv.post(batch(1, samples=[{"rtt_ms": "5", "solve_ms": 1, "t": 1}]))[0] == 400
    assert srv.post(batch(1, samples=[{"rtt_ms": -0.5, "solve_ms": 1, "t": 1}]))[0] == 400
    assert srv.post(raw=b" " * (65 * 1024))[0] == 400
    assert srv.lines() == []


def test_a_foreign_origin_is_403(srv):
    assert srv.post(batch(1), headers={"Origin": "http://evil.example"})[0] == 403
    assert srv.post(batch(1), headers={"Host": "evil.example"})[0] in (403, 421)
    assert srv.lines() == []


def _fixture(tmp_path):
    path = tmp_path / "drag-rtt.jsonl"
    rows = [{"rtt_ms": float(i), "solve_ms": 1, "t": i} for i in range(1, 101)]
    with open(path, "w") as fh:
        fh.write(json.dumps({"session": "abc", "client": "c", "ua": "UA1", "samples": rows[:60]}) + "\n")
        fh.write(json.dumps({"session": "abc", "client": "c", "ua": "UA1", "samples": rows[60:]}) + "\n")
    return str(path)


def test_drag_rtt_prints_nearest_rank_percentiles(tmp_path):
    out = subprocess.run([sys.executable, SCRIPT, _fixture(tmp_path)], capture_output=True, text=True, check=True).stdout
    lines = out.splitlines()
    assert lines[0] == "session=abc ua=UA1 n=100 p50=50 p95=95 solve_p50=1"
    assert lines[1] == "all n=100 p50=50 p95=95"
