"""Hosted import smoke (slice S6, gate I6.7): `hosted import` and the archive routes over a throwaway Postgres and
SeaweedFS, no network.

Part of the cumulative smoke gate (see s00_baseline.py for the convention). The script copies the bracket example into
a git folder with a tag (v1) and a branch (b), makes a second Document deriving the bracket at v1, registers both in a
temporary registry and runs `python -m freeshape hosted import --registry`. It then starts `freeshape serve --hosted`
with dev identity (X-Dev-Person) and checks, one per line ending `ok`:

* the command exits 0 and prints `imported` for the bracket first, then the deriving Document;
* the hosted bracket has the Version v1 and the Workspaces main and b (read from the database: no route lists them);
* each Workspace head's part hashes (decoded outputs) equal those of the folder at that branch;
* the deriving Document's link names the hosted bracket and it rebuilds in hosted mode: no feature error, one part,
  the volume of the bracket at v1;
* GET /documents/<id>/archive gives an archive whose tab files are byte-equal to the folder's committed files;
* B uploads that archive: 201, the new Document is owned by B, A cannot open it, and its part hashes equal the original's.

Prints `SMOKE SH6 OK` and exits 0 when every check passed; a failed check prints why and exits 1. Serve and the
services are stopped on success and on failure.

    both fs_py scripts/smoke/sh6_import.py
"""
import http.client
import io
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
import zipfile

import boto3
import psycopg
from botocore.config import Config

ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
sys.path.insert(0, ROOT)

from freeshape import doc_folder as DF  # noqa: E402
from freeshape import doc_registry as R  # noqa: E402
from freeshape import gitstore as G  # noqa: E402
from freeshape import kernel as K  # noqa: E402
from freeshape.engine import process as P  # noqa: E402
from freeshape.engine import wire  # noqa: E402
from freeshape.session import DocumentSession  # noqa: E402

BUCKET = "fs-sh6"
READY = "FREESHAPE_SERVE_READY"
A, B = "alice-sh6@example.test", "bob-sh6@example.test"
BRACKET = os.path.join(ROOT, "examples", "documents", "bracket")
TAB, FILE = "T1", "bracket.fshape"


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


def call(port, method, path, who, body=None, ctype=None):
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=300)
    try:
        h = {"X-Dev-Person": who}
        if ctype:
            h["Content-Type"] = ctype
        c.request(method, path, body=body, headers=h)
        r = c.getresponse()
        return r.status, r.read()
    finally:
        c.close()


def jcall(port, method, path, who):
    status, raw = call(port, method, path, who)
    return status, (json.loads(raw) if raw else None)


def set_depth(folder, depth):
    path = os.path.join(folder, FILE)
    with open(path) as fh:
        data = json.load(fh)
    next(f for f in data["features"] if f["id"] == "F2")["params"]["depth"] = depth
    with open(path, "w") as fh:
        json.dump(data, fh, indent=1)


def make_folders(work):
    """The bracket (v1 tagged on c1, main at c3 with depth 13, branch b at c2 with depth 20) and a Document deriving
    it at v1, both in a registry. Returns (bracket folder, bracket id, registry path, {name: commit})."""
    bracket = os.path.join(work, "Bracket")
    shutil.copytree(BRACKET, bracket)
    G.init_repo(bracket)
    c1 = G.commit_all(bracket, "the bracket")
    G.tag(bracket, "v1", "first")
    G.create_branch(bracket, "b", c1)
    set_depth(bracket, 13)
    c3 = G.commit_all(bracket, "main: extrude to 13")
    G.switch_branch(bracket, "b")
    set_depth(bracket, 20)
    c2 = G.commit_all(bracket, "b: extrude to 20")
    G.switch_branch(bracket, "main")
    with open(os.path.join(bracket, "document.json")) as fh:
        bracket_id = json.load(fh)["id"]
    reg_path = os.path.join(work, "documents.json")
    reg = R.DocRegistry(reg_path)
    reg.register_created(bracket_id, bracket)
    proj = DF.FolderDocument.create(os.path.join(work, "Project"), name="Project", registry=reg)
    use = proj.add_tab("studio", "Use")
    pid = folder_outputs(work, bracket, c1).parts[0].id
    f = use.doc.make_feature("derived")
    f["params"].update(source={"kind": "studio", "tab": TAB, "part": pid, "studio_name": "bracket",
                               "document": bracket_id, "version": "v1"}, parts=[pid], sketches=[], connectors=[])
    use.doc.add_feature(f)
    proj.save()
    G.commit_all(proj.path, "derive the bracket")
    reg.register_created(proj.id, proj.path)
    return bracket, bracket_id, reg_path, {"c1": c1, "c2": c2, "c3": c3}


_AT = {}


def folder_outputs(work, folder, commit):
    """The outputs of a session on a scratch copy of `folder`'s files at `commit`."""
    dest = os.path.join(work, f"at-{commit[:10]}")
    if commit in _AT:
        return _AT[commit]
    os.makedirs(dest)
    G.read_tree(folder, commit, dest)
    for name in os.listdir(dest):
        os.chmod(os.path.join(dest, name), 0o644)
    s = DocumentSession(dest)
    try:
        _AT[commit] = s.outputs(TAB)
        return _AT[commit]
    finally:
        s.close()


def volume(part):
    return K.volume(K.shape_from_brep(part.brep))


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
    blobs = f"{svc['FS_S3_URL']}/{BUCKET}"
    serve = None
    try:
        bracket, bracket_id, reg_path, commits = make_folders(work)
        senv = dict(os.environ, PYTHONPATH=ROOT + os.pathsep + os.environ.get("PYTHONPATH", ""),
                    QT_QPA_PLATFORM="offscreen", PYTHONDONTWRITEBYTECODE="1", FREESHAPE_TEST="1",
                    FS_S3_KEY=svc["FS_S3_ACCESS_KEY"], FS_S3_SECRET=svc["FS_S3_SECRET_KEY"])

        # the command
        done = subprocess.run([sys.executable, "-m", "freeshape", "hosted", "import", "--registry", reg_path,
                               "--owner", A, "--db", svc["FS_PG_DSN"], "--blobs", blobs],
                              capture_output=True, text=True, env=senv, cwd=work, timeout=600)
        lines = [l for l in done.stdout.splitlines() if l.startswith("imported ")]
        check(done.returncode == 0 and len(lines) == 2, "hosted import exits 0 with two imported lines",
              f"{done.returncode} {done.stdout} {done.stderr}")
        check(lines[0].startswith("imported Bracket ") and lines[1].startswith("imported Project "),
              "the bracket is imported before the Document deriving it", lines)
        ids = {l.split()[1]: l.split("id=")[1].split()[0] for l in lines}
        hb, hp = ids["Bracket"], ids["Project"]
        check(hb != bracket_id, "the hosted bracket has a new id", hb)

        def sql(query, args=()):
            with psycopg.connect(svc["FS_PG_DSN"]) as conn:
                return conn.execute(query, args).fetchall()

        check([r[0] for r in sql("SELECT name FROM version WHERE document = %s", (uuid.UUID(hb),))] == ["v1"],
              "the bracket has the Version v1")
        check(sorted(r[0] for r in sql("SELECT name FROM workspace WHERE document = %s", (uuid.UUID(hb),))) == ["b", "main"],
              "the bracket has the Workspaces main and b")

        serve = subprocess.Popen([sys.executable, "-m", "freeshape", "serve", "--hosted", "--db", svc["FS_PG_DSN"],
                                  "--blobs", blobs, "--hosted-config", write_config(work),
                                  "--data-dir", os.path.join(work, "data"), "--port", "0"],
                                 stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, cwd=work, env=senv,
                                 start_new_session=True)
        port = read_ready(serve)

        def hosted_outputs(doc, tab, who, workspace="main"):
            status, raw = call(port, "POST", f"/documents/{doc}/open?workspace={workspace}", who, b"{}", "application/json")
            check(status == 200, f"open {doc[:8]} ({workspace})", f"{status} {raw[:200]!r}")
            status, raw = call(port, "GET", f"/documents/{doc}/tabs/{tab}/outputs?workspace={workspace}", who)
            check(status == 200, f"GET outputs {tab} of {doc[:8]} ({workspace})", f"{status} {raw[:200]!r}")
            return wire.from_wire(raw)

        def hashes(o):
            return {p.id: p.hash for p in o.parts}

        P.SPARES.clear()
        for ws, name in (("main", "c3"), ("b", "c2")):
            hosted = hashes(hosted_outputs(hb, TAB, A, ws))
            folder = hashes(folder_outputs(work, bracket, commits[name]))
            check(hosted == folder and hosted, f"the head of Workspace {ws} has the folder's part hashes",
                  f"{hosted} != {folder}")
        v1_part = folder_outputs(work, bracket, commits["c1"]).parts[0]

        # the deriving Document
        call(port, "POST", f"/documents/{hp}/open", A, b"{}", "application/json")
        status, tabs = jcall(port, "GET", f"/documents/{hp}/tabs", A)
        check(status == 200, "GET tabs of the deriving Document", f"{status} {tabs}")
        use = next(t["id"] for t in tabs["tabs"] if t["name"] == "Use")
        out = hosted_outputs(hp, use, A)
        errors = [(f.type, f.error) for f in out.features if f.error]
        check(not errors and len(out.parts) == 1, "the deriving Document rebuilds in hosted mode", f"{errors} {len(out.parts)}")
        check(abs(volume(out.parts[0]) - volume(v1_part)) < 1e-6 * volume(v1_part),
              "its part is the bracket at v1")
        (tabs_json,), = sql("SELECT m.tabs FROM workspace w JOIN microversion m ON m.id = w.head "
                            "WHERE w.document = %s AND w.name = 'main'", (uuid.UUID(hp),))
        (data,), = sql("SELECT data FROM tab_content WHERE hash = %s", (tabs_json[use],))
        source = next(f for f in json.loads(data)["features"] if f["type"] == "derived")["params"]["source"]
        check(source["document"] == hb, "its link names the hosted bracket", source)

        # archive download and upload
        status, archive = call(port, "GET", f"/documents/{hb}/archive", A)
        check(status == 200, "A downloads the bracket's archive", f"{status} {archive[:200]!r}")
        with zipfile.ZipFile(io.BytesIO(archive)) as z:
            names = z.namelist()
            got = {n: z.read(n) for n in names if n.endswith(".fshape")}
        want = G.read_file_at(bracket, commits["c3"], FILE)
        check(got and all(v == want for k, v in got.items() if k.endswith(FILE)) and any(k.endswith(FILE) for k in got),
              "the archive's tab file is byte-equal to the folder's committed file", sorted(got))
        status, body = call(port, "POST", "/documents/archive?name=Uploaded.fsdoc", B, archive, "application/octet-stream")
        check(status == 201, "B uploads the archive", f"{status} {body[:300]!r}")
        made = json.loads(body)
        owner = sql("SELECT p.email FROM document d JOIN person p ON p.id = d.owner WHERE d.id = %s", (uuid.UUID(made["id"]),))
        check(owner == [(B,)], "the uploaded Document is owned by B", owner)
        check(call(port, "POST", f"/documents/{made['id']}/open", A, b"{}", "application/json")[0] == 404,
              "A cannot open B's uploaded Document")
        check(hashes(hosted_outputs(made["id"], TAB, B)) == hashes(hosted_outputs(hb, TAB, A)),
              "the uploaded Document builds the original's part hashes")
        # B's archive, downloaded again, has the same tab file bytes
        status, again = call(port, "GET", f"/documents/{made['id']}/archive", B)
        with zipfile.ZipFile(io.BytesIO(again)) as z:
            again_files = {n: z.read(n) for n in z.namelist() if n.endswith(FILE)}
        check(status == 200 and again_files and all(v == want for v in again_files.values()),
              "B's download of the upload has the same tab file bytes")

        print("SMOKE SH6 OK", flush=True)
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


def write_config(work):
    config = os.path.join(work, "hosted.toml")
    with open(config, "w") as fh:
        fh.write('[identity]\nmode = "dev"\n')
    os.makedirs(os.path.join(work, "data"), exist_ok=True)
    return config


def main():
    work = tempfile.mkdtemp(prefix="sh6-")
    try:
        run(work)
    except Failed as e:
        print(f"SMOKE SH6 FAILED: {e}", file=sys.stderr)
        return 1
    finally:
        shutil.rmtree(work, ignore_errors=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
