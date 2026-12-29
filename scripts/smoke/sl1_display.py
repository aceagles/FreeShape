"""Large-assembly smoke (slice S1, gate I1.6): the display manifest and mesh blobs, over HTTP only.

Builds the I0.1 fixture (12 distinct solids x 20 placed copies = 240 parts), starts `python -m freeshape serve` on
loopback in its own session, makes a Document, imports the STEP file into a Part Studio and checks the contract:

* GET .../tabs/<tab>/display lists 240 parts naming 12 mesh keys; the manifest is under 300 KB gzipped;
* the manifest plus the 12 meshes (GET .../meshes/<key>), gzipped, come to under 15% of the gzipped
  GET .../outputs reply for the same tab;
* every mesh reply carries `Cache-Control: private, max-age=31536000, immutable`;
* a second display request with the first one's ETag is 304 with no body;
* every part rebuilt from its manifest entry (the mesh's verts and vertices placed by `loc`) matches the outputs
  reply's part of the same id: same triangle count, vertices within 1e-6 mm.

    python scripts/smoke/sl1_display.py             folder mode
    python scripts/smoke/sl1_display.py --hosted    `serve --hosted` (dev identity) over scripts/hosted/services.sh

`--hosted` starts a throwaway Postgres and SeaweedFS and needs psycopg and boto3 (the harness image has them).
Prints `SMOKE SL1 OK` and exits 0, or the reason and exits 1. The server, the services and the temporary folder
are removed in a `finally`, whatever fails.
"""
import gzip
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

HOSTED = "--hosted" in sys.argv[1:]
TMP = tempfile.mkdtemp(prefix="sl1_display_")
READY_TIMEOUT = 180
HTTP_TIMEOUT = 300
STOP_TIMEOUT = 60
SHAPES, COPIES = 12, 20
PARTS = SHAPES * COPIES
MAX_MANIFEST = 300 * 1024
MAX_RATIO = 0.15
IMMUTABLE = "private, max-age=31536000, immutable"
BUCKET = "fs-sl1"
PERSON = "alice-sl1@example.test"
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


class Fail(Exception):
    pass


def check(cond, msg):
    if not cond:
        raise Fail(msg)


def call(port, method, path, body=None, ctype=None, headers=None):
    """(status, body, lower-cased headers). Sends no Accept-Encoding, so bodies come back as stored."""
    h = {"Origin": f"http://127.0.0.1:{port}", "X-Client-Id": "client-sl1smoke"}
    if HOSTED:
        h["X-Dev-Person"] = PERSON
    h.update(headers or {})
    if isinstance(body, dict):
        body, ctype = json.dumps(body).encode(), "application/json"
    if ctype:
        h["Content-Type"] = ctype
    r = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=body, headers=h, method=method)
    try:
        with OPENER.open(r, timeout=HTTP_TIMEOUT) as resp:
            return resp.status, resp.read(), {k.lower(): v for k, v in resp.getheaders()}
    except urllib.error.HTTPError as e:
        return e.code, e.read(), {k.lower(): v for k, v in e.headers.items()}


def call_json(port, method, path, body=None, ctype=None, want=(200, 201)):
    status, raw, _ = call(port, method, path, body, ctype)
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
    status, raw, _ = call(port, "GET", f"/documents/{doc}/tabs/{tab}/outputs")
    check(status == 200, f"GET outputs -> {status}")
    return len(wire.from_wire(raw).parts)


def start_services():
    """Throwaway Postgres and SeaweedFS; the dict of settings services.sh prints, with the bucket made."""
    import boto3
    from botocore.config import Config

    script = os.path.join(ROOT, "scripts", "hosted", "services.sh")
    out = subprocess.run(["sh", script, "start"], capture_output=True, text=True, timeout=300,
                         env=dict(os.environ, FS_HOSTED_DIR=os.path.join(TMP, "services")))
    check(out.returncode == 0, f"the hosted services did not start: {out.stderr[-500:]}")
    svc = dict(kv.split("=", 1) for kv in out.stdout.strip().removeprefix("export ").split())
    boto3.client("s3", endpoint_url=svc["FS_S3_URL"], aws_access_key_id=svc["FS_S3_ACCESS_KEY"],
                 aws_secret_access_key=svc["FS_S3_SECRET_KEY"], region_name="us-east-1",
                 config=Config(s3={"addressing_style": "path"})).create_bucket(Bucket=BUCKET)
    return svc


def stop_services():
    subprocess.run(["sh", os.path.join(ROOT, "scripts", "hosted", "services.sh"), "stop"], capture_output=True,
                   timeout=120, env=dict(os.environ, FS_HOSTED_DIR=os.path.join(TMP, "services")))


def start_server(argv, extra_env):
    # Hermetic: serve keeps its Document registry under HOME / XDG_DATA_HOME, so point them into the temp folder.
    env = dict(os.environ, PYTHONPATH=ROOT + os.pathsep + os.environ.get("PYTHONPATH", ""), QT_QPA_PLATFORM="offscreen",
               FREESHAPE_DATA_DIR=os.path.join(TMP, "appdata"), XDG_DATA_HOME=os.path.join(TMP, "xdg"),
               HOME=os.path.join(TMP, "home"), FREESHAPE_PLUGIN_DIR=os.path.join(TMP, "plugins"), **extra_env)
    for d in ("appdata", "xdg", "home", "plugins"):
        os.makedirs(os.path.join(TMP, d), exist_ok=True)
    proc = subprocess.Popen([sys.executable, "-m", "freeshape", "serve", *argv], stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, text=True, cwd=TMP, env=env, start_new_session=True)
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


def placed(points, loc):
    import numpy as np

    if loc is None:
        return np.asarray(points, np.float32)
    M = np.asarray(loc, float)
    return (np.asarray(points, float) @ M[:3, :3].T + M[:3, 3]).astype(np.float32)


def verify(port, doc, tab):
    import numpy as np
    from freeshape import display as D
    from freeshape.engine import wire

    base = f"/documents/{doc}/tabs/{tab}"
    status, manifest, h = call(port, "GET", f"{base}/display")
    check(status == 200 and manifest, f"GET display -> {status}")
    check(h.get("cache-control") == "no-cache" and h.get("etag"), f"display cache headers: {h}")
    shown = wire.from_wire(manifest)
    check(len(shown.parts) == PARTS, f"the manifest lists {len(shown.parts)} parts, expected {PARTS}")
    keys = sorted({p.mesh for p in shown.parts})
    check(len(keys) == SHAPES, f"the manifest names {len(keys)} mesh keys, expected {SHAPES}")
    print(f"manifest: {PARTS} parts, {SHAPES} mesh keys ... ok", flush=True)

    meshes, mesh_bytes = {}, 0
    for key in keys:
        status, block, mh = call(port, "GET", f"/documents/{doc}/meshes/{key}")
        check(status == 200, f"GET mesh {key[:12]} -> {status}")
        check(mh.get("cache-control") == IMMUTABLE, f"mesh {key[:12]} Cache-Control {mh.get('cache-control')!r}")
        meshes[key] = D.decode_mesh(block)
        mesh_bytes += len(gzip.compress(block))
    print(f"all {SHAPES} mesh replies carry the immutable header ... ok", flush=True)

    status, raw_outputs, _ = call(port, "GET", f"{base}/outputs")
    check(status == 200 and raw_outputs, f"GET outputs -> {status}")
    old = wire.from_wire(raw_outputs)

    packed_manifest = len(gzip.compress(manifest))
    check(packed_manifest < MAX_MANIFEST, f"manifest {packed_manifest} bytes gzipped, limit {MAX_MANIFEST}")
    total, old_total = packed_manifest + mesh_bytes, len(gzip.compress(raw_outputs))
    check(total < MAX_RATIO * old_total,
          f"manifest + meshes {total} bytes gzipped is {total / old_total:.1%} of outputs {old_total}, limit {MAX_RATIO:.0%}")
    print(f"manifest {packed_manifest} B + meshes {mesh_bytes} B = {total / old_total:.1%} of outputs "
          f"{old_total} B (gzipped) ... ok", flush=True)

    status, empty, h2 = call(port, "GET", f"{base}/display", headers={"If-None-Match": h["etag"]})
    check(status == 304 and empty == b"", f"second display with the ETag -> {status} ({len(empty)} bytes)")
    print("second display is 304 ... ok", flush=True)

    ref = {p.id: p for p in old.parts}
    check(len(ref) == PARTS and {p.id for p in shown.parts} == set(ref), "the two replies list different parts")
    worst = 0.0
    for p in shown.parts:
        m, r = meshes[p.mesh], ref[p.id].mesh
        check(m.tris.shape == r.tris.shape, f"part {p.id}: {m.tris.shape[0]} triangles, outputs has {r.tris.shape[0]}")
        for name in ("verts", "vertices"):
            got, want = placed(getattr(m, name), p.loc), np.asarray(getattr(r, name))
            check(got.shape == want.shape, f"part {p.id}: {name} shape {got.shape} != {want.shape}")
            if got.size:
                worst = max(worst, float(np.max(np.abs(got - want))))
        check(worst <= 1e-6, f"part {p.id}: vertices differ by {worst} mm, limit 1e-6")
    print(f"{PARTS} parts rebuilt from manifest + meshes match outputs (worst {worst:.2e} mm) ... ok", flush=True)


def run():
    from fixtures import repeated_parts

    step_file = repeated_parts.build(os.path.join(TMP, "repeated.step"), SHAPES, COPIES)
    print(f"fixture built: {os.path.getsize(step_file)} bytes ... ok", flush=True)
    svc = None
    if HOSTED:
        svc = start_services()
        config = os.path.join(TMP, "hosted.toml")
        with open(config, "w") as fh:
            fh.write('[identity]\nmode = "dev"\n')
        os.makedirs(os.path.join(TMP, "data"), exist_ok=True)
        argv = ["--hosted", "--db", svc["FS_PG_DSN"], "--blobs", f"{svc['FS_S3_URL']}/{BUCKET}",
                "--hosted-config", config, "--data-dir", os.path.join(TMP, "data"), "--port", "0"]
        extra = {"FS_S3_KEY": svc["FS_S3_ACCESS_KEY"], "FS_S3_SECRET": svc["FS_S3_SECRET_KEY"], "FREESHAPE_TEST": "1"}
    else:
        folder = os.path.join(TMP, "docs")
        os.makedirs(folder)
        argv, extra = [folder, "--port", "0"], {}
    try:
        proc, port = start_server(argv, extra)
        try:
            print(f"serve{' --hosted' if HOSTED else ''} ready on port {port} ... ok", flush=True)
            doc = call_json(port, "POST", "/documents", {"name": "sl1"}, want=(201,))["id"]
            call_json(port, "POST", f"/documents/{doc}/open", {})
            tabs = call_json(port, "GET", f"/documents/{doc}/tabs")["tabs"]
            tab = next((t["id"] for t in tabs if t.get("kind") == "studio"), None)
            if tab is None:                              # a hosted Document starts with no tab
                tab = call_json(port, "POST", f"/documents/{doc}/tabs", {"kind": "studio"}, want=(201,))["tab"]["id"]
            with open(step_file, "rb") as fh:
                reply = call_json(port, "POST", f"/documents/{doc}/tabs/{tab}/import?name=repeated.step", fh.read(),
                                  "application/octet-stream", want=(202,))
            n = wait_import(port, doc, tab, reply)
            check(n == PARTS, f"import made {n} parts, expected {PARTS}")
            print(f"import made {n} parts ... ok", flush=True)
            verify(port, doc, tab)
        finally:
            stop_server(proc)
    finally:
        if svc is not None:
            stop_services()


def main():
    code = 0
    try:
        run()
    except Fail as e:
        print(f"SMOKE SL1 FAILED: {e}", flush=True)
        code = 1
    except BaseException:                               # noqa: BLE001
        import traceback
        traceback.print_exc()
        print("SMOKE SL1 FAILED: unexpected error", flush=True)
        code = 1
    finally:
        shutil.rmtree(TMP, ignore_errors=True)
    if code == 0:
        print("SMOKE SL1 OK", flush=True)
    return code


if __name__ == "__main__":
    sys.exit(main())
