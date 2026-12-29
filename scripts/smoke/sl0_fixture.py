"""Large-assembly smoke (slice S0, gate I0.4): the generated repeated-parts fixture, imported through folder-mode serve.

Builds tests/fixtures/repeated_parts.py (12 distinct solids x 20 placed copies = 240 parts), starts
`python -m freeshape serve <folder> --port 0` on loopback in its own session, makes a Document, imports the STEP file
into its first Part Studio (octet-stream POST, as scripts/bench_large.py does), saves, and checks that the import
made 240 parts and that the tab's outputs request answers 200. The server and the temporary folder are removed
in a `finally`, whatever fails. Prints `SMOKE SL0 OK` and exits 0, or the reason and exits 1.

    both fs_py scripts/smoke/sl0_fixture.py
"""
import json
import os
import queue
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request

ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tests"))

TMP = tempfile.mkdtemp(prefix="sl0_fixture_")
READY_TIMEOUT = 120
HTTP_TIMEOUT = 300
STOP_TIMEOUT = 60
SHAPES, COPIES = 12, 20
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


class Fail(Exception):
    pass


def check(cond, msg):
    if not cond:
        raise Fail(msg)


def call(port, method, path, body=None, ctype=None):
    headers = {"Origin": f"http://127.0.0.1:{port}"}
    if isinstance(body, dict):
        body, ctype = json.dumps(body).encode(), "application/json"
    if ctype:
        headers["Content-Type"] = ctype
    r = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=body, headers=headers, method=method)
    try:
        with OPENER.open(r, timeout=HTTP_TIMEOUT) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


def call_json(port, method, path, body=None, ctype=None, want=(200, 201)):
    status, raw = call(port, method, path, body, ctype)
    check(status in want, f"{method} {path} -> {status} {raw[:200]!r}")
    return json.loads(raw) if raw else {}


def wait_import(port, doc, tab, job, timeout=900):
    """I4.7: POST .../import answers 202 with an Import job. Wait for it to be done (its feature in the tab), then
    return the number of parts the tab holds."""
    from freeshape.engine import wire
    deadline = time.monotonic() + timeout
    while True:
        found = next((j for j in call_json(port, "GET", f"/documents/{doc}/import-jobs")["jobs"] if j["id"] == job["id"]), None)
        check(found is not None, f"job {job['id']} is not listed")
        if found["state"] == "done":
            break
        check(found["state"] in ("queued", "running"), f"import job {found['state']}: {found.get('reason')}")
        check(time.monotonic() < deadline, f"import job still {found['state']} after {timeout} s")
        time.sleep(0.5)
    status, raw = call(port, "GET", f"/documents/{doc}/tabs/{tab}/outputs")
    check(status == 200, f"GET outputs -> {status}")
    return len(wire.from_wire(raw).parts)


def start_server(folder):
    # Hermetic: serve keeps its Document registry under HOME / XDG_DATA_HOME, so point them into the temp folder.
    # A registry left in the real HOME by an earlier run (run_all.sh runs this on two venvs) must not matter.
    env = dict(os.environ, PYTHONPATH=ROOT + os.pathsep + os.environ.get("PYTHONPATH", ""), QT_QPA_PLATFORM="offscreen",
               FREESHAPE_DATA_DIR=os.path.join(TMP, "appdata"), XDG_DATA_HOME=os.path.join(TMP, "xdg"),
               HOME=os.path.join(TMP, "home"), FREESHAPE_PLUGIN_DIR=os.path.join(TMP, "plugins"))
    for d in ("appdata", "xdg", "home", "plugins"):
        os.makedirs(os.path.join(TMP, d), exist_ok=True)
    proc = subprocess.Popen([sys.executable, "-m", "freeshape", "serve", folder, "--port", "0"],
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, cwd=TMP, env=env,
                            start_new_session=True)
    lines, err = queue.Queue(), []

    def pump(stream, sink):
        for line in iter(stream.readline, ""):          # drain for ever so a full pipe never stalls the server
            sink(line)

    threading.Thread(target=pump, args=(proc.stdout, lines.put), daemon=True).start()
    threading.Thread(target=pump, args=(proc.stderr, err.append), daemon=True).start()
    deadline = time.monotonic() + READY_TIMEOUT
    while True:
        try:
            line = lines.get(timeout=0.5)
        except queue.Empty:
            line = None
        if line is not None:
            m = re.fullmatch(r"FREESHAPE_SERVE_READY port=(\d+) url=\S+", line.strip())
            check(m, f"unexpected stdout before the ready line: {line!r}")
            return proc, int(m.group(1))
        if proc.poll() is not None:
            time.sleep(0.3)
            raise Fail(f"the server exited {proc.returncode} before the ready line; stderr: {''.join(err)[-500:]}")
        if time.monotonic() > deadline:
            raise Fail(f"no ready line within {READY_TIMEOUT} s; stderr: {''.join(err)[-500:]}")


def stop_server(proc):
    try:
        if proc.poll() is None:
            proc.send_signal(signal.SIGTERM)
            try:
                proc.wait(STOP_TIMEOUT)
            except subprocess.TimeoutExpired:
                pass
    finally:
        try:
            os.killpg(proc.pid, signal.SIGKILL)         # no-op when the group is already empty
        except (ProcessLookupError, PermissionError):
            pass
        proc.wait()
        for s in (proc.stdout, proc.stderr):
            try:
                s.close()
            except Exception:                           # noqa: BLE001
                pass


def run():
    from fixtures import repeated_parts

    step_file = repeated_parts.build(os.path.join(TMP, "repeated.step"), SHAPES, COPIES)
    print(f"fixture built: {os.path.getsize(step_file)} bytes ... ok", flush=True)
    folder = os.path.join(TMP, "docs")
    os.makedirs(folder)
    proc, port = start_server(folder)
    try:
        print(f"serve ready on port {port} ... ok", flush=True)
        doc = call_json(port, "POST", "/documents", {"name": "sl0"}, want=(201,))["id"]
        call_json(port, "POST", f"/documents/{doc}/open", {})
        tabs = call_json(port, "GET", f"/documents/{doc}/tabs")["tabs"]
        tab = next((t["id"] for t in tabs if t.get("kind") == "studio"), None)
        check(tab is not None, f"no Part Studio tab in {tabs!r}")
        reply = call_json(port, "POST", f"/documents/{doc}/tabs/{tab}/import?name=repeated.step",
                          open(step_file, "rb").read(), "application/octet-stream", want=(202,))
        n = wait_import(port, doc, tab, reply)
        check(n == SHAPES * COPIES, f"import made {n} parts, expected {SHAPES * COPIES}")
        print(f"import made {n} parts ... ok", flush=True)
        call_json(port, "POST", f"/documents/{doc}/save", {})
        status, raw = call(port, "GET", f"/documents/{doc}/tabs/{tab}/outputs")
        check(status == 200 and raw, f"GET outputs -> {status}")
        print(f"outputs answer 200 ({len(raw)} bytes) ... ok", flush=True)
    finally:
        stop_server(proc)


def main():
    code = 0
    try:
        run()
    except Fail as e:
        print(f"SMOKE SL0 FAILED: {e}", flush=True)
        code = 1
    except BaseException:                               # noqa: BLE001
        import traceback
        traceback.print_exc()
        print("SMOKE SL0 FAILED: unexpected error", flush=True)
        code = 1
    finally:
        shutil.rmtree(TMP, ignore_errors=True)
    if code == 0:
        print("SMOKE SL0 OK", flush=True)
    return code


if __name__ == "__main__":
    sys.exit(main())
