"""scripts/bench_large.py against a fake server: its parsing, its JSON line and how a failed step is recorded."""
import importlib.util
import json
import os
import re
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
spec = importlib.util.spec_from_file_location("bench_large", os.path.join(ROOT, "scripts", "bench_large.py"))
bench = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bench)
sys.path.insert(0, ROOT)
from freeshape.engine import wire  # noqa: E402

REAL_WAIT = bench.wait_for_job
STEP = b"ISO-10303-21;\nEND-ISO-10303-21;\n"


class Fake:
    """A server that answers the routes the script uses; `fail` is a route name to answer 500."""

    def __init__(self, fail=None, parts=7, hosted=False, job_states=("running", "done"), reason=""):
        self.fail, self.parts, self.seen, self.hosted = fail, parts, [], hosted
        self.job_states, self.reason, self.polls = list(job_states), reason, 0     # the job's state at each look
        fake = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def reply(self, status, body):
                raw = body if isinstance(body, bytes) else json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def handle_any(self):
                n = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(n) if n else b""
                path = self.path.split("?")[0]
                fake.seen.append((self.command, self.path, self.headers.get("X-Dev-Person"), len(body)))
                route = re.sub(r"/documents/[^/]+", "/documents/<id>", path)
                route = re.sub(r"/tabs/[^/]+", "/tabs/<tab>", route)
                if fake.fail and fake.fail == route:
                    return self.reply(500, {"error": "boom"})
                if (self.command, route) == ("POST", "/documents"):
                    return self.reply(201, {"id": "d1", "name": json.loads(body)["name"]})
                if fake.hosted and route == "/documents/<id>/open":
                    return self.reply(200, {"role": "owner", "tabs": []})
                if fake.hosted and route == "/documents/<id>/tabs" and self.command == "GET":
                    return self.reply(200, {"tabs": []})
                if fake.hosted and route == "/documents/<id>/tabs":
                    return self.reply(201, {"tab": {"id": "T1", "kind": "studio"}})
                if route.endswith("/save"):
                    return self.reply(200, {"saved": []})
                if route.endswith("/open") or route.endswith("/close"):
                    return self.reply(200, {"ok": True})
                if route == "/documents/<id>/tabs":
                    return self.reply(200, {"tabs": [{"id": "T0", "kind": "assembly"}, {"id": "T1", "kind": "studio"}]})
                if route.endswith("/import"):                     # I4.7: a wrapper that queues a job
                    return self.reply(202, {"id": "j1", "document": "d1", "tab": "T1", "state": "queued"})
                if route == "/documents/<id>/import-jobs":
                    state = fake.job_states[min(fake.polls, len(fake.job_states) - 1)]
                    fake.polls += 1
                    return self.reply(200, {"jobs": [{"id": "j1", "state": state, "reason": fake.reason}]})
                if route.endswith("/outputs"):
                    return self.reply(200, wire.to_wire({"parts": [{"id": f"p{i}"} for i in range(fake.parts)]}))
                if route.endswith("/display"):
                    return self.reply(200, b"\0" * 10)
                self.reply(404, {})

            do_GET = do_POST = handle_any

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"

    def close(self):
        self.server.shutdown()


@pytest.fixture(autouse=True)
def quick_polls(monkeypatch):
    monkeypatch.setattr(bench, "wait_for_job", lambda *a, **k: REAL_WAIT(*a, poll_s=0.01, **k))


@pytest.fixture
def step(tmp_path):
    p = tmp_path / "m.step"
    p.write_bytes(STEP)
    return str(p)


def browser_ok(base, person, name, parts, doc_id, tab, *debug):
    return {"first_picture_s": 0.5, "full_s": 1.5, "cold_first_picture_s": 2.5, "cold_full_s": 3.5, "wire_bytes": 1000,
            "wire_bytes_reload": 10, "orbit_ms_p95": 33.4}


def fake_memory(monkeypatch, value=123.4):
    monkeypatch.setattr(bench, "memory_reader", lambda api, pid, container: (lambda: value))


@pytest.fixture
def fake():
    f = Fake()
    yield f
    f.close()


def test_every_field_is_numeric_on_a_good_run(fake, step, monkeypatch):
    fake_memory(monkeypatch)
    out = bench.run(fake.url, step, person="a@b.test", label="L", browser=browser_ok)
    assert set(out) == set(bench.FIELDS) | {"label"}
    assert out["label"] == "L" and out["parts"] == 7 and out["peak_rss_mb"] == 123.4
    for k in bench.FIELDS:
        assert isinstance(out[k], (int, float)), (k, out[k])
    assert all(p == "a@b.test" for _, _, p, _ in fake.seen)
    imports = [s for s in fake.seen if s[1].startswith("/documents/d1/tabs/T1/import")]
    assert len(imports) == 1 and imports[0][3] == len(STEP)
    assert "name=m.step" in imports[0][1]
    assert [s[1] for s in fake.seen if s[1].endswith(("/open", "/close", "/save"))] == [
        "/documents/d1/open", "/documents/d1/save",
        "/documents/d1/close", "/documents/d1/open",              # open_s
        "/documents/d1/close", "/documents/d1/open",              # cold_open_s: the second open
        "/documents/d1/close", "/documents/d1/open",              # open_outputs_s
        "/documents/d1/close"]
    paths = [s[1] for s in fake.seen]
    assert fake.polls == 2                                         # the import waited for the job: running, then done
    assert paths.index("/documents/d1/import-jobs") < paths.index("/documents/d1/save")
    after = paths[paths.index("/documents/d1/save"):]
    assert [p for p in after if p.endswith(("/display", "/outputs"))] == [
        "/documents/d1/tabs/T1/display", "/documents/d1/tabs/T1/display", "/documents/d1/tabs/T1/outputs"]


def test_import_s_runs_until_the_job_is_done(step, monkeypatch):
    f = Fake(job_states=("queued", "running", "running", "done"))
    fake_memory(monkeypatch)
    try:
        t0 = time.perf_counter()
        out = bench.run(f.url, step, browser=browser_ok)
        assert f.polls == 4 and out["parts"] == 7
        assert out["import_s"] >= 0.03 and out["import_s"] <= time.perf_counter() - t0
    finally:
        f.close()


def test_a_failed_job_is_the_imports_failure_with_its_reason(step, monkeypatch):
    f = Fake(job_states=("running", "failed"), reason="the STEP has no solid")
    fake_memory(monkeypatch)
    try:
        out = bench.run(f.url, step, browser=browser_ok)
    finally:
        f.close()
    assert "import job failed: the STEP has no solid" in out["import_s"]["failed"]
    assert "failed" in out["parts"] and "failed" in out["open_s"] and "failed" in out["cold_open_s"]
    assert set(out) == set(bench.FIELDS) | {"label"}


def test_a_job_that_never_ends_stops_the_wait():
    class Api:
        def json(self, method, path, **k):
            return {"jobs": [{"id": "j1", "state": "running"}]}
    now = [0.0]
    naps = []
    with pytest.raises(bench.Step, match="still running after 100 s"):
        REAL_WAIT(Api(), "d1", "j1", wait_s=100, poll_s=30, sleep=lambda n: (naps.append(n), now.__setitem__(0, now[0] + n)),
                           clock=lambda: now[0])
    assert naps == [30, 30, 30, 30]            # looks at 0, 30, 60, 90 and 120 s; the last is past the deadline


def test_main_prints_one_json_line(fake, step, monkeypatch, capsys):
    fake_memory(monkeypatch)
    real = bench.run
    monkeypatch.setattr(bench, "run", lambda *a, **k: real(*a, browser=browser_ok))
    assert bench.main([fake.url, step, "--label", "x"]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == 1 and json.loads(lines[0])["label"] == "x"


def test_failed_import_is_recorded_and_the_line_still_has_every_field():
    f = Fake(fail="/documents/<id>/tabs/<tab>/import")
    try:
        import tempfile
        with tempfile.NamedTemporaryFile(suffix=".step") as t:
            t.write(STEP)
            t.flush()
            out = bench.run(f.url, t.name, browser=browser_ok, pid=os.getpid())
    finally:
        f.close()
    assert "500" in out["import_s"]["failed"] and "failed" in out["parts"]
    assert "failed" in out["open_s"]
    assert "failed" in out["first_picture_s"] and "failed" in out["wire_bytes"]
    assert set(out) == set(bench.FIELDS) | {"label"}
    assert isinstance(out["peak_rss_mb"], float)       # memory of this very process, read from /proc


def test_failed_open_leaves_the_other_fields(step, monkeypatch):
    f = Fake(fail="/documents/<id>/tabs/<tab>/display")
    fake_memory(monkeypatch)
    try:
        out = bench.run(f.url, step, browser=browser_ok)
    finally:
        f.close()
    for k in ("open_s", "cold_open_s"):
        assert "display -> 500" in out[k]["failed"], out[k]
    assert isinstance(out["open_outputs_s"], float)
    assert out["import_s"] >= 0 and out["parts"] == 7 and out["full_s"] == 1.5


def test_failed_outputs_open_leaves_the_display_opens(step, monkeypatch):
    f = Fake()
    fake_memory(monkeypatch)
    real = bench.timed_open

    def timed(api, doc_id, tab, path):
        if path == "outputs":
            raise bench.Step("GET outputs -> 500")
        return real(api, doc_id, tab, path)
    monkeypatch.setattr(bench, "timed_open", timed)
    try:
        out = bench.run(f.url, step, browser=browser_ok)
    finally:
        f.close()
    assert "outputs -> 500" in out["open_outputs_s"]["failed"]
    assert isinstance(out["open_s"], float) and isinstance(out["cold_open_s"], float)


def test_unreachable_server_prints_failures_not_a_traceback(step, monkeypatch):
    fake_memory(monkeypatch)
    out = bench.run("http://127.0.0.1:1", step, browser=browser_ok)
    assert "failed" in out["import_s"] and "failed" in out["parts"] and "failed" in out["open_s"]
    assert "failed" in out["cold_open_s"] and "failed" in out["open_outputs_s"]


def test_missing_playwright_fails_only_the_browser_fields(fake, step, monkeypatch):
    fake_memory(monkeypatch)
    monkeypatch.setattr(bench.shutil, "which", lambda name: None)
    out = bench.run(fake.url, step)
    for k in bench.BROWSER_FIELDS:
        assert "Playwright" in out[k]["failed"]
    assert isinstance(out["import_s"], float) and isinstance(out["open_s"], float)


def test_missing_step_file_is_recorded(fake, tmp_path, monkeypatch):
    fake_memory(monkeypatch)
    out = bench.run(fake.url, str(tmp_path / "none.step"), browser=browser_ok)
    assert "reading" in out["import_s"]["failed"]


def test_memory_figures():
    assert bench.parse_mem("1.5GiB") == 1536
    assert bench.parse_mem("812.5MiB") == 812.5
    with pytest.raises(ValueError):
        bench.parse_mem("lots")


def test_tree_rss_counts_children():
    import subprocess
    p = subprocess.Popen([sys.executable, "-c", "import time; x = bytearray(60_000_000); time.sleep(5)"])
    try:
        import time
        time.sleep(0.5)
        mine, kid = bench.tree_rss_mb(os.getpid()), bench.tree_rss_mb(p.pid)
        assert kid > 50 and mine >= kid
    finally:
        p.kill()


def test_pid_found_by_port():
    import socket
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    s.listen()
    assert bench.pid_listening_on(s.getsockname()[1]) == os.getpid()
    s.close()


def test_failed_save_stops_the_browser_step(step, monkeypatch):
    f = Fake(fail="/documents/<id>/save")
    fake_memory(monkeypatch)
    called = []
    try:
        out = bench.run(f.url, step, browser=lambda *a: called.append(a) or browser_ok(*a))
    finally:
        f.close()
    assert not called and "save after import" in out["first_picture_s"]["failed"]
    assert set(out) == set(bench.FIELDS) | {"label"}


def test_hosted_document_starts_with_no_tab_so_one_is_added(step, monkeypatch):
    f = Fake(hosted=True)
    fake_memory(monkeypatch)
    try:
        out = bench.run(f.url, step, person="a@b.test", browser=browser_ok)
    finally:
        f.close()
    assert out["parts"] == 7 and isinstance(out["import_s"], float), out
    assert ("POST", "/documents/d1/tabs", "a@b.test", 15) in f.seen or any(
        s[0] == "POST" and s[1] == "/documents/d1/tabs" for s in f.seen)
    assert any(s[1].startswith("/documents/d1/tabs/T1/import") for s in f.seen)


def test_unexpected_reply_shape_reports_the_exception_text(step, monkeypatch):
    fake_memory(monkeypatch)
    monkeypatch.setattr(bench.Api, "json", lambda self, m, p, *a, **k: {"id": "d"} if m == "POST" and p == "/documents" else [])
    out = bench.run("http://127.0.0.1:1", step, browser=browser_ok)
    assert "AttributeError" in out["import_s"]["failed"]


def test_debug_dir_is_passed_to_the_browser_step(fake, step, monkeypatch):
    fake_memory(monkeypatch)
    got = []
    out = bench.run(fake.url, step, debug_dir="/d", browser=lambda *a: got.append(a) or browser_ok(*a))
    assert got[0][6] == "/d" and out["full_s"] == 1.5


def test_browser_step_gets_the_document_and_its_studio_tab(fake, step, monkeypatch):
    # it opens the Document and builds the tab's display through the API before the warm tap
    fake_memory(monkeypatch)
    got = []
    out = bench.run(fake.url, step, browser=lambda *a: got.append(a) or browser_ok(*a))
    assert got[0][2].startswith("bench-") and got[0][4:6] == ("d1", "T1")
    assert out["cold_full_s"] == 3.5 and out["first_picture_s"] == 0.5


def test_debug_dir_made_even_when_node_is_missing(fake, step, tmp_path, monkeypatch):
    fake_memory(monkeypatch)
    monkeypatch.setattr(bench.shutil, "which", lambda name: None)
    d = tmp_path / "dbg"
    out = bench.run(fake.url, step, debug_dir=str(d))
    assert d.is_dir() and "failed" in out["full_s"]


def test_main_takes_debug_dir(fake, step, monkeypatch, capsys):
    fake_memory(monkeypatch)
    seen = []
    real = bench.run
    monkeypatch.setattr(bench, "run", lambda *a, **k: seen.append(k) or real(*a, browser=browser_ok))
    bench.main([fake.url, step, "--debug-dir", "/x"])
    assert seen[0]["debug_dir"] == "/x" and len(capsys.readouterr().out.splitlines()) == 1


def test_browser_program_is_valid_javascript_and_handles_a_resumed_document(tmp_path):
    import shutil
    import subprocess
    assert 'aria-label="Back to Documents"' in bench.BROWSER_JS and "e.startTime >= since" in bench.BROWSER_JS
    # a persistent context keeps an HTTP cache in WebKit (an ephemeral one does not), so the reload can be served from it
    assert "launchPersistentContext" in bench.BROWSER_JS and "browser.newContext" not in bench.BROWSER_JS
    assert "/display`" in bench.BROWSER_JS and "/open`" in bench.BROWSER_JS
    assert "orbit_ms_p95" in bench.BROWSER_JS and "pointermove" in bench.BROWSER_JS
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not installed")
    f = tmp_path / "b.cjs"
    f.write_text(bench.BROWSER_JS)
    done = subprocess.run([node, "--check", str(f)], capture_output=True, text=True)
    assert done.returncode == 0, done.stderr


def _browser_says(monkeypatch, said):
    """measure_browser with a node that prints `said` as the browser step's one JSON line."""
    import subprocess
    monkeypatch.setattr(bench.shutil, "which", lambda name: "/bin/node")
    monkeypatch.setattr(bench.os.path, "isdir", lambda p: True)
    monkeypatch.setattr(bench.subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 0, stdout=json.dumps(said) + "\n", stderr=""))
    return bench.measure_browser("http://x", None, "n", 7, "d1", "T1")


def test_orbit_ms_p95_is_a_number_from_the_browser_step(monkeypatch):
    out = _browser_says(monkeypatch, {"first_picture_s": 0.5, "full_s": 1.5, "cold_first_picture_s": 2.5, "cold_full_s": 3.5,
                                      "wire_bytes": 1000, "wire_bytes_reload": 10, "orbit_ms_p95": 41.2345})
    assert out["orbit_ms_p95"] == 41.2 and out["first_picture_s"] == 0.5 and out["wire_bytes"] == 1000
    assert set(out) == set(bench.BROWSER_FIELDS)


def test_an_orbit_that_did_not_run_fails_only_its_field(monkeypatch):
    out = _browser_says(monkeypatch, {"first_picture_s": 0.5, "full_s": 1.5, "cold_first_picture_s": 2.5, "cold_full_s": 3.5,
                                      "wire_bytes": 1000, "wire_bytes_reload": 10, "orbit_ms_p95": None})
    assert "failed" in out["orbit_ms_p95"] and out["full_s"] == 1.5
