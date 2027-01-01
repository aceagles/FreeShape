"""Hosted links smoke (hosted-versions gate I4.5): `serve --hosted` over a throwaway Postgres and SeaweedFS in dev
identity mode (FREESHAPE_TEST=1: X-Dev-Person names the person), no network, two people: A, and C who may edit D2 and has
no grant on D1.

Part of the cumulative smoke gate (see s00_baseline.py for the convention). A makes D1 with a sketch and an extrude,
names the Version v1, and derives its part into D2. One check per line, ending `ok`:

* D2's part has the volume of D1's part at v1;
* D1 deepens the part and names v2: D2's link-updates offers v2;
* C cannot create a link to D1 or update the one there (403 each, nothing changed) and still sees D2's pinned geometry;
* A's Update makes D2's part match v2.

Prints `SMOKE SV4 OK` and exits 0 when every check passed; a failed check prints why (and the tail of serve's log) and
exits 1. Serve and the services are stopped on success and on failure.

    both fs_py scripts/smoke/sv4_hosted_links.py
"""
import json
import os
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

from sh4_claims import TOP, Failed, check, http_call, read_ready  # noqa: E402

from freeshape import kernel as K  # noqa: E402
from freeshape.document import PartStudioDoc  # noqa: E402
from freeshape.engine import wire  # noqa: E402
from freeshape.sketch import Sketch  # noqa: E402

BUCKET = "fs-sv4"
A, C = "alice-sv4@example.test", "carol-sv4@example.test"


def rectangle():
    s = Sketch()
    p = [s.add_point(0, 0), s.add_point(40, 0), s.add_point(40, 25), s.add_point(0, 25)]
    for a, b in zip(p, p[1:] + p[:1]):
        s.add_line(a, b)
    s.solve()
    return s.to_dict()


def same(a, b):
    return len(a) == len(b) and all(abs(x - y) <= 1e-9 * abs(y) for x, y in zip(a, b))


def scenario(port):
    def ok(who, method, path, body=None, want=200):
        status, got = http_call(port, method, path, who, body)
        if status != want:
            raise Failed(f"{method} {path}: expected {want}: {status} {got}")
        return got

    def document(name):
        doc = ok(A, "POST", "/documents", {"name": name}, 201)["id"]
        ok(A, "POST", f"/documents/{doc}/open", {})
        return doc, ok(A, "POST", f"/documents/{doc}/tabs", {"kind": "studio"}, 201)["tab"]["id"]

    def outputs(doc, tab, who=A):
        return wire.from_wire(ok(who, "GET", f"/documents/{doc}/tabs/{tab}/outputs"))

    def volumes(doc, tab, who=A):
        return [K.volume(K.shape_from_brep(p.brep)) for p in outputs(doc, tab, who).parts]

    def edit(doc, tab, op, what):
        status, got = http_call(port, "POST", f"/documents/{doc}/tabs/{tab}/edit", A, op)
        check(status == 200, f"A {what}", f"{status} {got}")

    def feature(ftype, name, **p):
        f = PartStudioDoc().make_feature(ftype)
        f.pop("id")                                           # the hosted session mints it
        f.update(name=name, params={**f["params"], **p})
        return f

    def version(name):
        ok(A, "POST", f"/documents/{d1}/versions", {"name": name}, 201)

    d1, t1 = document("Links source")
    edit(d1, t1, {"op": "add_feature", "feature": feature("sketch", "Sketch 1", plane=TOP, sketch=rectangle())},
         "adds a sketch to D1")
    sk = outputs(d1, t1).sketches[0]
    region = {"sketch": sk.id, **sk.regions[0]}
    if sk.region_names and sk.region_names[0]:
        region["name"] = sk.region_names[0]
    edit(d1, t1, {"op": "add_feature", "feature": feature("extrude", "Extrude 1", regions=[region], depth=10.0,
                                                          op="new")}, "extrudes it")
    extrude = next(f for f in outputs(d1, t1).features if f.type == "extrude").id
    (part,) = outputs(d1, t1).parts
    at_v1 = volumes(d1, t1)
    version("v1")

    d2, t2 = document("Links user")
    ok(A, "PUT", f"/documents/{d2}/shares", {"grants": [{"kind": "person", "email": C, "role": "edit"}]})
    source = {"kind": "studio", "tab": t1, "part": None, "studio_name": "Part Studio 1", "document": d1,
              "version": "v1"}
    derived = {"op": "add_feature", "feature": feature("derived", "Derived 1", source=source, parts=[part.id])}
    edit(d2, t2, derived, "derives D1's part at v1 into D2")
    check(same(volumes(d2, t2), at_v1), "D2's part has the volume of D1's at v1", (volumes(d2, t2), at_v1))

    edit(d1, t1, {"op": "set_param", "feature": extrude, "key": "depth", "value": 30.0}, "deepens D1's part")
    at_v2 = volumes(d1, t1)
    check(not same(at_v2, at_v1), "D1's part has changed", (at_v1, at_v2))
    version("v2")
    check(same(volumes(d2, t2), at_v1), "D2 stays pinned to v1", volumes(d2, t2))

    links = f"/documents/{d2}/link-updates"

    def entry(who=A):
        (got,) = ok(who, "GET", links)["links"]
        return got

    got = entry()
    check((got["pinned"], got["latest"], got["update_available"], got["error"]) == ("v1", "v2", True, None),
          "link-updates offers v2", got)

    def history():
        return [i["id"] for i in ok(A, "GET", f"/documents/{d2}/history?limit=200")["items"]]

    before = history()
    for what, path, body in (("create a link to D1", f"/documents/{d2}/tabs/{t2}/edit", derived),
                             ("update the link", links, {"document": d1})):
        status, got = http_call(port, "POST", path, C, body)
        check(status == 403 and "Links source" not in json.dumps(got), f"C may not {what}: 403", f"{status} {got}")
    check(history() == before and entry()["pinned"] == "v1", "C's refusals changed nothing", entry())
    got = entry(C)
    check(got["name"] is None and got["latest"] is None and got["error"], "C is not told D1's name or Versions", got)
    check(same(volumes(d2, t2, C), at_v1), "C still sees D2's pinned geometry", volumes(d2, t2, C))

    made = ok(A, "POST", links, {"document": d1})
    check(made["updated"] == 1, "A's Update moves the one source", made)
    check(same(volumes(d2, t2), at_v2), "D2's part matches D1's at v2", (volumes(d2, t2), at_v2))
    check(same(volumes(d2, t2, C), at_v2), "and C sees it", volumes(d2, t2, C))
    check(entry()["update_available"] is False, "no update is offered any more", entry())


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
        scenario(port)
        print("SMOKE SV4 OK", flush=True)
    except Exception:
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
    work = tempfile.mkdtemp(prefix="sv4-")
    try:
        run(work)
    except Failed as e:
        print(f"SMOKE SV4 FAILED: {e}", file=sys.stderr)
        return 1
    finally:
        shutil.rmtree(work, ignore_errors=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
