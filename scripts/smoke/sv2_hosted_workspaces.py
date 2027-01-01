"""Hosted Workspaces smoke (hosted-versions gate I2.4): `serve --hosted` over a throwaway Postgres and SeaweedFS in dev
identity mode (FREESHAPE_TEST=1: X-Dev-Person names the person), no network, two people, A and B, each on their own
sockets.

Part of the cumulative smoke gate (see s00_baseline.py for the convention). A makes a Document with a Part Studio, a
sketch and an extrude, names the Version v1 and shares it with B at edit. One check per line, ending `ok`:

* A branches alt from v1: its head is v1's Microversion;
* A makes three edits in alt; main's head Microversion and part hashes are unchanged, alt's are not;
* A opens Sketch 1 in alt: B, in main, is sent nothing about it and opens Sketch 1 there; B in alt is refused `claimed`;
* presence in each Workspace lists only its own people.

Prints `SMOKE SV2 OK` and exits 0 when every check passed; a failed check prints why (and the tail of serve's log) and
exits 1. Serve and the services are stopped on success and on failure.

    both fs_py scripts/smoke/sv2_hosted_workspaces.py
"""
import asyncio
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import threading

import aiohttp
import boto3
from botocore.config import Config

ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
sys.path.insert(0, ROOT)

from sh4_claims import TOP, Failed, Sock, check, http_call, read_ready  # noqa: E402

from freeshape.document import PartStudioDoc  # noqa: E402
from freeshape.engine import wire  # noqa: E402
from freeshape.sketch import Sketch  # noqa: E402

BUCKET = "fs-sv2"
A, B = "alice-sv2@example.test", "bob-sv2@example.test"


class WorkspaceSock(Sock):
    """A socket subscribed to one Workspace of the Document; every message it sends names that Workspace."""

    def __init__(self, session, port, who, client, doc, workspace):
        super().__init__(session, port, who, client, doc)
        self.workspace = workspace

    async def __aenter__(self):
        self.ws = await self.session.ws_connect(
            f"http://127.0.0.1:{self.port}/ws?document={self.doc}&client={self.client}&workspace={self.workspace}",
            headers={"X-Dev-Person": self.who})
        self.reader = asyncio.create_task(self._read())
        await self.until(lambda m: m.get("type") == "hello", 30)
        return self

    async def ask(self, kind, timeout=60, **fields):
        return await super().ask(kind, timeout, workspace=self.workspace, **fields)

    async def presence(self, tab):
        await self.ws.send_json({"type": "presence", "document": self.doc, "workspace": self.workspace, "tab": tab,
                                 "selection": []})

    def people(self):
        """The person ids of the latest presence message, or None before the first."""
        seen = [m for _, m in self.log if m.get("type") == "presence"]
        return {p["person"] for p in seen[-1]["people"]} if seen else None


def rectangle():
    s = Sketch()
    p = [s.add_point(0, 0), s.add_point(40, 0), s.add_point(40, 25), s.add_point(0, 25)]
    for a, b in zip(p, p[1:] + p[:1]):
        s.add_line(a, b)
    s.solve()
    return s.to_dict()


async def scenario(port):
    def ok(status, got, want=200):
        if status != want:
            raise Failed(f"expected {want}: {status} {got}")
        return got

    ids = {who: ok(*http_call(port, "GET", "/me", who))["id"] for who in (A, B)}
    doc = ok(*http_call(port, "POST", "/documents", A, {"name": "Workspaces smoke"}), want=201)["id"]
    base = f"/documents/{doc}"
    ok(*http_call(port, "POST", f"{base}/open", A, {}))
    tab = ok(*http_call(port, "POST", f"{base}/tabs", A, {"kind": "studio"}), want=201)["tab"]["id"]

    def at(workspace):
        return "" if workspace == "main" else f"?workspace={workspace}"

    def outputs(workspace):
        return wire.from_wire(ok(*http_call(port, "GET", f"{base}/tabs/{tab}/outputs{at(workspace)}", A)))

    def hashes(workspace):
        return sorted((p.id, p.hash) for p in outputs(workspace).parts)

    def edit(workspace, op, what):
        status, got = http_call(port, "POST", f"{base}/tabs/{tab}/edit{at(workspace)}", A, op)
        check(status == 200, f"A {what} in {workspace}", f"{status} {got}")

    def head(workspace):
        rows = ok(*http_call(port, "GET", f"{base}/workspaces", A))["workspaces"]
        return next(w["head"] for w in rows if w["name"] == workspace)

    def history(workspace):
        return [i["id"] for i in ok(*http_call(port, "GET", f"{base}/history?workspace={workspace}&limit=200", A))["items"]]

    def feature(ftype, name, **p):
        f = PartStudioDoc().make_feature(ftype)
        f.pop("id")                                           # the hosted session mints it
        f.update(name=name, params={**f["params"], **p})
        return f

    edit("main", {"op": "add_feature", "feature": feature("sketch", "Sketch 1", plane=TOP, sketch=rectangle())},
         "adds a sketch")
    sk = outputs("main").sketches[0]
    region = {"sketch": sk.id, **sk.regions[0]}
    if sk.region_names and sk.region_names[0]:
        region["name"] = sk.region_names[0]
    edit("main", {"op": "add_feature", "feature": feature("extrude", "Extrude 1", regions=[region], depth=10.0,
                                                          op="new")}, "extrudes it")
    extrude = next(f for f in outputs("main").features if f.type == "extrude").id
    v1 = ok(*http_call(port, "POST", f"{base}/versions", A, {"name": "v1"}), want=201)
    ok(*http_call(port, "PUT", f"{base}/shares", A, {"grants": [{"kind": "person", "email": B, "role": "edit"}]}))

    main_head, main_parts = head("main"), hashes("main")
    check(main_head == v1["microversion"] and len(main_parts) == 1, "main has one part, at v1", (main_head, main_parts))

    status, alt = http_call(port, "POST", f"{base}/workspaces", A, {"name": "alt", "from": {"version": v1["id"]}})
    check(status == 201 and alt["head"] == v1["microversion"], "A branches alt from v1", f"{status} {alt}")
    ok(*http_call(port, "POST", f"{base}/open?workspace=alt", A, {}))
    check(hashes("alt") == main_parts, "alt starts with v1's part")

    for depth in (20.0, 30.0, 40.0):
        edit("alt", {"op": "set_param", "feature": extrude, "key": "depth", "value": depth}, f"deepens to {depth:g}")
    check(head("main") == main_head, "main's head Microversion is unchanged", (main_head, head("main")))
    check(hashes("main") == main_parts, "main's part hashes are unchanged", (main_parts, hashes("main")))
    check(hashes("alt") != main_parts and head("alt") != main_head, "alt has moved on")
    check(history("alt")[3] == v1["microversion"], "alt's three edits sit on v1", history("alt")[:4])

    async with aiohttp.ClientSession() as session:
        socks = []

        async def sock(who, client, workspace):
            s = await WorkspaceSock(session, port, who, client, doc, workspace).__aenter__()
            socks.append(s)
            return s

        try:
            a = await sock(A, "alice-alt", "alt")
            b = await sock(B, "bob-main", "main")
            await a.presence(tab)
            await b.presence(tab)

            opened = await a.ask("sketch.open", tab=tab, feature=sk.id)
            check(opened["type"] == "sketch.opened", "A opens Sketch 1 in alt", opened)
            await asyncio.sleep(1.0)
            told = [m for _, m in b.log if m.get("type", "").startswith(("claim", "watch"))
                    or m.get("workspace") == "alt"]
            check(not told, "B, in main, is sent nothing about alt", told)
            opened = await b.ask("sketch.open", tab=tab, feature=sk.id)
            check(opened["type"] == "sketch.opened", "B opens Sketch 1 in main: A's claim is not reported", opened)
            await b.ask("sketch.cancel")

            check(a.people() == {ids[A]}, "presence in alt lists only A", a.people())
            check(b.people() == {ids[B]}, "presence in main lists only B", b.people())

            # the other way about: the claim and the presence are there for somebody who is in alt
            b2 = await sock(B, "bob-in-alt", "alt")
            got = await b2.ask("sketch.open", tab=tab, feature=sk.id)
            check(got["type"] == "claimed" and got["holder"]["person"] == ids[A], "B in alt is refused: claimed by A", got)
            await b2.presence(tab)
            await a.until(lambda m: m.get("type") == "presence" and len(m["people"]) == 2, 10)
            check(a.people() == {ids[A], ids[B]}, "presence in alt lists B once B is there", a.people())
            await asyncio.sleep(0.5)
            check(b.people() == {ids[B]}, "and main still lists only B", b.people())
            await a.ask("sketch.cancel")
        finally:
            for s in socks:
                await s.close()


def run(work):
    services = os.path.join(ROOT, "scripts", "hosted", "services.sh")
    env = dict(os.environ, FS_HOSTED_DIR=os.path.join(work, "services"))
    out = subprocess.run(["sh", services, "start"], capture_output=True, text=True, env=env, timeout=300)
    if out.returncode != 0:
        raise Failed(f"the hosted services did not start: {out.stderr}")
    svc = dict(kv.split("=", 1) for kv in out.stdout.strip().removeprefix("export ").split())
    log = os.path.join(work, "serve.log")
    serve = None
    try:
        boto3.client("s3", endpoint_url=svc["FS_S3_URL"], aws_access_key_id=svc["FS_S3_ACCESS_KEY"],
                     aws_secret_access_key=svc["FS_S3_SECRET_KEY"], region_name="us-east-1",
                     config=Config(s3={"addressing_style": "path"})).create_bucket(Bucket=BUCKET)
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

        def pump(out_lines=serve.stdout):                     # or serve blocks once the pipe is full
            with open(log, "w") as fh:
                for line in out_lines:
                    fh.write(line)
                    fh.flush()
        threading.Thread(target=pump, daemon=True).start()
        asyncio.run(asyncio.wait_for(scenario(port), 240))
        print("SMOKE SV2 OK", flush=True)
    except (Failed, asyncio.TimeoutError):
        if os.path.exists(log):
            with open(log, errors="replace") as fh:
                print("--- the end of serve's log ---\n" + "".join(fh.readlines()[-40:]), file=sys.stderr)
        raise
    finally:
        if serve is not None and serve.poll() is None:
            try:
                os.killpg(serve.pid, signal.SIGTERM)
                serve.wait(60)
            except Exception:                                   # noqa: BLE001
                os.killpg(serve.pid, signal.SIGKILL)
        subprocess.run(["sh", services, "stop"], env=env, capture_output=True, timeout=120)


def main():
    work = tempfile.mkdtemp(prefix="sv2-")
    try:
        run(work)
    except Failed as e:
        print(f"SMOKE SV2 FAILED: {e}", file=sys.stderr)
        return 1
    except asyncio.TimeoutError:
        print("SMOKE SV2 FAILED: timed out", file=sys.stderr)
        return 1
    finally:
        shutil.rmtree(work, ignore_errors=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
