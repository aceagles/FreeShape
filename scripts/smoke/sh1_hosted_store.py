"""Hosted store smoke (slice S1, gate I1.12): `serve --hosted` over a throwaway Postgres and SeaweedFS, no network.

Part of the cumulative smoke gate (see s00_baseline.py for the convention). The script starts the services
(scripts/hosted/services.sh) and `freeshape serve --hosted` with dev identity (FREESHAPE_TEST=1, `[identity] mode =
"dev"`), makes a Document, opens it, adds a Part Studio tab and sends five edits over the WebSocket (a sketch, an
extrude, three set_param). It then stops serve with SIGTERM, starts it again over the same database and blobs, and
reopens the Document. One check per line, ending `ok`:

* the Workspace has 7 Microversions: `create` (the Document's first), then the 6 of the card: `add_tab` and five edits,
  each naming its op, in order, and each with a summary;
* after the restart the tab list, the feature list and the part hashes (decoded engine outputs, not wire bytes) equal
  those before it, and no Microversion is added by the reopen;
* the data dir holds no `.freeshape-lock` and no `.git`;
* every feature id made matches ^F\\d+-[a-z2-7]{4}$ and the tab id ^T\\d+-[a-z2-7]{4}$.

Prints `SMOKE SH1 OK` and exits 0 when every check passed; a failed check prints why and exits 1. Serve and the
services are stopped on success and on failure.

    both fs_py scripts/smoke/sh1_hosted_store.py
"""
import asyncio
import http.client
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
import uuid

import aiohttp
import boto3
import psycopg
from botocore.config import Config

ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
sys.path.insert(0, ROOT)

from freeshape.document import PartStudioDoc  # noqa: E402
from freeshape.engine import wire  # noqa: E402
from freeshape.sketch import Sketch  # noqa: E402

BUCKET = "fs-sh1"
READY = "FREESHAPE_SERVE_READY"
CLIENT = "sh1-client-0001"
PERSON = "smoke-sh1@freeshape.invalid"
TOP = {"kind": "std", "name": "Top"}
FEATURE_ID = re.compile(r"^F\d+-[a-z2-7]{4}$")
TAB_ID = re.compile(r"^T\d+-[a-z2-7]{4}$")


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


def call(port, method, path, body=None):
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=180)
    try:
        c.request(method, path, body=None if body is None else json.dumps(body),
                  headers={"Content-Type": "application/json"} if body is not None else {})
        r = c.getresponse()
        raw = r.read()
        return r.status, raw
    finally:
        c.close()


def jcall(port, method, path, body=None):
    status, raw = call(port, method, path, body)
    return status, (json.loads(raw) if raw else None)


def rectangle():
    s = Sketch()
    p = [s.add_point(0, 0), s.add_point(40, 0), s.add_point(40, 25), s.add_point(0, 25)]
    for a, b in zip(p, p[1:] + p[:1]):
        s.add_line(a, b)
    s.solve()
    return s.to_dict()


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
    data_dir = os.path.join(work, "data")
    os.makedirs(data_dir)
    senv = dict(os.environ, PYTHONPATH=ROOT + os.pathsep + os.environ.get("PYTHONPATH", ""),
                QT_QPA_PLATFORM="offscreen", PYTHONDONTWRITEBYTECODE="1", FREESHAPE_TEST="1",
                FS_S3_KEY=svc["FS_S3_ACCESS_KEY"], FS_S3_SECRET=svc["FS_S3_SECRET_KEY"])
    procs = []

    def start():
        p = subprocess.Popen([sys.executable, "-m", "freeshape", "serve", "--hosted", "--db", svc["FS_PG_DSN"],
                              "--blobs", f"{svc['FS_S3_URL']}/{BUCKET}", "--hosted-config", config,
                              "--data-dir", data_dir, "--port", "0"],
                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, cwd=work, env=senv,
                             start_new_session=True)
        procs.append(p)
        return p, read_ready(p)

    def stop(p):
        os.killpg(p.pid, signal.SIGTERM)
        try:
            rc = p.wait(60)
        except subprocess.TimeoutExpired:
            os.killpg(p.pid, signal.SIGKILL)
            raise Failed("serve did not stop on SIGTERM within 60 s") from None
        p.stdout.close()
        return rc

    def snapshot(port, doc, tab):
        """What a reopened Document must give back: tab list, feature list, decoded part hashes, depth."""
        status, tabs = jcall(port, "GET", f"/documents/{doc}/tabs")
        check(status == 200, "GET tabs", f"{status} {tabs}")
        status, raw = call(port, "GET", f"/documents/{doc}/tabs/{tab}/outputs")
        check(status == 200, "GET outputs", status)
        o = wire.from_wire(raw)
        return {"tabs": [(t["id"], t["name"], t["kind"]) for t in tabs["tabs"]],
                "features": [(f.id, f.type, f.name, f.error) for f in o.features],
                "parts": sorted((p.id, p.name, p.hash) for p in o.parts)}, o

    try:
        serve, port = start()
        status, me = jcall(port, "GET", "/me")
        check(status == 200, "dev identity answers /me", f"{status} {me}")
        status, made = jcall(port, "POST", "/documents", {"name": "Smoke bracket"})
        check(status == 201, "make a Document", f"{status} {made}")
        doc = made["id"]
        status, opened = jcall(port, "POST", f"/documents/{doc}/open", {})
        check(status == 200 and not opened.get("read_only"), "open it", f"{status} {opened}")
        status, added = jcall(port, "POST", f"/documents/{doc}/tabs", {"kind": "studio"})
        check(status == 201, "add a Part Studio tab", f"{status} {added}")
        tab = added["tab"]["id"]
        check(TAB_ID.match(tab), "the tab id has the hosted form", tab)

        def feature(ftype, name, **params):
            f = PartStudioDoc().make_feature(ftype)
            f.pop("id")                                        # the hosted session mints it
            f.update(name=name, params={**f["params"], **params})
            return f

        state = {}

        def edit_for(i):
            if i == 0:
                return {"op": "add_feature", "feature": feature("sketch", "Sketch 1", plane=TOP, sketch=rectangle())}
            if i == 1:
                _, raw = call(port, "GET", f"/documents/{doc}/tabs/{tab}/outputs")
                sk = wire.from_wire(raw).sketches[0]
                ref = {"sketch": sk.id, **sk.regions[0]}
                if sk.region_names and sk.region_names[0]:
                    ref["name"] = sk.region_names[0]
                state["extrude_args"] = dict(regions=[ref], depth=10.0, op="new")
                return {"op": "add_feature", "feature": feature("extrude", "Extrude 1", **state["extrude_args"])}
            return {"op": "set_param", "feature": state["extrude"], "key": "depth", "value": (12.0, 15.0, 9.0)[i - 2]}

        # The WebSocket client needs the extrude's id before edit 2, so the edits go in two socket sessions' worth of
        # work done in one loop: edits 0-1 first, then the id is read, then 2-4.
        async def send_all():
            first = await ws_edits_range(0, 2)
            _, raw = call(port, "GET", f"/documents/{doc}/tabs/{tab}/outputs")
            ext = [f for f in wire.from_wire(raw).features if f.type == "extrude"]
            check(len(ext) == 1 and ext[0].error is None, "the extrude built", [(f.type, f.error) for f in wire.from_wire(raw).features])
            state["extrude"] = ext[0].id
            return first + await ws_edits_range(2, 5)

        async def ws_edits_range(lo, hi):
            out = []
            async with aiohttp.ClientSession() as s, \
                    s.ws_connect(f"http://127.0.0.1:{port}/ws?client={CLIENT}&document={doc}") as ws:
                for i in range(lo, hi):
                    await ws.send_json({"type": "edit", "id": f"e{i}", "document": doc, "tab": tab, "edit": edit_for(i)})
                    while True:
                        msg = await asyncio.wait_for(ws.receive(), 120)
                        if msg.type != aiohttp.WSMsgType.TEXT:
                            raise Failed(f"the socket gave {msg.type!r} during edit {i}")
                        data = json.loads(msg.data)
                        if data.get("id") == f"e{i}":
                            break
                    if data.get("type") != "edited":
                        raise Failed(f"edit {i} was not accepted: {data}")
                    out.append(data)
            return out

        answers = asyncio.run(asyncio.wait_for(send_all(), 600))
        check(len(answers) == 5, "five edits sent over the WebSocket and answered `edited`", answers)

        # Microversions
        did = uuid.UUID(doc)
        with psycopg.connect(svc["FS_PG_DSN"]) as conn:
            rows = conn.execute("SELECT m.ops, m.summary FROM microversion m JOIN workspace w ON w.id = m.workspace "
                                "WHERE m.document = %s AND w.name = 'main' ORDER BY m.created", (did,)).fetchall()
        names = [[o["op"] for o in ops] for ops, _ in rows]
        # 7 rows: the Document's `create`, then the card's 6 = one add_tab + five edits.
        check(len(rows) == 7 and names[0] == ["create"], "the Workspace has `create` and then 6 Microversions", names)
        after = names[1:]
        check(after == [["add_tab"], ["add_feature"], ["add_feature"], ["set_param"], ["set_param"], ["set_param"]],
              "the 6 after creation name their ops (add_tab, add_feature x2, set_param x3)", names)
        check(all(s for _, s in rows), "each Microversion has a summary", [s for _, s in rows])
        check([o["value"] for ops, _ in rows[4:] for o in ops] == [12.0, 15.0, 9.0], "the three set_params carry 12, 15, 9",
              [ops for ops, _ in rows])

        before, o_before = snapshot(port, doc, tab)
        feature_ids = [f[0] for f in before["features"]]
        check(len(feature_ids) == 2 and all(FEATURE_ID.match(i) for i in feature_ids),
              "every feature id made matches ^F\\d+-[a-z2-7]{4}$", feature_ids)
        check(len(before["parts"]) == 1, "the model has one part", before["parts"])

        # Stop on SIGTERM, start again, reopen.
        rc = stop(serve)
        check(rc == 0, "serve exits 0 on SIGTERM", rc)
        procs.clear()
        serve, port = start()
        status, opened = jcall(port, "POST", f"/documents/{doc}/open", {})
        check(status == 200 and not opened.get("read_only"), "reopen the Document after the restart", f"{status} {opened}")
        again, _ = snapshot(port, doc, tab)
        check(again["tabs"] == before["tabs"], "the tab list is the same after the restart", (again["tabs"], before["tabs"]))
        check(again["features"] == before["features"], "the feature list is the same after the restart",
              (again["features"], before["features"]))
        check(again["parts"] == before["parts"], "the part hashes are the same after the restart",
              (again["parts"], before["parts"]))
        with psycopg.connect(svc["FS_PG_DSN"]) as conn:
            n = conn.execute("SELECT count(*) FROM microversion WHERE document = %s", (did,)).fetchone()[0]
        check(n == 7, "reopening made no Microversion", n)

        # data dir
        found = [os.path.join(d, n) for d, dirs, files in os.walk(data_dir) for n in dirs + files
                 if n in (".freeshape-lock", ".git")]
        check(not found, "the data dir has no .freeshape-lock and no .git", found)
        stop(serve)
        procs.clear()
        print("SMOKE SH1 OK", flush=True)
    finally:
        for p in procs:
            if p.poll() is None:
                try:
                    os.killpg(p.pid, signal.SIGKILL)
                except Exception:                              # noqa: BLE001
                    pass
        subprocess.run(["sh", services, "stop"], env=env, capture_output=True, timeout=120)


def main():
    work = tempfile.mkdtemp(prefix="sh1-")
    try:
        run(work)
    except Failed as e:
        print(f"SMOKE SH1 FAILED: {e}", file=sys.stderr)
        return 1
    finally:
        shutil.rmtree(work, ignore_errors=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
