"""Hosted Feature-claims smoke (slice S4, gate I4.6): `serve --hosted` in dev identity mode over a throwaway Postgres and
SeaweedFS, no network, two people, A and B, each on their own sockets.

Part of the cumulative smoke gate (see s00_baseline.py for the convention). One check per line, ending `ok`:

* A makes a Document (the Bracket example's Part Studio) and adds two sketches, F and G, and shares it with B at edit;
* A opens F and G (one socket each); B's open of either is refused `claimed`, naming A;
* B, watching F, receives `watch.sketch` frames of A's drag, and the points in them move;
* B asks for F (`claim.asked`, A is told) and its take is refused with the seconds left; 20 s after the request it
  takes F: the take is answered after A's sketch was committed as one Microversion by A (replace_feature, with what A
  drew), A gets `claim.lost` (taken, committed), and B's open of F shows A's drawing;
* A's socket for G is closed with its sketch unfinished: B's open of G is refused while the claim stands and succeeds
  within 35 s of the disconnect, and G then holds what A drew (committed as A's Microversion on the lapse);
* with B editing F (a line added, no commit), serve is killed with SIGKILL after the 1 s draft write and restarted over
  the same database; B reopens F and gets "restored" (drawn by B) with the line B added before the kill.

The take-over wait and the lapse wait run side by side, so the whole run takes about a minute. Prints `SMOKE SH4 OK` and
exits 0 when every check passed; a failed check prints why (and the tail of serve's log) and exits 1. Serve and the
services are stopped on success and on failure.

    both fs_py scripts/smoke/sh4_claims.py
"""
import asyncio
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
import uuid

import aiohttp
import boto3
import psycopg
from botocore.config import Config

ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
sys.path.insert(0, ROOT)

import functools  # noqa: E402

from freeshape.hosted import db  # noqa: E402
from freeshape.hosted.blobs import ObjectBlobStore  # noqa: E402
from freeshape.hosted.microversions import OP_FORMAT_VERSION  # noqa: E402
from freeshape.hosted.store_pg import PostgresStore  # noqa: E402

BRACKET = os.path.join(ROOT, "examples", "documents", "bracket")
A, B = "alice-sh4@example.test", "bob-sh4@example.test"
BUCKET = "fs-sh4"
READY = "FREESHAPE_SERVE_READY"
TOP = {"kind": "std", "name": "Top"}
TAKE_WAIT = 20          # seconds after a request before a take is allowed
LAPSE_LIMIT = 35        # seconds after the holder's disconnect within which its claim must be gone


class Failed(Exception):
    pass


def check(cond, what, detail=""):
    if not cond:
        raise Failed(f"{what}: {detail}")
    print(f"{what}: ok", flush=True)


def http_call(port, method, path, who, body=None):
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=120)
    try:
        h = {"X-Dev-Person": who}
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


class Sock:
    """One client's socket: every message it gets goes to `log` (with its time); `ask` waits for the answer to its id."""

    def __init__(self, session, port, who, client, doc):
        self.session, self.port, self.who, self.client, self.doc = session, port, who, client, doc
        self.log = []
        self.ws = None
        self.ids = iter(range(1, 10 ** 6))
        self.reader = None
        self.closed = False

    async def __aenter__(self):
        self.ws = await self.session.ws_connect(f"http://127.0.0.1:{self.port}/ws?document={self.doc}&client={self.client}",
                                                headers={"X-Dev-Person": self.who})
        self.reader = asyncio.create_task(self._read())
        await self.until(lambda m: m.get("type") == "hello", 30)
        return self

    async def __aexit__(self, *exc):
        await self.close()

    async def close(self):
        if not self.closed:
            self.closed = True
            await self.ws.close()
            self.reader.cancel()

    async def _read(self):
        async for msg in self.ws:
            if msg.type == aiohttp.WSMsgType.TEXT:
                data = json.loads(msg.data)
                self.log.append((time.monotonic(), data))

    async def until(self, pred, timeout, since=0):
        """The first message from log index `since` on that `pred` accepts, waiting up to `timeout` seconds."""
        end = time.monotonic() + timeout
        i = since
        while True:
            while i < len(self.log):
                if pred(self.log[i][1]):
                    return self.log[i][1]
                i += 1
            if time.monotonic() > end:
                raise Failed(f"{self.who} {self.client}: no message arrived within {timeout}s; last: {[m for _, m in self.log[-3:]]}")
            await asyncio.sleep(0.02)

    async def ask(self, kind, timeout=60, **fields):
        ident = next(self.ids)
        mark = len(self.log)
        await self.ws.send_json({"type": kind, "id": ident, "document": self.doc, **fields})
        return await self.until(lambda m: m.get("id") == ident, timeout, mark)

    def count(self, pred):
        return sum(1 for _, m in self.log if pred(m))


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


class Serve:
    """`freeshape serve --hosted` as a subprocess whose output goes to a log file, so it can be killed and started again."""

    def __init__(self, work, svc, config):
        self.work, self.svc, self.config = work, svc, config
        self.proc = None
        self.port = None
        self.starts = 0

    def start(self):
        self.starts += 1
        senv = dict(os.environ, PYTHONPATH=ROOT + os.pathsep + os.environ.get("PYTHONPATH", ""),
                    QT_QPA_PLATFORM="offscreen", PYTHONDONTWRITEBYTECODE="1", FREESHAPE_TEST="1",
                    FS_S3_KEY=self.svc["FS_S3_ACCESS_KEY"], FS_S3_SECRET=self.svc["FS_S3_SECRET_KEY"])
        self.log = open(os.path.join(self.work, "serve.log"), "ab")
        self.proc = subprocess.Popen([sys.executable, "-m", "freeshape", "serve", "--hosted", "--db", self.svc["FS_PG_DSN"],
                                      "--blobs", f"{self.svc['FS_S3_URL']}/{BUCKET}", "--hosted-config", self.config,
                                      "--data-dir", os.path.join(self.work, "data"), "--host-id", "sh4-host", "--port", "0"],
                                     stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, cwd=self.work, env=senv,
                                     start_new_session=True)
        # the ready line is read here; everything after it is copied to the log by a thread
        self.port = read_ready(self.proc)

        def pump(p=self.proc, out=self.log):
            for line in p.stdout:
                out.write(line.encode())
                out.flush()
        threading.Thread(target=pump, daemon=True).start()

    def kill(self):
        os.killpg(self.proc.pid, signal.SIGKILL)
        self.proc.wait(30)

    def stop(self):
        if self.proc is not None and self.proc.poll() is None:
            try:
                os.killpg(self.proc.pid, signal.SIGTERM)
                self.proc.wait(30)
            except Exception:                                   # noqa: BLE001
                os.killpg(self.proc.pid, signal.SIGKILL)

    def tail(self, n=40):
        try:
            with open(os.path.join(self.work, "serve.log"), errors="replace") as fh:
                return "".join(fh.readlines()[-n:])
        except OSError:
            return ""


async def scenario(serve, svc):
    port = serve.port

    def micro():
        """[(email, ops)] of the Document's Microversions, oldest first."""
        with psycopg.connect(svc["FS_PG_DSN"]) as conn:
            return [(e, ops) for e, ops in conn.execute(
                "SELECT p.email, m.ops FROM microversion m JOIN person p ON p.id = m.person WHERE m.document = %s "
                "ORDER BY m.created", (uuid.UUID(doc),)).fetchall()]

    # A's Document: the Bracket's Part Studio and two new committed sketches, F and G, each one line; shared with B at edit
    status, made = http_call(port, "POST", "/documents", A, {"name": "Claims smoke"})
    check(status == 201, "A makes a Document", f"{status} {made}")
    doc = made["id"]
    # The Document's first head is the Bracket example: a tab-list change is not stored as a Microversion yet, so a Part
    # Studio added over the API would be gone after the restart, while an imported one is in the database.
    with psycopg.connect(svc["FS_PG_DSN"]) as conn:
        person = conn.execute("SELECT id FROM person WHERE email = %s", (A,)).fetchone()[0]
    seed = PostgresStore(functools.partial(db.connect, svc["FS_PG_DSN"]),
                         ObjectBlobStore(svc["FS_S3_URL"], BUCKET, svc["FS_S3_ACCESS_KEY"], svc["FS_S3_SECRET_KEY"]), uuid.UUID(doc))
    with open(os.path.join(BRACKET, "document.json"), "rb") as fh:
        manifest = json.load(fh)
    manifest["id"] = doc
    seed.write_manifest(json.dumps(manifest).encode())
    for t in manifest["tabs"]:
        seed.place_tab(t["id"], t["file"])
        with open(os.path.join(BRACKET, t["file"]), "rb") as fh:
            seed.write_tab(t["id"], fh.read())
    seed.commit([{"op": "import"}], person, "import the Bracket", OP_FORMAT_VERSION)
    seed.close()
    check(http_call(port, "POST", f"/documents/{doc}/open", A, {})[0] == 200, "A opens it")
    tab = "T1"
    status, tabs = http_call(port, "GET", f"/documents/{doc}/tabs", A)
    check(status == 200 and any(t["id"] == tab and t["kind"] == "studio" for t in tabs["tabs"]), "its tab T1 is a Part Studio", tabs)
    http_call(port, "GET", "/me", B)
    status, got = http_call(port, "PUT", f"/documents/{doc}/shares", A, {"grants": [{"kind": "person", "email": B, "role": "edit"}]})
    check(status == 200, "A shares it with B at edit", f"{status} {got}")

    async with aiohttp.ClientSession() as session:
        async def sock(who, client):
            return await Sock(session, port, who, client, doc).__aenter__()

        feats = {}
        async with await sock(A, "alice-setup") as s:
            for name, line in (("F", [[0.0, 0.0], [30.0, 0.0]]), ("G", [[0.0, 10.0], [30.0, 10.0]])):
                opened = await s.ask("sketch.open", tab=tab, plane=TOP)
                check(opened["type"] == "sketch.opened", f"A opens a new sketch for {name}", opened)
                added = await s.ask("sketch.add", shape="line", picks=line)
                check(added["type"] == "sketch.changed", f"A draws a line for {name}", added)
                done = await s.ask("sketch.commit")
                check(done["type"] == "sketch.committed", f"A commits sketch {name}", done)
                feats[name] = done["feature"]
        F, G = feats["F"], feats["G"]
        base = len(micro())

        a1, a2 = await sock(A, "alice-client-f"), await sock(A, "alice-client-g")
        b1, b2 = await sock(B, "bob-client-f"), await sock(B, "bob-client-g")
        try:
            # A holds F and G, with a line more each; B is refused and watches
            opened = await a1.ask("sketch.open", tab=tab, feature=F)
            check(opened["type"] == "sketch.opened", "A opens F", opened)
            line_f = (await a1.ask("sketch.add", shape="line", picks=[[0.0, 20.0], [30.0, 20.0]]))["made"]
            check(len(line_f["entities"]) == 1, "A draws a second line in F", line_f)
            opened = await a2.ask("sketch.open", tab=tab, feature=G)
            check(opened["type"] == "sketch.opened", "A opens G", opened)
            line_g = (await a2.ask("sketch.add", shape="line", picks=[[0.0, 20.0], [30.0, 20.0]]))["made"]["entities"][0]

            got = await b1.ask("sketch.open", tab=tab, feature=F)
            check(got["type"] == "claimed" and got["holder"]["name"] and got["feature"] == F,
                  "B's open of F is refused: claimed by A", got)
            holder = got["holder"]
            got = await b2.ask("sketch.open", tab=tab, feature=G)
            check(got["type"] == "claimed" and got["holder"] == holder, "B's open of G is refused: claimed by A", got)

            # B receives frames of A's drag in F
            point = (await a1.ask("sketch.state"))["sketch"]["points"]
            pid = next(p for p, uv in point.items() if abs(uv[1] - 20.0) < 1e-6 and abs(uv[0] - 30.0) < 1e-6)
            mark = len(b1.log)
            begun = await a1.ask("sketch.drag.begin", point=pid, at=[30.0, 20.0])
            check(begun["type"] == "sketch.drag.begun", "A begins a drag in F", begun)
            for i in range(1, 13):
                await a1.ws.send_json({"type": "sketch.drag.move", "document": doc, "at": [30.0 + i * 2, 20.0 + i * 2]})
                await asyncio.sleep(0.12)
            ended = await a1.ask("sketch.drag.end")
            check(ended["type"] == "sketch.changed", "A ends the drag", ended)
            await asyncio.sleep(0.5)
            frames = [m for _, m in b1.log[mark:] if m.get("type") == "watch.sketch" and m.get("feature") == F]
            moved = [m for m in frames if m["of"] == "sketch.drag.moved"]
            seen = {json.dumps(m["points"].get(pid)) for m in moved}
            check(len(moved) >= 3 and len(seen) >= 3, "B receives watch frames of A's drag with the point moving",
                  f"{len(moved)} drag frames, {len(frames)} frames, {len(seen)} positions")
            final = [m for m in frames if m["of"] == "sketch.changed"][-1]
            check(final["sketch"]["points"][pid] != [30.0, 20.0], "B's last frame holds the dragged point", final["sketch"]["points"][pid])
            check(not any(m.get("feature") == G for _, m in b1.log if m.get("type") == "watch.sketch"),
                  "B's watch of F carries nothing of G")

            # the request, and the two waits run side by side: the take-over of F, and the lapse of G
            t_req = time.monotonic()
            asked = await b1.ask("claim.request", tab=tab, feature=F)
            check(asked["type"] == "claim.asked" and asked["take_after"] == TAKE_WAIT, "B asks A for F", asked)
            told = await a1.until(lambda m: m.get("type") == "claim.requested" and m["feature"] == F, 10)
            check(told["by"]["name"] and told["take_after"] == TAKE_WAIT, "A is told B asks", told)
            await a2.close()                                    # G's holder goes away with its sketch unfinished
            t_gone = time.monotonic()

            async def lapse():
                refused = 0
                while True:
                    got = await b2.ask("sketch.open", tab=tab, feature=G)
                    if got["type"] == "sketch.opened":
                        return time.monotonic() - t_gone, refused, got
                    if got["type"] != "claimed":
                        raise Failed(f"B's open of G: {got}")
                    refused += 1
                    if time.monotonic() - t_gone > LAPSE_LIMIT + 10:
                        raise Failed(f"G's claim did not lapse within {LAPSE_LIMIT + 10}s of A's disconnect")
                    await asyncio.sleep(1.0)

            lapsing = asyncio.create_task(lapse())

            await asyncio.sleep(4)
            early = await b1.ask("claim.take", tab=tab, feature=F)
            check(early["type"] == "error" and early.get("for") == "claim.take", "a take 4 s after the request is refused", early)
            await asyncio.sleep(max(0.0, t_req + TAKE_WAIT + 0.5 - time.monotonic()))
            before = len(micro())
            taken = await b1.ask("claim.take", tab=tab, feature=F)
            check(taken["type"] == "claim.granted" and taken.get("how") == "taken" and time.monotonic() - t_req >= TAKE_WAIT,
                  f"B takes F {TAKE_WAIT} s after the request", taken)
            mvs = micro()
            check(len(mvs) == before + 1 and mvs[-1][0] == A and [o["op"] for o in mvs[-1][1]] == ["replace_feature"],
                  "the take is answered after A's sketch was committed as one Microversion by A", mvs[-1:])
            ents = mvs[-1][1][0]["feature"]["params"]["sketch"]["entities"]
            check(line_f["entities"][0] in ents, "that Microversion holds the line A drew", sorted(ents))
            lost = await a1.until(lambda m: m.get("type") == "claim.lost" and m["feature"] == F, 10)
            check(lost["reason"] == "taken" and lost["committed"] is True and lost["discarded"] is False,
                  "A is told its claim was taken and its sketch committed", lost)
            gone = await a1.ask("sketch.state")
            check(gone["type"] == "error", "A's sketch session is closed", gone)
            opened = await b1.ask("sketch.open", tab=tab, feature=F)
            check(opened["type"] == "sketch.opened" and line_f["entities"][0] in opened["sketch"]["entities"]
                  and "restored" not in opened, "B opens F and sees A's drawing", opened.get("type"))

            took, refused, g_opened = await lapsing
            check(refused >= 1, "B's open of G was refused while the claim stood", refused)
            check(took <= LAPSE_LIMIT, f"G's claim lapsed within {LAPSE_LIMIT} s of A's disconnect", f"{took:.1f}s")
            print(f"  (the claim on G lapsed {took:.1f}s after the disconnect)", flush=True)
            check(line_g in g_opened["sketch"]["entities"], "B's open of G shows what A drew (committed on the lapse)")
            last = micro()[-1]
            check(last[0] == A and line_g in last[1][0]["feature"]["params"]["sketch"]["entities"],
                  "the lapse committed A's sketch of G as A's Microversion", last[0])
            await b2.ask("sketch.cancel")

            # B draws in F, then serve is killed
            added = await b1.ask("sketch.add", shape="line", picks=[[0.0, 40.0], [30.0, 40.0]])
            check(added["type"] == "sketch.changed", "B draws a line in F", added)
            line_b = added["made"]["entities"][0]
            await asyncio.sleep(2.5)                            # drafts are written 1 s after a burst
            with psycopg.connect(svc["FS_PG_DSN"]) as conn:
                row = conn.execute("SELECT data FROM sketch_draft WHERE document = %s AND feature = %s",
                                   (uuid.UUID(doc), F)).fetchone()
            data = None if row is None else (json.loads(row[0]) if isinstance(row[0], (str, bytes)) else row[0])
            check(data is not None and line_b in data["sketch"]["entities"], "B's line is in its draft", row)
        finally:
            for s in (a1, a2, b1, b2):
                await s.close()

        serve.kill()
        check(serve.proc.poll() == -signal.SIGKILL, "serve is killed with SIGKILL mid-sketch", serve.proc.poll())
        serve.start()
        port = serve.port
        check(http_call(port, "POST", f"/documents/{doc}/open", B, {})[0] == 200, "serve restarts and B reopens the Document")
        async with await sock(B, "bob-client-after") as s:
            opened = await s.ask("sketch.open", tab=tab, feature=F)
            check(opened["type"] == "sketch.opened" and "restored" in opened, "B's reopen of F says restored", opened)
            check(line_b in opened["sketch"]["entities"] and line_f["entities"][0] in opened["sketch"]["entities"],
                  "the reopened sketch shows the edits made before the kill", sorted(opened["sketch"]["entities"]))
            check(opened["restored"]["by"]["name"] and opened["restored"]["by"]["person"] != "", "it says who drew them",
                  opened["restored"])
            await s.ask("sketch.cancel")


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
    os.makedirs(os.path.join(work, "data"))
    serve = Serve(work, svc, config)
    try:
        serve.start()
        asyncio.run(asyncio.wait_for(scenario(serve, svc), 240))
        print("SMOKE SH4 OK", flush=True)
    except (Failed, asyncio.TimeoutError):
        print("--- the end of serve's log ---", file=sys.stderr)
        print(serve.tail(), file=sys.stderr)
        raise
    finally:
        serve.stop()
        subprocess.run(["sh", services, "stop"], env=env, capture_output=True, timeout=120)


def main():
    work = tempfile.mkdtemp(prefix="sh4-")
    try:
        run(work)
    except Failed as e:
        print(f"SMOKE SH4 FAILED: {e}", file=sys.stderr)
        return 1
    except asyncio.TimeoutError:
        print("SMOKE SH4 FAILED: timed out", file=sys.stderr)
        return 1
    finally:
        shutil.rmtree(work, ignore_errors=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
