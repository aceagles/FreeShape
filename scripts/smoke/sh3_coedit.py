"""Hosted co-editing smoke (slice S3, gate I3.7): `serve --hosted` in dev identity mode over a throwaway Postgres and
SeaweedFS, no network, two people A and B on one Document.

Part of the cumulative smoke gate (see s00_baseline.py for the convention). The script starts the services
(scripts/hosted/services.sh) and `freeshape serve --hosted` with dev identity (FREESHAPE_TEST=1: X-Dev-Person names the
person). A makes a Document with the Bracket's sketch, extrude and fillet, shares it with B at edit, and both people
open a socket on it. One check per line, ending `ok`:

* presence lists both people to each of them;
* A sets the extrude depth and B sets the fillet radius at the same time, both on the revision they last saw: both
  values stand in the head, and the two Microversions name A and B;
* B then sets the depth on that old revision, over the value A set: the edit is applied and A's socket gets
  `overwritten` naming B and B's own socket gets none; a stale edit by A of the radius B set tells B the same way.

Prints `SMOKE SH3 OK` and exits 0 when every check passed; a failed check prints why and exits 1. The server and the
services are stopped on success and on failure.

    both fs_py scripts/smoke/sh3_coedit.py
"""
import asyncio
import functools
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
import uuid

import aiohttp
import boto3
import psycopg
from botocore.config import Config

ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
sys.path.insert(0, ROOT)

from freeshape.hosted import db  # noqa: E402
from freeshape.hosted.blobs import ObjectBlobStore  # noqa: E402
from freeshape.hosted.store_pg import PostgresStore  # noqa: E402

A, B = "alice-sh3@example.test", "bob-sh3@example.test"
BUCKET = "fs-sh3"
READY = "FREESHAPE_SERVE_READY"
BRACKET = os.path.join(ROOT, "examples", "documents", "bracket", "bracket.fshape")


class Failed(Exception):
    pass


def check(cond, what, detail=""):
    if not cond:
        raise Failed(f"{what}: {detail}")
    print(f"{what}: ok", flush=True)


def call(port, method, path, person, body=None, headers=None):
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=120)
    try:
        h = {"X-Dev-Person": person, **(headers or {})}
        data = None
        if body is not None:
            h["Content-Type"] = "application/json"
            data = json.dumps(body)
        c.request(method, path, body=data, headers=h)
        r = c.getresponse()
        raw = r.read()
        try:
            return r.status, json.loads(raw) if raw else None
        except ValueError:
            return r.status, raw
    finally:
        c.close()


def read_ready(proc, timeout=120):
    got = queue.Queue()
    threading.Thread(target=lambda: got.put(proc.stdout.readline()), daemon=True).start()
    try:
        line = got.get(timeout=timeout)
    except queue.Empty:
        raise Failed("serve did not print its ready line") from None
    if not line.startswith(READY):
        raise Failed(f"serve did not start: {line!r} {proc.poll()}")
    return int(line.split()[1].split("=")[1])


class Socket:
    """One person's socket on the Document, with every message it gets kept in order."""

    def __init__(self, session, port, doc, person, client):
        self.session, self.port, self.doc, self.person, self.client = session, port, doc, person, client
        self.seen = []
        self.ws = None
        self.task = None

    async def open(self):
        self.ws = await self.session.ws_connect(f"http://127.0.0.1:{self.port}/ws?document={self.doc}&client={self.client}",
                                                headers={"X-Dev-Person": self.person})
        self.task = asyncio.ensure_future(self._pump())

    async def _pump(self):
        async for msg in self.ws:
            if msg.type == aiohttp.WSMsgType.TEXT:
                self.seen.append(json.loads(msg.data))

    async def until(self, ok, what, timeout=30):
        """The first message seen (so far or later) for which `ok(message)` holds."""
        seen_to = 0
        for _ in range(int(timeout * 20)):
            for m in self.seen[seen_to:]:
                if ok(m):
                    return m
            seen_to = len(self.seen)
            await asyncio.sleep(0.05)
        raise Failed(f"{self.person} did not get {what}; got {[m.get('type') for m in self.seen]}")

    async def settle(self, tag):
        """Wait for the pong of a ping: every push that was sent before it is in `seen`."""
        await self.ws.send_json({"type": "ping", "t": tag})
        await self.until(lambda m: m.get("type") == "pong" and m.get("t") == tag, "a pong")

    async def close(self):
        if self.ws is not None:
            await self.ws.close()
        if self.task is not None:
            await asyncio.gather(self.task, return_exceptions=True)


async def co_edit(port, svc):
    def req(*a, **k):
        return asyncio.to_thread(call, port, *a, **k)

    status, made = await req("POST", "/documents", A, {"name": "Co-edited bracket"})
    check(status == 201, "A makes a Document", f"{status} {made}")
    doc = made["id"]
    status, got = await req("POST", f"/documents/{doc}/open", A, {})
    check(status == 200, "A opens it", f"{status} {got}")
    status, added = await req("POST", f"/documents/{doc}/tabs", A, {"kind": "studio"})
    check(status == 201, "A adds a Part Studio", f"{status} {added}")
    tab = added["tab"]["id"]
    edit = f"/documents/{doc}/tabs/{tab}/edit"
    with open(BRACKET, "rb") as fh:
        features = json.load(fh)["features"][:3]                 # the profile sketch, its extrude, the fillet
    for f in features:
        status, got = await req("POST", edit, A, {"op": "add_feature", "feature": f})
        check(status == 200, f"A adds {f['id']} ({f['type']})", f"{status} {got}")
    status, got = await req("PUT", f"/documents/{doc}/shares", A, {"grants": [{"kind": "person", "email": B, "role": "edit"}]})
    check(status == 200, "A shares it with B at edit", f"{status} {got}")
    check((await req("POST", f"/documents/{doc}/open", B, {}))[0] == 200, "B opens it")

    def head():
        """(depth, radius) of the head's tab, from the database."""
        store = PostgresStore(functools.partial(db.connect, svc["FS_PG_DSN"]),
                              ObjectBlobStore(svc["FS_S3_URL"], BUCKET, svc["FS_S3_ACCESS_KEY"], svc["FS_S3_SECRET_KEY"]),
                              uuid.UUID(doc))
        try:
            by_id = {f["id"]: f for f in json.loads(bytes(store.read_tab(tab)).decode("utf-8"))["features"]}
        finally:
            store.close()
        return by_id["F2"]["params"]["depth"], by_id["F3"]["params"]["radius"]

    def authors():
        """The people of the Document's Microversions, newest first."""
        with psycopg.connect(svc["FS_PG_DSN"]) as conn:
            return [r[0] for r in conn.execute(
                "SELECT p.email FROM microversion m JOIN person p ON p.id = m.person WHERE m.document = %s "
                "ORDER BY m.created DESC", (uuid.UUID(doc),)).fetchall()]

    async with aiohttp.ClientSession() as session:
        sa = Socket(session, port, doc, A, "client-alice-sh3")
        sb = Socket(session, port, doc, B, "client-bob-sh3")
        try:
            await sa.open()
            hello = await sa.until(lambda m: m.get("type") == "hello", "hello")
            r0 = next(t["revision"] for t in hello["tabs"] if t["id"] == tab)
            await sb.open()
            await sb.until(lambda m: m.get("type") == "hello", "hello")

            def both(m):
                names = {p["name"] for p in m.get("people", [])} if m.get("type") == "presence" else set()
                return {A.split("@")[0], B.split("@")[0]} <= names

            for s in (sa, sb):
                m = await s.until(both, "presence naming both people")
                check(len(m["people"]) == 2, f"presence lists both people to {s.person.split('@')[0]}", m["people"])

            # A edits a depth while B edits a fillet radius, both on the revision r0
            def depth(value, base, who=A, client="client-alice-sh3"):
                return call(port, "POST", edit, who, {"op": "set_param", "feature": "F2", "key": "depth", "value": value},
                            {"X-Client-Id": client, "X-Base-Revision": str(base)})

            def radius(value, base, who=B, client="client-bob-sh3"):
                return call(port, "POST", edit, who, {"op": "set_param", "feature": "F3", "key": "radius", "value": value},
                            {"X-Client-Id": client, "X-Base-Revision": str(base)})

            before = len(authors())
            (sd, gd), (sr, gr) = await asyncio.gather(asyncio.to_thread(depth, 25.0, r0), asyncio.to_thread(radius, 2.5, r0))
            check(sd == 200 and sr == 200, "A's depth edit and B's radius edit both return 200", f"{sd} {gd} / {sr} {gr}")
            check(head() == (25.0, 2.5), "both changes stand in the head", head())
            made = authors()[: len(authors()) - before]
            check(sorted(made) == sorted([A, B]), "the two Microversions name A and B", made)
            for s in (sa, sb):
                await s.settle(1)
                check(not [m for m in s.seen if m.get("type") == "overwritten"],
                      f"edits of different features send no overwritten to {s.person.split('@')[0]}")
            r1 = max(m["revisions"][tab] for m in sa.seen if m.get("type") == "changed" and tab in m.get("revisions", {}))

            # A sets the depth; B, who has not seen it, sets it too
            status, got = await asyncio.to_thread(depth, 30.0, r1)
            check(status == 200, "A sets the depth to 30", f"{status} {got}")
            status, got = await asyncio.to_thread(depth, 40.0, r1, B, "client-bob-sh3")
            check(status == 200, "B's stale edit of the same depth is applied", f"{status} {got}")
            check(head()[0] == 40.0, "the last writer wins", head())
            note = await sa.until(lambda m: m.get("type") == "overwritten", "overwritten")
            check(note["feature"] == "F2" and note["key"] == "depth" and note["value"] == 40.0 and note["was"] == 30.0
                  and note["tab"] == tab and note["by"]["name"] == B.split("@")[0],
                  "A is told B overwrote the depth (30 to 40)", note)
            await sb.settle(2)
            check(not [m for m in sb.seen if m.get("type") == "overwritten"], "B, who overwrote, is told nothing")
            status, got = await asyncio.to_thread(radius, 3.5, r0, A, "client-alice-sh3")
            check(status == 200, "A's stale edit of the radius B set is applied", f"{status} {got}")
            note = await sb.until(lambda m: m.get("type") == "overwritten" and m.get("feature") == "F3", "overwritten")
            check(note["key"] == "radius" and note["value"] == 3.5 and note["was"] == 2.5
                  and note["by"]["name"] == A.split("@")[0], "B is told A overwrote the radius (2.5 to 3.5)", note)
        finally:
            await sa.close()
            await sb.close()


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
    serve = None
    try:
        config = os.path.join(work, "hosted.toml")
        with open(config, "w") as fh:
            fh.write('[identity]\nmode = "dev"\n')
        os.makedirs(os.path.join(work, "data"))
        senv = dict(os.environ, PYTHONPATH=ROOT + os.pathsep + os.environ.get("PYTHONPATH", ""),
                    QT_QPA_PLATFORM="offscreen", PYTHONDONTWRITEBYTECODE="1", FREESHAPE_TEST="1",
                    FS_S3_KEY=svc["FS_S3_ACCESS_KEY"], FS_S3_SECRET=svc["FS_S3_SECRET_KEY"])
        serve = subprocess.Popen([sys.executable, "-m", "freeshape", "serve", "--hosted", "--db", svc["FS_PG_DSN"],
                                  "--blobs", f"{svc['FS_S3_URL']}/{BUCKET}", "--hosted-config", config,
                                  "--data-dir", os.path.join(work, "data"), "--port", "0"],
                                 stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, cwd=work, env=senv,
                                 start_new_session=True)
        port = read_ready(serve)
        asyncio.run(co_edit(port, svc))
        print("SMOKE SH3 OK", flush=True)
    finally:
        if serve is not None and serve.poll() is None:
            try:
                os.killpg(serve.pid, signal.SIGTERM)
                serve.wait(30)
            except Exception:                                   # noqa: BLE001
                os.killpg(serve.pid, signal.SIGKILL)
        if serve is not None and serve.stdout:
            serve.stdout.close()
        subprocess.run(["sh", services, "stop"], env=env, capture_output=True, timeout=120)


def main():
    work = tempfile.mkdtemp(prefix="sh3-")
    try:
        run(work)
    except Failed as e:
        print(f"SMOKE SH3 FAILED: {e}", file=sys.stderr)
        return 1
    finally:
        shutil.rmtree(work, ignore_errors=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
