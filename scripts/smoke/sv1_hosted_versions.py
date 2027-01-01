"""Hosted Versions and history smoke (hosted-versions gate I1.5): `serve --hosted` over a throwaway Postgres and
SeaweedFS in dev identity mode (FREESHAPE_TEST=1: X-Dev-Person names the person), no network.

Part of the cumulative smoke gate (see s00_baseline.py for the convention). A makes a Document with a Part Studio, makes
two edits, names the Version v1 and makes two more. One check per line, ending `ok`:

* GET /versions lists v1, by A;
* open?at=v:<v1> gives the part hashes v1 had when it was made, and an edit there is 409 read_only;
* B, given edit, makes one edit; the history names A and B against their own edits;
* restoring to v1 gives v1's part hashes; the history grows by one and every earlier item is still listed.

Prints `SMOKE SV1 OK` and exits 0 when every check passed; a failed check prints why and exits 1. Serve and the
services are stopped on success and on failure.

    both fs_py scripts/smoke/sv1_hosted_versions.py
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

import boto3
from botocore.config import Config

ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
sys.path.insert(0, ROOT)

from freeshape.document import PartStudioDoc  # noqa: E402
from freeshape.engine import wire  # noqa: E402
from freeshape.sketch import Sketch  # noqa: E402

BUCKET = "fs-sv1"
READY = "FREESHAPE_SERVE_READY"
A, B = "alice-sv1@example.test", "bob-sv1@example.test"
TOP = {"kind": "std", "name": "Top"}


class Failed(Exception):
    pass


def check(cond, what, detail=""):
    if not cond:
        raise Failed(f"{what}: {detail}")
    print(f"{what}: ok", flush=True)


def read_ready(proc, timeout=180):
    got = queue.Queue()
    threading.Thread(target=lambda: got.put(proc.stdout.readline()), daemon=True).start()
    try:
        line = got.get(timeout=timeout)
    except queue.Empty:
        raise Failed("serve did not print its ready line") from None
    if not line.startswith(READY):
        raise Failed(f"serve did not start: {line!r} {proc.poll()}")
    return int(line.split()[1].split("=")[1])


def call(port, who, method, path, body=None):
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=180)
    try:
        h = {"X-Dev-Person": who}
        if body is not None:
            h["Content-Type"] = "application/json"
        c.request(method, path, body=None if body is None else json.dumps(body), headers=h)
        r = c.getresponse()
        return r.status, r.read()
    finally:
        c.close()


def jcall(port, who, method, path, body=None):
    status, raw = call(port, who, method, path, body)
    try:
        return status, json.loads(raw) if raw else None
    except ValueError:
        return status, raw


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
    os.makedirs(os.path.join(work, "data"))
    senv = dict(os.environ, PYTHONPATH=ROOT + os.pathsep + os.environ.get("PYTHONPATH", ""),
                QT_QPA_PLATFORM="offscreen", PYTHONDONTWRITEBYTECODE="1", FREESHAPE_TEST="1",
                FS_S3_KEY=svc["FS_S3_ACCESS_KEY"], FS_S3_SECRET=svc["FS_S3_SECRET_KEY"])
    serve = None
    try:
        serve = subprocess.Popen([sys.executable, "-m", "freeshape", "serve", "--hosted", "--db", svc["FS_PG_DSN"],
                                  "--blobs", f"{svc['FS_S3_URL']}/{BUCKET}", "--hosted-config", config,
                                  "--data-dir", os.path.join(work, "data"), "--port", "0"],
                                 stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, cwd=work, env=senv,
                                 start_new_session=True)
        port = read_ready(serve)

        def outputs(who, query=""):
            status, raw = call(port, who, "GET", f"/documents/{doc}/tabs/{tab}/outputs{query}")
            check(status == 200, f"GET outputs{' of the past state' if query else ''} as {who.split('-')[0]}", status)
            return wire.from_wire(raw)

        def hashes(who, query=""):
            return sorted((p.id, p.hash) for p in outputs(who, query).parts)

        def history():
            status, page = jcall(port, A, "GET", f"/documents/{doc}/history?limit=200")
            if status != 200 or page["next"] is not None:
                raise Failed(f"history: {status} {page}")
            return page["items"]

        made_by = {}                                              # Microversion id -> who made the edit

        def edit(who, op, what):
            status, got = jcall(port, who, "POST", f"/documents/{doc}/tabs/{tab}/edit", op)
            check(status == 200, f"{who.split('-')[0]} {what}", f"{status} {got}")
            made_by[history()[0]["id"]] = who

        def feature(ftype, name, **p):
            f = PartStudioDoc().make_feature(ftype)
            f.pop("id")                                           # the hosted session mints it
            f.update(name=name, params={**f["params"], **p})
            return f

        names = {}
        for who in (A, B):
            status, me = jcall(port, who, "GET", "/me")
            check(status == 200, f"{who.split('-')[0]} is known", f"{status} {me}")
            names[who] = me["name"]

        status, made = jcall(port, A, "POST", "/documents", {"name": "Versions"})
        check(status == 201, "A makes a Document", f"{status} {made}")
        doc = made["id"]
        check(jcall(port, A, "POST", f"/documents/{doc}/open", {})[0] == 200, "A opens it")
        status, added = jcall(port, A, "POST", f"/documents/{doc}/tabs", {"kind": "studio"})
        check(status == 201, "A adds a Part Studio", f"{status} {added}")
        tab = added["tab"]["id"]

        edit(A, {"op": "add_feature", "feature": feature("sketch", "Sketch 1", plane=TOP, sketch=rectangle())},
             "adds a sketch")
        sk = outputs(A).sketches[0]
        ref = {"sketch": sk.id, **sk.regions[0]}
        if sk.region_names and sk.region_names[0]:
            ref["name"] = sk.region_names[0]
        edit(A, {"op": "add_feature", "feature": feature("extrude", "Extrude 1", regions=[ref], depth=10.0, op="new")},
             "extrudes it")
        ext = next(f for f in outputs(A).features if f.type == "extrude").id
        at_v1 = hashes(A)
        check(len(at_v1) == 1, "the model has one part", at_v1)

        status, v1 = jcall(port, A, "POST", f"/documents/{doc}/versions", {"name": "v1", "note": "first cut"})
        check(status == 201, "A names the Version v1", f"{status} {v1}")

        edit(A, {"op": "set_param", "feature": ext, "key": "depth", "value": 20.0}, "deepens it to 20")
        edit(A, {"op": "set_param", "feature": ext, "key": "depth", "value": 30.0}, "deepens it to 30")
        check(hashes(A) != at_v1, "the part differs from v1's")

        status, listed = jcall(port, A, "GET", f"/documents/{doc}/versions")
        check(status == 200 and [(v["name"], v["person"], v["microversion"]) for v in listed["versions"]]
              == [("v1", names[A], v1["microversion"])], "GET /versions lists v1", f"{status} {listed}")

        status, past = jcall(port, A, "POST", f"/documents/{doc}/open?at=v:{v1['id']}", {})
        check(status == 200 and past["at"] == v1["microversion"] and past["workspace"] == f"@{v1['microversion']}",
              "A opens the Document at v1", f"{status} {past}")
        at = f"?workspace=@{v1['microversion']}"
        check(hashes(A, at) == at_v1, "the part hashes at v1 are those at v1's creation")
        before = history()
        status, got = jcall(port, A, "POST", f"/documents/{doc}/tabs/{tab}/edit{at}",
                            {"op": "set_param", "feature": ext, "key": "depth", "value": 5.0})
        check(status == 409 and got["error"] == "read_only", "an edit there returns 409 read_only", f"{status} {got}")
        check(history() == before, "and changes nothing")

        status, got = jcall(port, A, "PUT", f"/documents/{doc}/shares",
                            {"grants": [{"kind": "person", "email": B, "role": "edit"}]})
        check(status == 200, "A shares it with B at edit", f"{status} {got}")
        edit(B, {"op": "set_param", "feature": ext, "key": "depth", "value": 40.0}, "deepens it to 40")

        earlier = history()
        check(all(i["person"] for i in earlier), "every history item says who", [i["summary"] for i in earlier if not i["person"]])
        by = {i["id"]: i["person"] for i in earlier}
        check(len(made_by) == 5 and all(by.get(mv) == names[who] for mv, who in made_by.items()),
              "the history names A and B against their own edits", [(i["person"], i["summary"]) for i in earlier])

        status, got = jcall(port, A, "POST", f"/documents/{doc}/restore",
                            {"workspace": "main", "microversion": v1["microversion"]})
        check(status == 200 and "microversion" in got, "A restores to v1", f"{status} {got}")
        check(hashes(A) == at_v1, "restore gives v1's part hashes")
        after = history()
        check(len(after) == len(earlier) + 1, "the history grows by one", (len(earlier), len(after)))
        check(after[1:] == earlier, "every earlier item is still listed")
        check((after[0]["id"], after[0]["kind"], after[0]["person"]) == (got["microversion"], "restore", names[A]),
              "the new item is A's restore", after[0])

        print("SMOKE SV1 OK", flush=True)
    finally:
        if serve is not None and serve.poll() is None:
            try:
                os.killpg(serve.pid, signal.SIGTERM)
                serve.wait(60)
            except Exception:                                   # noqa: BLE001
                os.killpg(serve.pid, signal.SIGKILL)
        if serve is not None and serve.stdout:
            serve.stdout.close()
        subprocess.run(["sh", services, "stop"], env=env, capture_output=True, timeout=120)


def main():
    work = tempfile.mkdtemp(prefix="sv1-")
    try:
        run(work)
    except Failed as e:
        print(f"SMOKE SV1 FAILED: {e}", file=sys.stderr)
        return 1
    finally:
        shutil.rmtree(work, ignore_errors=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
