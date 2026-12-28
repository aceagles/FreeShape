"""Hosting smoke (slice S7, gate I7.6): two `serve --hosted` hosts over one Postgres and one blob store, no network.

Part of the cumulative smoke gate (see s00_baseline.py for the convention). The script starts the services
(scripts/hosted/services.sh) and two `freeshape serve --hosted` processes with dev identity (FREESHAPE_TEST=1),
`--host-id host-a` and `--host-id host-b`, each with its own data dir. One check per line, ending `ok`:

* host-a opens a Document D and edits it; host-b's open of D is 409 and names host-a;
* host-a is killed with SIGKILL (its whole process group); host-b's open of D is 409 until the placement lease
  (30 s, not configurable) expires, then 200, and the edit host-a made is in D's features;
* host-b's /metrics (bearer token from FS_METRICS_TOKEN) has freeshape_open_documents, freeshape_workers,
  freeshape_worker_rss_bytes, freeshape_edit_seconds, freeshape_clients and freeshape_drag_rtt_seconds.

Prints `SMOKE SH7 OK` and exits 0 when every check passed; a failed check prints why and exits 1. Both hosts and the
services are stopped on success and on failure; only processes this script started are touched.

    both fs_py scripts/smoke/sh7_hosting.py
"""
import http.client
import json
import os
import queue
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time

import boto3
from botocore.config import Config

ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
sys.path.insert(0, ROOT)

from freeshape.engine import wire  # noqa: E402

BUCKET = "fs-sh7"
READY = "FREESHAPE_SERVE_READY"
TOKEN = "sh7-metrics-token"
LEASE_WAIT = 90                       # the lease lasts 30 s; allow for the poll and a slow host
METRICS = ("freeshape_open_documents", "freeshape_workers", "freeshape_worker_rss_bytes", "freeshape_edit_seconds",
           "freeshape_clients", "freeshape_drag_rtt_seconds")


class Failed(Exception):
    pass


def check(cond, what, detail=""):
    if not cond:
        raise Failed(f"{what}: {detail}")
    print(f"{what}: ok", flush=True)


def read_ready(proc, timeout=180):
    """The port from serve's ready line, or Failed."""
    got = queue.Queue()
    threading.Thread(target=lambda: got.put(proc.stdout.readline()), daemon=True).start()
    try:
        line = got.get(timeout=timeout)
    except queue.Empty:
        raise Failed("serve did not print its ready line") from None
    if not line.startswith(READY):
        raise Failed(f"serve did not start: {line!r} {proc.poll()}")
    return int(line.split()[1].split("=")[1])


def call(port, method, path, body=None, headers=None):
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=180)
    try:
        h = dict(headers or {})
        if body is not None:
            h["Content-Type"] = "application/json"
        c.request(method, path, body=None if body is None else json.dumps(body), headers=h)
        r = c.getresponse()
        return r.status, r.read()
    finally:
        c.close()


def jcall(port, method, path, body=None, headers=None):
    status, raw = call(port, method, path, body, headers)
    try:
        return status, (json.loads(raw) if raw else None)
    except ValueError:
        return status, raw


def run(work):
    services = os.path.join(ROOT, "scripts", "hosted", "services.sh")
    env = dict(os.environ, FS_HOSTED_DIR=os.path.join(work, "services"))
    out = subprocess.run(["sh", services, "start"], capture_output=True, text=True, env=env, timeout=300)
    if out.returncode != 0:
        raise Failed(f"the hosted services did not start: {out.stderr}")
    svc = dict(kv.split("=", 1) for kv in out.stdout.strip().removeprefix("export ").split())
    boto3.client("s3", endpoint_url=svc["FS_S3_URL"], aws_access_key_id=svc["FS_S3_ACCESS_KEY"],
                 aws_secret_access_key=svc["FS_S3_SECRET_KEY"], region_name="us-east-1",
                 config=Config(s3={"addressing_style": "path"})).create_bucket(Bucket=BUCKET)

    config = os.path.join(work, "hosted.toml")
    with open(config, "w") as fh:
        fh.write('[identity]\nmode = "dev"\n')
    senv = dict(os.environ, PYTHONPATH=ROOT + os.pathsep + os.environ.get("PYTHONPATH", ""),
                QT_QPA_PLATFORM="offscreen", PYTHONDONTWRITEBYTECODE="1", FREESHAPE_TEST="1",
                FS_S3_KEY=svc["FS_S3_ACCESS_KEY"], FS_S3_SECRET=svc["FS_S3_SECRET_KEY"], FS_METRICS_TOKEN=TOKEN)
    procs = []

    def start(host_id):
        data = os.path.join(work, f"data-{host_id}")
        os.makedirs(data)
        p = subprocess.Popen([sys.executable, "-m", "freeshape", "serve", "--hosted", "--db", svc["FS_PG_DSN"],
                              "--blobs", f"{svc['FS_S3_URL']}/{BUCKET}", "--hosted-config", config,
                              "--host-id", host_id, "--data-dir", data, "--port", "0"],
                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, cwd=work, env=senv,
                             start_new_session=True)
        procs.append(p)
        return p, read_ready(p)

    def var(name):
        return {"op": "add_feature", "feature": {"type": "variable", "name": f"#{name} = 1", "suppressed": False,
                                                 "params": {"name": name, "expr": "1"}}}

    try:
        a, pa = start("host-a")
        b, pb = start("host-b")
        check(pa != pb, "two hosts are up on different ports", (pa, pb))

        status, made = jcall(pa, "POST", "/documents", {"name": "Hosting smoke"})
        check(status == 201, "host-a makes a Document", f"{status} {made}")
        doc = made["id"]
        status, opened = jcall(pa, "POST", f"/documents/{doc}/open", {})
        check(status == 200, "host-a opens D", f"{status} {opened}")
        status, added = jcall(pa, "POST", f"/documents/{doc}/tabs", {"kind": "studio"})
        check(status == 201, "host-a adds a Part Studio tab", f"{status} {added}")
        tab = added["tab"]["id"]
        status, got = jcall(pa, "POST", f"/documents/{doc}/tabs/{tab}/edit", var("last"))
        check(status == 200, "host-a edits D", f"{status} {got}")

        status, got = jcall(pb, "POST", f"/documents/{doc}/open", {})
        check(status == 409 and isinstance(got, dict) and got.get("holder") == "host-a",
              "host-b's open of D is 409 and names host-a", f"{status} {got}")

        a.send_signal(signal.SIGKILL)
        a.wait(30)
        try:
            os.killpg(a.pid, signal.SIGKILL)                    # its workers, which SIGKILL on the parent left behind
        except ProcessLookupError:
            pass
        a.stdout.close()
        check(a.returncode == -signal.SIGKILL, "host-a is killed with SIGKILL", a.returncode)

        t0 = time.time()
        status, got = jcall(pb, "POST", f"/documents/{doc}/open", {})
        while status == 409 and time.time() - t0 < LEASE_WAIT:
            time.sleep(2)
            status, got = jcall(pb, "POST", f"/documents/{doc}/open", {})
        check(status == 200, f"host-b opens D once the lease expires ({time.time() - t0:.0f} s after the kill)",
              f"{status} {got}")
        status, raw = call(pb, "GET", f"/documents/{doc}/tabs/{tab}/outputs")
        check(status == 200, "host-b serves D's outputs", status)
        names = [f.name for f in wire.from_wire(raw).features]
        check(len(names) == 1 and "last" in names[0], "host-a's last edit is in D on host-b", names)
        status, got = jcall(pb, "POST", f"/documents/{doc}/tabs/{tab}/edit", var("after"))
        check(status == 200, "host-b can edit D", f"{status} {got}")

        status, raw = call(pb, "GET", "/metrics", headers={"Authorization": f"Bearer {TOKEN}"})
        check(status == 200, "host-b's /metrics answers with the token", status)
        text = raw.decode("utf-8", "replace")
        for name in METRICS:
            check(any(line.startswith(name) for line in text.splitlines() if not line.startswith("#")),
                  f"/metrics has {name}", text[:300])
        print("SMOKE SH7 OK", flush=True)
    finally:
        for p in procs:
            if p.poll() is None:
                try:
                    os.killpg(p.pid, signal.SIGTERM)
                    p.wait(30)
                except Exception:                              # noqa: BLE001
                    try:
                        os.killpg(p.pid, signal.SIGKILL)
                    except Exception:                          # noqa: BLE001
                        pass
            if p.stdout and not p.stdout.closed:
                p.stdout.close()
        subprocess.run(["sh", services, "stop"], env=env, capture_output=True, timeout=120)


def main():
    work = tempfile.mkdtemp(prefix="sh7-")
    try:
        run(work)
    except Failed as e:
        print(f"SMOKE SH7 FAILED: {e}", file=sys.stderr)
        return 1
    finally:
        shutil.rmtree(work, ignore_errors=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
