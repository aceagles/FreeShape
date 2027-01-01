"""Hosted Merge smoke (hosted-versions gate I3.7): `serve --hosted` over a throwaway Postgres and SeaweedFS in dev
identity mode (FREESHAPE_TEST=1: X-Dev-Person names the person), no network, two people, A and B.

Part of the cumulative smoke gate (see s00_baseline.py for the convention). A makes a Part Studio with Sketch 1,
Extrude 1 (depth 10) and Extrude 2, names the Version v1 and branches alt from it. In alt: Extrude 1 to depth 20, a
Fillet on it, a deeper Extrude 2 and a new Extrude. In main: Extrude 1 to depth 15, Extrude 2 deleted and another new
Extrude. One check per line, ending `ok`:

* previewing alt into main lists one clash (Extrude 1's depth, the source's goes in), one skip (the Extrude 2 edit)
  and alt's Fillet and new Extrude among the changes (main's own new Extrude is no change to main);
* after the apply main has depth 20, the Fillet and both new Extrudes, in one Microversion with two parents;
* alt changes the Fillet's radius and merges again: the base is alt's head at the first merge, only that edit is
  replayed and nothing clashes;
* comparing v:v1 with w:main lists the Fillet and both new Extrudes added, Extrude 2 removed, Extrude 1's depth;
* on a drawing tab A and B each move their own note and A undoes: only A's note goes back.

Prints `SMOKE SV3 OK` and exits 0 when every check passed; a failed check prints why (and the tail of serve's log) and
exits 1. Serve and the services are stopped on success and on failure.

    both fs_py scripts/smoke/sv3_hosted_merge.py
"""
import json
import os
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

from sh4_claims import TOP, Failed, check, http_call, read_ready  # noqa: E402

from freeshape.document import PartStudioDoc  # noqa: E402
from freeshape.engine import wire  # noqa: E402
from freeshape.sketch import Sketch  # noqa: E402

BUCKET = "fs-sv3"
A, B = "alice-sv3@example.test", "bob-sv3@example.test"


def rectangle(x, y, w, h):
    s = Sketch()
    p = [s.add_point(x, y), s.add_point(x + w, y), s.add_point(x + w, y + h), s.add_point(x, y + h)]
    for a, b in zip(p, p[1:] + p[:1]):
        s.add_line(a, b)
    s.solve()
    return s.to_dict()


def feature(ftype, name, **p):
    f = PartStudioDoc().make_feature(ftype)
    f.pop("id")                                           # the hosted session mints it
    f.update(name=name, params={**f["params"], **p})
    return f


def scenario(port, dsn):
    def ok(method, path, body=None, who=A, want=200):
        status, got = http_call(port, method, path, who, body)
        if status != want:
            raise Failed(f"{method} {path}: expected {want}, got {status} {got}")
        return got

    def sql(query, *args):
        with psycopg.connect(dsn) as conn:
            return conn.execute(query, args).fetchall()

    ok("GET", "/me", who=B)
    doc = ok("POST", "/documents", {"name": "Merge smoke"}, want=201)["id"]
    base = f"/documents/{doc}"
    ok("POST", f"{base}/open", {})
    tab = ok("POST", f"{base}/tabs", {"kind": "studio"}, want=201)["tab"]["id"]

    def at(workspace):
        return "" if workspace == "main" else f"?workspace={workspace}"

    def outputs(workspace):
        return wire.from_wire(ok("GET", f"{base}/tabs/{tab}/outputs{at(workspace)}"))

    def edit(workspace, op, what, on=None, who=A):
        status, got = http_call(port, "POST", f"{base}/tabs/{on or tab}/edit{at(workspace)}", who, op)
        check(status == 200, f"{who.split('-')[0]} {what} in {workspace}", f"{status} {got}")

    def set_param(workspace, fid, key, value, what):
        edit(workspace, {"op": "set_param", "feature": fid, "key": key, "value": value}, what)

    def head(workspace="main"):
        return sql("SELECT head FROM workspace WHERE document = %s AND name = %s", uuid.UUID(doc), workspace)[0][0]

    def content(which, workspace="main"):
        """The data of tab `which` at the head of `workspace`."""
        tabs = sql("SELECT tabs FROM microversion WHERE id = %s", head(workspace))[0][0]
        return json.loads(sql("SELECT data FROM tab_content WHERE hash = %s", tabs[which])[0][0])

    def features(workspace="main"):
        return {f["name"]: f for f in content(tab, workspace)["features"]}

    def region(sketch_name, workspace="main"):
        fid = features(workspace)[sketch_name]["id"]
        sk = next(s for s in outputs(workspace).sketches if s.id == fid)
        out = {"sketch": sk.id, **sk.regions[0]}
        if sk.region_names and sk.region_names[0]:
            out["name"] = sk.region_names[0]
        return out

    def extrude(workspace, name, sketch_name, depth, **p):
        edit(workspace, {"op": "add_feature", "feature": feature(
            "extrude", name, regions=[region(sketch_name, workspace)], depth=depth, op="new", **p)}, f"adds {name}")

    def corner_edge(workspace, height):
        """The stored reference to Extrude 1's upright edge through the origin."""
        for part in outputs(workspace).parts:
            for index in range(1, 13):
                status, got = http_call(port, "POST", f"{base}/tabs/{tab}/refs{at(workspace)}", A,
                                        {"picks": [{"part": part.id, "kind": "edge", "index": index, "want": ["edge"]}]})
                if status != 200:
                    break
                ref = got["items"][0]["ref"]
                if all(abs(c - want) < 0.01 for c, want in zip(ref["c"], (0.0, 0.0, height / 2))):
                    return ref
        raise Failed("no upright edge of Extrude 1 at the origin")

    for name, box in (("Sketch 1", (0, 0, 40, 25)), ("Sketch 2", (60, 0, 20, 25))):
        edit("main", {"op": "add_feature", "feature": feature("sketch", name, plane=TOP, sketch=rectangle(*box))},
             f"adds {name}")
    extrude("main", "Extrude 1", "Sketch 1", 10.0)
    extrude("main", "Extrude 2", "Sketch 2", 8.0)
    ids = {n: f["id"] for n, f in features().items()}
    v1 = ok("POST", f"{base}/versions", {"name": "v1"}, want=201)
    ok("PUT", f"{base}/shares", {"grants": [{"kind": "person", "email": B, "role": "edit"}]})
    ok("POST", f"{base}/workspaces", {"name": "alt", "from": {"version": v1["id"]}}, want=201)
    ok("POST", f"{base}/open?workspace=alt", {})

    set_param("alt", ids["Extrude 1"], "depth", 20.0, "sets Extrude 1 to 20")
    edit("alt", {"op": "add_feature", "feature": feature("fillet", "Fillet 1", edges=[corner_edge("alt", 20.0)],
                                                         radius=2.0)}, "fillets Extrude 1")
    set_param("alt", ids["Extrude 2"], "depth", 12.0, "deepens Extrude 2")
    extrude("alt", "Extrude alt", "Sketch 2", 5.0, flip=True)
    set_param("main", ids["Extrude 1"], "depth", 15.0, "sets Extrude 1 to 15")
    edit("main", {"op": "delete_features", "ids": [ids["Extrude 2"]]}, "deletes Extrude 2")
    extrude("main", "Extrude main", "Sketch 1", 6.0, flip=True)
    fillet = features("alt")["Fillet 1"]["id"]

    def preview():
        return ok("POST", f"{base}/merge/preview", {"source": "alt", "target": "main"})

    def merge(plan):
        return ok("POST", f"{base}/merge", {"source": "alt", "target": "main", "plan": plan})

    got = preview()
    clashes = [(c["feature"], c["key"], c["base"], c["target"], c["source"]) for c in got["clashes"]]
    check(clashes == [(ids["Extrude 1"], ["params", "depth"], 10.0, 15.0, 20.0)],
          "one clash: Extrude 1's depth, the source's 20 over 15", got["clashes"])
    skips = [(s["feature"], s["reason"]) for s in got["skips"]]
    check(skips == [(ids["Extrude 2"], "deleted")], "one skip: the edit of the deleted Extrude 2", got["skips"])
    added = {c["feature_name"] for c in got["changes"] if c["action"] == "add"}
    check(added == {"Fillet 1", "Extrude alt"}, "alt's Fillet and new Extrude are among the changes", got["changes"])
    check(not got["claimed"] and not got["up_to_date"], "nothing blocks the merge", got)

    target_head, source_head = head(), head("alt")
    report = merge(got["plan"])
    check(report["failed"] == [], "the merge leaves no feature failed", report["failed"])
    f = features()
    check(f["Extrude 1"]["params"]["depth"] == 20.0, "main's Extrude 1 is 20 deep", f["Extrude 1"])
    check({"Fillet 1", "Extrude alt", "Extrude main"} <= set(f) and "Extrude 2" not in f,
          "main has the Fillet and both new Extrudes, and no Extrude 2", sorted(f))
    listed = {x.name for x in outputs("main").features}
    check({"Fillet 1", "Extrude alt", "Extrude main"} <= listed, "the feature list shows them", sorted(listed))
    parents = sql("SELECT parents FROM microversion WHERE id = %s", uuid.UUID(report["microversion"]))[0][0]
    check(parents == [target_head, source_head] and head() == uuid.UUID(report["microversion"]),
          "the merge Microversion has two parents", parents)

    set_param("alt", fillet, "radius", 3.0, "widens the Fillet")
    got = preview()
    check(got["base"] == str(source_head), "the common ancestor is alt's head at the first merge",
          (got["base"], source_head))
    check(got["clashes"] == [] and got["skips"] == [], "no clash and no skip", (got["clashes"], got["skips"]))
    check([(c["feature"], c["key"], c["value"]) for c in got["changes"]] == [(fillet, ["params", "radius"], 3.0)],
          "only the radius changes", got["changes"])
    report = merge(got["plan"])
    check([(x["op"], x["feature"]) for x in report["applied"]] == [("set_param", fillet)] and report["clashes"] == []
          and report["failed"] == [], "only the radius edit is replayed", report)
    check(features()["Fillet 1"]["params"]["radius"] == 3.0, "main's Fillet is 3")

    rows = ok("GET", f"{base}/compare?old=v:{v1['id']}&new=w:main")["tabs"]
    row = next(t for t in rows if t["id"] == tab)
    by_kind = {k: {x["name"]: x["lines"] for x in row["features"] if x["kind"] == k}
               for k in ("added", "removed", "changed")}
    check(set(by_kind["added"]) == {"Fillet 1", "Extrude alt", "Extrude main"},
          "compare lists the Fillet and both new Extrudes added", by_kind)
    check(set(by_kind["removed"]) == {"Extrude 2"}, "compare lists Extrude 2 removed", by_kind)
    depth = by_kind["changed"].get("Extrude 1", [])
    check(any("depth" in line.lower() and "20" in line for line in depth),
          "compare lists Extrude 1's depth changed", by_kind)

    drawing = ok("POST", f"{base}/tabs", {"kind": "drawing"}, want=201)["tab"]["id"]
    edit("main", {"op": "set_source", "source": {"kind": "studio", "tab": tab, "part": "*", "studio_name": "Part Studio"}},
         "sources the drawing", on=drawing)
    for text, x in (("A note", 40.0), ("B note", 120.0)):
        edit("main", {"op": "add_note", "text": text, "pos": [x, 40.0]}, f"adds {text}", on=drawing)

    def notes():
        return {a["text"]: a for a in content(drawing)["annots"]}

    before = {t: a["pos"] for t, a in notes().items()}
    edit("main", {"op": "move_item", "item": notes()["A note"]["id"], "delta": [10.0, 5.0]}, "moves A's note", on=drawing)
    edit("main", {"op": "move_item", "item": notes()["B note"]["id"], "delta": [0.0, 20.0]}, "moves B's note",
         on=drawing, who=B)
    moved = {t: a["pos"] for t, a in notes().items()}
    check(moved["A note"] != before["A note"] and moved["B note"] != before["B note"], "both notes moved", moved)
    edit("main", {"op": "undo"}, "undoes", on=drawing)
    after = {t: a["pos"] for t, a in notes().items()}
    check(after == {"A note": before["A note"], "B note": moved["B note"]}, "only A's note goes back",
          (before, moved, after))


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
        scenario(port, svc["FS_PG_DSN"])
        print("SMOKE SV3 OK", flush=True)
    except Failed:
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
    work = tempfile.mkdtemp(prefix="sv3-")
    try:
        run(work)
    except Failed as e:
        print(f"SMOKE SV3 FAILED: {e}", file=sys.stderr)
        return 1
    finally:
        shutil.rmtree(work, ignore_errors=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
