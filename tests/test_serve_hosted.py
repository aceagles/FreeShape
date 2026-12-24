"""`freeshape serve --hosted` (I1.8): Documents opened by id from the hosted database, edited over the socket, one
Microversion per edit, with no registry, lock file, git or folder autosave. The command runs as a subprocess against
a throwaway Postgres and SeaweedFS (tests/hosted_fixtures.py); the Bracket example is the Document's first head."""
import asyncio
import functools
import http.client
import json
import os
import signal
import subprocess
import sys
import uuid

import aiohttp
import pytest

from freeshape import serve as SV
from freeshape.hosted import config as HC
from freeshape.hosted import db
from freeshape.hosted.blobs import ObjectBlobStore
from freeshape.hosted.microversions import OP_FORMAT_VERSION
from freeshape.hosted.store_pg import PostgresStore

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BRACKET = os.path.join(ROOT, "examples", "documents", "bracket")
EDIT = {"op": "set_param", "feature": "F2", "key": "depth", "value": 13}
CLIENT = "client-aaaa1111"
ORIGIN = "https://freeshape.example.test"
DEV_IDENTITY = '[identity]\nmode = "dev"\n'                   # I2.1: serve --hosted refuses to run with no identity


def _env(s3, **extra):
    env = dict(os.environ, PYTHONPATH=ROOT + os.pathsep + os.environ.get("PYTHONPATH", ""),
               QT_QPA_PLATFORM="offscreen", FS_S3_KEY=s3.access_key, FS_S3_SECRET=s3.secret_key,
               FREESHAPE_TEST="1")                               # dev identity mode is allowed only in tests
    env.update(extra)
    return env


class Hosted:
    """A migrated database holding the Bracket as one Document, and the way to run `serve --hosted` over it."""

    def __init__(self, pg_dsn, s3, tmp_path):
        self.dsn, self.s3, self.tmp = pg_dsn, s3, tmp_path
        self.work = tmp_path / "work"
        self.data = self.work / "data"
        self.work.mkdir()
        self.config = tmp_path / "hosted.toml"
        self.config.write_text(f'allow_origins = ["{ORIGIN}"]\n' + DEV_IDENTITY)
        self.procs = []
        with db.connect(pg_dsn) as conn:
            db.migrate(conn)
            self.person, self.document = uuid.uuid4(), uuid.uuid4()
            # the owner is dev mode's default person, so a request without X-Dev-Person acts as the owner (I2.3)
            conn.execute("INSERT INTO person (id, email, name) VALUES (%s, %s, %s)",
                         (self.person, HC.DEV_EMAIL, "Dev"))
            conn.execute("INSERT INTO document (id, name, owner) VALUES (%s, %s, %s)",
                         (self.document, "Bracket", self.person))
            conn.execute("INSERT INTO workspace (id, document, name) VALUES (%s, %s, %s)",
                         (uuid.uuid4(), self.document, "main"))
            conn.commit()
        blobs = ObjectBlobStore(s3.url, s3.bucket, s3.access_key, s3.secret_key)
        seed = PostgresStore(functools.partial(db.connect, pg_dsn), blobs, self.document)
        with open(os.path.join(BRACKET, "document.json"), "rb") as fh:
            manifest = json.load(fh)
        manifest["id"] = str(self.document)                  # a hosted Document is known by its database id
        seed.write_manifest(json.dumps(manifest).encode())
        for t in manifest["tabs"]:
            seed.place_tab(t["id"], t["file"])
            with open(os.path.join(BRACKET, t["file"]), "rb") as fh:
                seed.write_tab(t["id"], fh.read())
        seed.commit([{"op": "import"}], self.person, "import the Bracket", OP_FORMAT_VERSION)
        seed.close()

    def args(self, *more):
        return [sys.executable, "-m", "freeshape", "serve", "--hosted", "--db", self.dsn,
                "--blobs", f"{self.s3.url}/{self.s3.bucket}", "--hosted-config", str(self.config),
                "--data-dir", str(self.data), "--port", "0", *more]

    def run(self, *more, **env):
        return subprocess.run(self.args(*more), capture_output=True, text=True, timeout=120, cwd=str(self.work),
                              env=_env(self.s3, **env))

    def start(self, *more):
        proc = subprocess.Popen(self.args(*more), stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                cwd=str(self.work), env=_env(self.s3))
        self.procs.append(proc)
        line = proc.stdout.readline()
        assert line.startswith(SV.READY_PREFIX + " port="), (line, proc.poll(), proc.stderr.read() if proc.poll() else "")
        assert line.split()[2] == f"url=http://127.0.0.1:{int(line.split()[1].split('=')[1])}/"
        self.port = int(line.split()[1].split("=")[1])
        return proc

    def request(self, method, path, headers=None, body=None):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=60)
        try:
            headers = dict(headers or {})
            if method == "POST":
                headers["Content-Type"] = "application/json"
            c.request(method, path, body=json.dumps(body or {}) if method == "POST" else None, headers=headers)
            r = c.getresponse()
            return r.status, r.read()
        finally:
            c.close()

    def grant(self, email, role, document=None):
        """Give the person with `email` (made when new) `role` ("view" or "edit") on `document` (default the Bracket),
        granted by the owner (I2.3). Returns the person's id."""
        with db.connect(self.dsn) as conn:
            who = conn.execute("INSERT INTO person (id, email, name) VALUES (%s, %s, %s) ON CONFLICT (email) "
                               "DO UPDATE SET email = EXCLUDED.email RETURNING id",
                               (uuid.uuid4(), email, email.split("@")[0])).fetchone()[0]
            conn.execute('INSERT INTO "grant" (document, principal_kind, principal, role, granted_by) '
                         "VALUES (%s, 'person', %s, %s, %s) ON CONFLICT (document, principal_kind, principal) "
                         "DO UPDATE SET role = EXCLUDED.role",
                         (uuid.UUID(str(document or self.document)), who, role, self.person))
            conn.commit()
        return who

    def microversions(self):
        with db.connect(self.dsn) as conn:
            return conn.execute("SELECT count(*) FROM microversion WHERE document = %s", (self.document,)).fetchone()[0]

    def stop(self, proc):
        proc.send_signal(signal.SIGTERM)
        assert proc.wait(60) == 0, proc.stderr.read()

    def close(self):
        for p in self.procs:
            if p.poll() is None:
                p.kill()
                p.wait()
            for f in (p.stdout, p.stderr):
                f.close()


@pytest.fixture
def hosted(pg_dsn, s3_endpoint, tmp_path):
    h = Hosted(pg_dsn, s3_endpoint, tmp_path)
    yield h
    h.close()


async def _next(ws, kind, timeout=60):
    while True:
        msg = await asyncio.wait_for(ws.receive(), timeout)
        assert msg.type == aiohttp.WSMsgType.TEXT, msg
        data = json.loads(msg.data)
        if data.get("type") == kind:
            return data


def test_open_by_id_and_a_ws_edit_adds_one_microversion_and_leaves_no_folder_state(hosted):
    proc = hosted.start()
    doc = str(hosted.document)
    status, body = hosted.request("POST", f"/documents/{doc}/open")
    assert status == 200, body
    opened = json.loads(body)
    assert opened["document"] == {"id": doc, "name": "Bracket"} and opened["read_only"] is False
    assert [t["id"] for t in opened["tabs"]] == ["T1"]
    before = hosted.microversions()

    async def go():
        async with aiohttp.ClientSession() as s, \
                s.ws_connect(f"http://127.0.0.1:{hosted.port}/ws?client={CLIENT}&document={doc}") as ws:
            assert (await _next(ws, "hello"))["document"]["id"] == doc
            await ws.send_json({"type": "edit", "id": 1, "document": doc, "tab": "T1", "edit": EDIT})
            changed = await _next(ws, "changed")
            assert changed["document"] == doc and changed["rebuilt"] == ["T1"]
            assert (await _next(ws, "edited"))["id"] == 1
    asyncio.run(asyncio.wait_for(go(), 120))
    assert hosted.microversions() == before + 1
    status, body = hosted.request("POST", f"/documents/{doc}/save")          # a no-op: every edit is committed
    assert status == 200 and json.loads(body)["saved"] == []
    assert hosted.request("POST", f"/documents/{doc}/close")[0] == 200       # one Document is open at a time
    assert hosted.request("POST", f"/documents/{uuid.uuid4()}/open")[0] == 404     # a Document the database lacks
    assert hosted.request("POST", "/documents/not-a-uuid/open")[0] == 404
    hosted.stop(proc)
    found = {name for _, dirs, files in os.walk(hosted.work) for name in dirs + files}
    assert not found & {".freeshape-lock", ".git", "documents.json", "autosave-server"}, found


def test_a_remote_host_is_refused_before_listening(hosted):
    done = hosted.run("--host", "0.0.0.0")
    assert done.returncode == 2 and "authentication that does not exist yet" in done.stderr
    assert done.stdout == ""


def test_origin_and_host_come_from_the_hosted_config(hosted):
    hosted.start()
    own = f"127.0.0.1:{hosted.port}"
    assert hosted.request("GET", "/health", {"Host": own, "Origin": "https://evil.example.test"})[0] == 403
    assert hosted.request("GET", "/health", {"Host": "evil.example.test"})[0] == 421
    assert hosted.request("GET", "/health", {"Host": "freeshape.example.test", "Origin": ORIGIN})[0] == 200
    assert hosted.request("GET", "/health", {"Host": own, "Origin": f"http://{own}"})[0] == 200


def test_a_newer_database_schema_stops_serve_and_names_both_versions(hosted):
    newest = max(n for n, _ in db._migrations())
    with db.connect(hosted.dsn) as conn:
        conn.execute("INSERT INTO schema_version (version) VALUES (%s)", (newest + 5,))
        conn.commit()
    done = hosted.run()
    assert done.returncode == 1 and done.stdout == ""
    assert f"version {newest + 5}" in done.stderr and f"version {newest}" in done.stderr, done.stderr


def test_the_config_and_the_environment_are_checked(hosted):
    done = hosted.run(FS_S3_SECRET="")
    assert done.returncode == 2 and "FS_S3_KEY and FS_S3_SECRET" in done.stderr
    hosted.config.write_text('allow_origins = ["https://x.example.test"]\npassword = "no"\n' + DEV_IDENTITY)
    done = hosted.run()
    assert done.returncode == 2 and "unknown key" in done.stderr
    hosted.config.write_text('allow_origins = ["http://not-https.example.test"]\n' + DEV_IDENTITY)
    assert hosted.run().returncode == 2


def test_no_identity_table_stops_serve_before_listening(hosted):
    hosted.config.write_text(f'allow_origins = ["{ORIGIN}"]\n')
    done = hosted.run()
    assert done.returncode == 2 and done.stdout == ""            # no ready line: it never listened
    assert "[identity]" in done.stderr, done.stderr
