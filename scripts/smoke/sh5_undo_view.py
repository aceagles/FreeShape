"""Hosted per-person undo and view smoke (slice S5, gate I5.10): `serve --hosted` over a throwaway Postgres and
SeaweedFS in dev identity mode (FREESHAPE_TEST=1: X-Dev-Person names the person), no network.

Part of the cumulative smoke gate (see s00_baseline.py for the convention). A makes a Document and shares it with B at
edit; a Part Studio holds a sketch, an extrude, a variable and a fillet. One check per line, ending `ok`:

* A edits the depth, B adds a fillet, A's undo restores the depth and B's fillet stays;
* A and B edit different params of one extrude, A undoes, and B's value survives;
* A rolled back to feature 3 sees a model of three features; A hiding a part and rolling back make no Microversion and
  leave B's outputs (decoded parts and flags) and B's rollback as they were;
* A, still rolled back to 3, adds a feature: it lands at index 3, A's bar moves past it, and B's feature list holds it
  at index 3 too;
* a stale undo (B changed A's value since) reports `skipped`, with B's name, and changes nothing.

Prints `SMOKE SH5 OK` and exits 0 when every check passed; a failed check prints why and exits 1. Serve and the
services are stopped on success and on failure.

    both fs_py scripts/smoke/sh5_undo_view.py
"""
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

import boto3
import psycopg
from botocore.config import Config

ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
sys.path.insert(0, ROOT)

from freeshape.document import PartStudioDoc  # noqa: E402
from freeshape.engine import wire  # noqa: E402
from freeshape.hosted import db  # noqa: E402
from freeshape.hosted.blobs import ObjectBlobStore  # noqa: E402
from freeshape.hosted.store_pg import PostgresStore  # noqa: E402
from freeshape.sketch import Sketch  # noqa: E402

BUCKET = "fs-sh5"
READY = "FREESHAPE_SERVE_READY"
A, B = "alice-sh5@example.test", "bob-sh5@example.test"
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
        blobs = ObjectBlobStore(svc["FS_S3_URL"], BUCKET, svc["FS_S3_ACCESS_KEY"], svc["FS_S3_SECRET_KEY"])

        def n_microversions():
            with psycopg.connect(svc["FS_PG_DSN"]) as conn:
                return conn.execute("SELECT count(*) FROM microversion WHERE document = %s",
                                    (uuid.UUID(doc),)).fetchone()[0]

        def edit(who, op, expect=200):
            status, got = jcall(port, who, "POST", f"/documents/{doc}/tabs/{tab}/edit", op)
            check(status == expect, f"{who.split('-')[0]}: {op['op']} {op.get('key', '')} answers {expect}",
                  f"{status} {got}")
            return got

        def outputs(who):
            status, raw = call(port, who, "GET", f"/documents/{doc}/tabs/{tab}/outputs")
            check(status == 200, f"GET outputs as {who.split('-')[0]}", status)
            return wire.from_wire(raw)

        def params(_who, fid):
            """The shared params of a feature, read from the stored tab (the outputs do not carry them)."""
            store = PostgresStore(functools.partial(db.connect, svc["FS_PG_DSN"]), blobs, uuid.UUID(doc))
            try:
                feats = json.loads(store.read_tab(tab))["features"]
            finally:
                store.close()
            return next(f for f in feats if f["id"] == fid)["params"]

        def feature(ftype, name, **p):
            f = PartStudioDoc().make_feature(ftype)
            f.pop("id")                                        # the hosted session mints it
            f.update(name=name, params={**f["params"], **p})
            return f

        def view(o):
            """What a person sees of the model, decoded: parts (id, hash, hidden), features (id, hidden), rollback."""
            return ([(p.id, p.hash, p.hidden) for p in o.parts], [(f.id, f.hidden) for f in o.features], o.rollback)

        status, made = jcall(port, A, "POST", "/documents", {"name": "Undo and view"})
        check(status == 201, "A makes a Document", f"{status} {made}")
        doc = made["id"]
        check(jcall(port, A, "POST", f"/documents/{doc}/open", {})[0] == 200, "A opens it")
        status, got = jcall(port, A, "PUT", f"/documents/{doc}/shares",
                            {"grants": [{"kind": "person", "email": B, "role": "edit"}]})
        check(status == 200, "A shares it with B at edit", f"{status} {got}")
        status, added = jcall(port, A, "POST", f"/documents/{doc}/tabs", {"kind": "studio"})
        check(status == 201, "A adds a Part Studio", f"{status} {added}")
        tab = added["tab"]["id"]

        # the model: sketch, extrude, variable, then (below) a fillet; built by B so A's undo stack starts empty
        edit(B, {"op": "add_feature", "feature": feature("sketch", "Sketch 1", plane=TOP, sketch=rectangle())})
        sk = wire.from_wire(call(port, B, "GET", f"/documents/{doc}/tabs/{tab}/outputs")[1]).sketches[0]
        ref = {"sketch": sk.id, **sk.regions[0]}
        if sk.region_names and sk.region_names[0]:
            ref["name"] = sk.region_names[0]
        edit(B, {"op": "add_feature", "feature": feature("extrude", "Extrude 1", regions=[ref], depth=10.0, op="new")})
        edit(B, {"op": "add_feature", "feature": {"type": "variable", "name": "#w = 1", "suppressed": False,
                                                  "params": {"name": "w", "expr": "1"}}})
        o = outputs(A)
        ext = next(f for f in o.features if f.type == "extrude")
        check(ext.error is None and len(o.parts) == 1 and len(o.features) == 3, "the model builds: 3 features, 1 part",
              [(f.type, f.error) for f in o.features])
        e = ext.id

        # case 1: A edits depth, B adds a fillet, A undoes
        edit(A, {"op": "set_param", "feature": e, "key": "depth", "value": 25.0})
        edit(B, {"op": "add_feature", "feature": {"type": "fillet", "name": "Fillet 1", "suppressed": False,
                                                  "params": {"edges": [], "radius": 2.0}}})
        got = edit(A, {"op": "undo"})
        check(got["type"] == "undone" and got["skipped"] == [] and got["applied"][0]["key"] == "depth",
              "A's undo applies the depth and skips nothing", got)
        o = outputs(A)
        check(params(A, e)["depth"] == 10.0, "A's undo restored the depth", params(A, e))
        check([f.type for f in o.features] == ["sketch", "extrude", "variable", "fillet"],
              "B's fillet is still there after A's undo", [f.type for f in o.features])

        # case 2: different params of one feature
        edit(A, {"op": "set_param", "feature": e, "key": "depth", "value": 25.0})
        edit(B, {"op": "set_param", "feature": e, "key": "depth2", "value": 12.0})
        got = edit(A, {"op": "undo"})
        check(got["skipped"] == [] and got["applied"][0]["key"] == "depth", "A undoes the depth only", got)
        p = params(A, e)
        check(p["depth"] == 10.0 and p["depth2"] == 12.0, "A's undo restored depth; B's depth2 survived", p)
        edit(B, {"op": "undo"})                                   # B's own undo takes B's depth2 back
        check(params(A, e).get("depth2") != 12.0, "B's own undo reverts B's depth2", params(A, e))

        # A rolls back to 3 and hides the part: B's view is whole
        before = n_microversions()
        b_view = view(outputs(B))
        check(b_view[2] == 4, "B's bar is at the end (4)", b_view[2])
        pid = outputs(A).parts[0].id
        edit(A, {"op": "set_rollback", "index": 3})
        edit(A, {"op": "set_part_override", "part": pid, "hidden": True})
        edit(A, {"op": "set_features_hidden", "ids": [outputs(A).features[0].id], "value": True})
        a = outputs(A)
        check(a.rollback == 3 and a.parts[0].hidden is True, "A reads at bar 3 with the part hidden",
              (a.rollback, [p.hidden for p in a.parts]))
        check(n_microversions() == before, "rolling back and hiding make no Microversion")
        check(view(outputs(B)) == b_view, "B's outputs (parts, hashes, flags, bar) are unchanged by A's view")
        status, mesh = jcall(port, B, "GET", f"/documents/{doc}/tabs/{tab}/mesh.json")
        check(status == 200 and all(m["hidden"] is False for m in mesh["meshes"]), "B's meshes are not hidden")

        # A, at 3, adds a feature: it lands at index 3
        added = {"op": "add_feature", "feature": {"type": "variable", "name": "#z = 2", "suppressed": False,
                                                  "params": {"name": "z", "expr": "2"}}}
        edit(A, added)
        a, b = outputs(A), outputs(B)
        check(a.features[3].name == "#z = 2" and len(a.features) == 5, "A's new feature lands at index 3",
              [f.name for f in a.features])
        check(a.features[3].error is None and a.rollback == 4, "it built against A's model and A's bar moved past it",
              (a.features[3].error, a.rollback))
        check([f.id for f in b.features] == [f.id for f in a.features] and b.rollback == 5,
              "B has the same list, its bar at the end", b.rollback)
        check([(p.id, p.hash) for p in b.parts] == [(p.id, p.hash) for p in outputs(B).parts] and
              all(p.hidden is False for p in b.parts), "B's parts are still whole")

        # a stale undo: A's last edit is the new feature; B can't clash with a feature add, so use params
        edit(A, {"op": "set_rollback", "index": None})
        edit(A, {"op": "set_param", "feature": e, "key": "depth", "value": 20.0})
        edit(B, {"op": "set_param", "feature": e, "key": "depth", "value": 30.0})
        n = n_microversions()
        got = edit(A, {"op": "undo"})
        check(got["applied"] == [] and len(got["skipped"]) == 1 and got["skipped"][0]["reason"] == "changed"
              and got["skipped"][0]["key"] == "depth" and got["skipped"][0]["by"] == B.split("@")[0],
              "a stale undo reports skipped, naming B", got["skipped"])
        check(params(A, e)["depth"] == 30.0, "B's depth stays", params(A, e))
        check(n_microversions() == n + 1, "the skipped undo is recorded once")

        print("SMOKE SH5 OK", flush=True)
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
    work = tempfile.mkdtemp(prefix="sh5-")
    try:
        run(work)
    except Failed as e:
        print(f"SMOKE SH5 FAILED: {e}", file=sys.stderr)
        return 1
    finally:
        shutil.rmtree(work, ignore_errors=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
