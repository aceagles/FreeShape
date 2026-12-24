"""Hosted identity and sharing smoke (slice S2, gate I2.7): `serve --hosted` in JWT mode over a throwaway Postgres and
SeaweedFS, no network.

Part of the cumulative smoke gate (see s00_baseline.py for the convention). The script makes an RSA key, serves its
public half as a JWKS from a local HTTP server on 127.0.0.1, starts the services (scripts/hosted/services.sh) and
`freeshape serve --hosted` with an `[identity]` table in jwt mode (jwks_url, aud, iss), and signs tokens for two
people, A and B, with the key. One check per line, ending `ok`:

* a request with no token is 401, so is a token signed by another key, and so is a request that sends only a forged
  X-Forwarded-Email (JWT mode ignores it);
* A makes a Document, opens it, adds a Part Studio and edits it (200);
* B gets 404 on A's Document until it is shared (the Document is not revealed);
* with a view share B's GET is 200, and B's edit is 403 and changes nothing;
* with an edit share B's edit is 200 and its Microversion names B (A's names A);
* /files and the export-to-root route are refused (404 "not available in hosted mode").

Prints `SMOKE SH2 OK` and exits 0 when every check passed; a failed check prints why and exits 1. The server, the
services and the JWKS server are stopped on success and on failure.

    both fs_py scripts/smoke/sh2_identity.py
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
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import boto3
import jwt
import psycopg
from botocore.config import Config
from cryptography.hazmat.primitives.asymmetric import rsa

ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
sys.path.insert(0, ROOT)

AUD = "freeshape-smoke-aud"
ISS = "https://idp.example.test"
KID = "smoke-key-1"
A, B = "alice-sh2@example.test", "bob-sh2@example.test"
BUCKET = "fs-sh2"
READY = "FREESHAPE_SERVE_READY"


class Failed(Exception):
    pass


def check(cond, what, detail=""):
    if not cond:
        raise Failed(f"{what}: {detail}")
    print(f"{what}: ok", flush=True)


class Jwks:
    """A local HTTP server answering GET with the JWKS of `key`."""

    def __init__(self, key):
        numbers = key.public_key().public_numbers()
        enc = lambda n: jwt.utils.base64url_encode(n.to_bytes((n.bit_length() + 7) // 8, "big")).decode()  # noqa: E731
        body = json.dumps({"keys": [{"kty": "RSA", "kid": KID, "alg": "RS256", "use": "sig",
                                     "n": enc(numbers.n), "e": enc(numbers.e)}]}).encode()

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *a):
                pass

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}/certs"
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def stop(self):
        self.httpd.shutdown()
        self.httpd.server_close()


def token(key, email, *, kid=KID):
    now = int(time.time())
    return jwt.encode({"email": email, "name": email.split("@")[0], "aud": AUD, "iss": ISS, "iat": now,
                       "exp": now + 3600}, key, algorithm="RS256", headers={"kid": kid})


class Client:
    def __init__(self, port):
        self.port = port

    def call(self, method, path, tok=None, body=None, headers=None):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=120)
        try:
            h = dict(headers or {})
            if tok:
                h["Cf-Access-Jwt-Assertion"] = tok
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

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    other = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    jwks = Jwks(key)
    serve = None
    try:
        config = os.path.join(work, "hosted.toml")
        with open(config, "w") as fh:
            fh.write(f'[identity]\nmode = "jwt"\njwks_url = "{jwks.url}"\naud = "{AUD}"\niss = "{ISS}"\n')
        os.makedirs(os.path.join(work, "data"))
        senv = dict(os.environ, PYTHONPATH=ROOT + os.pathsep + os.environ.get("PYTHONPATH", ""),
                    QT_QPA_PLATFORM="offscreen", PYTHONDONTWRITEBYTECODE="1",
                    FS_S3_KEY=svc["FS_S3_ACCESS_KEY"], FS_S3_SECRET=svc["FS_S3_SECRET_KEY"])
        senv.pop("FREESHAPE_TEST", None)                        # JWT mode must work without the test switch
        serve = subprocess.Popen([sys.executable, "-m", "freeshape", "serve", "--hosted", "--db", svc["FS_PG_DSN"],
                                  "--blobs", f"{svc['FS_S3_URL']}/{BUCKET}", "--hosted-config", config,
                                  "--data-dir", os.path.join(work, "data"), "--port", "0"],
                                 stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, cwd=work, env=senv,
                                 start_new_session=True)
        c = Client(read_ready(serve))
        ta, tb = token(key, A), token(key, B)

        # identity: no token, a forged token, forged proxy headers
        check(c.call("GET", "/health")[0] == 200, "/health is open")
        check(c.call("GET", "/me")[0] == 401, "no token gets 401")
        check(c.call("GET", "/documents")[0] == 401, "no token gets 401 on /documents")
        check(c.call("GET", "/me", token(other, A))[0] == 401, "a token with a bad signature gets 401")
        check(c.call("GET", "/me", ta[:-4] + ("AAAA" if not ta.endswith("AAAA") else "BBBB"))[0] == 401,
              "a token with a changed signature gets 401")
        forged = {"X-Forwarded-Email": A, "X-Forwarded-User": A, "X-Dev-Person": A}
        check(c.call("GET", "/me", headers=forged)[0] == 401, "forged X-Forwarded-Email headers get 401")
        check(c.call("GET", "/me", token(other, A), headers=forged)[0] == 401, "forged headers do not rescue a bad token")
        status, me = c.call("GET", "/me", ta)
        check(status == 200 and me["email"] == A, "A's token names A", f"{status} {me}")
        status, me = c.call("GET", "/me", tb)
        check(status == 200 and me["email"] == B, "B's token names B", f"{status} {me}")
        check(c.call("GET", "/me", tb, headers={"X-Forwarded-Email": A})[1]["email"] == B,
              "a forged header beside B's token does not make B into A")

        # A's Document
        status, made = c.call("POST", "/documents", ta, {"name": "Shared bracket"})
        check(status == 201, "A makes a Document", f"{status} {made}")
        doc = made["id"]
        status, opened = c.call("POST", f"/documents/{doc}/open", ta, {})
        check(status == 200 and opened["role"] == "owner", "A opens it as the owner", f"{status} {opened}")
        status, added = c.call("POST", f"/documents/{doc}/tabs", ta, {"kind": "studio"})
        check(status == 201, "A adds a Part Studio", f"{status} {added}")
        tab = added["tab"]["id"]
        edit_path = f"/documents/{doc}/tabs/{tab}/edit"

        def var(name):
            return {"op": "add_feature", "feature": {"type": "variable", "name": f"#{name} = 1", "suppressed": False,
                                                     "params": {"name": name, "expr": "1"}}}

        status, got = c.call("POST", edit_path, ta, var("wa"))
        check(status == 200, "A edits it", f"{status} {got}")

        def count():
            with psycopg.connect(svc["FS_PG_DSN"]) as conn:
                return conn.execute("SELECT count(*) FROM microversion WHERE document = %s", (uuid.UUID(doc),)).fetchone()[0]

        def last_author():
            with psycopg.connect(svc["FS_PG_DSN"]) as conn:
                return conn.execute("SELECT p.email FROM microversion m JOIN person p ON p.id = m.person "
                                    "WHERE m.document = %s ORDER BY m.created DESC LIMIT 1", (uuid.UUID(doc),)).fetchone()[0]

        check(last_author() == A, "the Microversion of A's edit names A", last_author())

        # sharing: none, view, edit
        c.call("GET", "/me", tb)                                # B exists as a person once it has made a request
        for method, path in (("GET", f"/documents/{doc}/tabs"), ("POST", f"/documents/{doc}/open"),
                             ("GET", f"/documents/{doc}/shares"), ("POST", edit_path)):
            status, _ = c.call(method, path, tb, {} if method == "POST" else None)
            check(status == 404, f"B gets 404 on A's Document before it is shared ({method} {path.split(doc)[1]})", status)
        status, listed = c.call("GET", "/documents", tb)
        check(status == 200 and doc not in [d["id"] for d in listed["documents"]], "A's Document is not in B's list")

        share = f"/documents/{doc}/shares"
        status, got = c.call("PUT", share, ta, {"grants": [{"kind": "person", "email": B, "role": "view"}]})
        check(status == 200, "A shares it with B at view", f"{status} {got}")
        status, got = c.call("GET", f"/documents/{doc}/tabs", tb)
        check(status == 200, "with a view share B's GET returns 200", f"{status} {got}")
        status, listed = c.call("GET", "/documents", tb)
        row = [d for d in listed["documents"] if d["id"] == doc]
        check(len(row) == 1 and row[0]["role"] == "view", "the list gives B the role view", row)
        before = count()
        status, got = c.call("POST", edit_path, tb, var("wb"))
        check(status == 403, "with a view share B's edit is 403", f"{status} {got}")
        check(count() == before, "the refused edit made no Microversion")
        status, got = c.call("PUT", share, tb, {"grants": [{"kind": "person", "email": B, "role": "edit"}]})
        check(status == 403, "B cannot change the shares", f"{status} {got}")

        status, got = c.call("PUT", share, ta, {"grants": [{"kind": "person", "email": B, "role": "edit"}]})
        check(status == 200, "A changes B to edit", f"{status} {got}")
        status, got = c.call("POST", edit_path, tb, var("wb"))
        check(status == 200, "with an edit share B's edit returns 200", f"{status} {got}")
        check(count() == before + 1 and last_author() == B, "the Microversion names B", last_author())
        check(c.call("DELETE", f"/documents/{doc}", tb)[0] == 403, "B cannot delete A's Document")

        # server-wide file routes have no place in hosted mode
        for method, path, who in (("GET", "/files", ta), ("GET", "/files/library", ta), ("POST", "/files/library/rescan", ta),
                                  ("POST", f"/documents/{doc}/tabs/{tab}/export", ta)):
            status, got = c.call(method, path, who, {"root": "out", "format": "step", "name": "x"} if method == "POST" else None)
            check(status in (403, 404), f"{method} {path.replace(doc, '<id>')} is refused", f"{status} {got}")
        check(c.call("GET", "/files", None)[0] == 401, "/files with no token gets 401")

        print("SMOKE SH2 OK", flush=True)
    finally:
        if serve is not None and serve.poll() is None:
            try:
                os.killpg(serve.pid, signal.SIGTERM)
                serve.wait(30)
            except Exception:                                   # noqa: BLE001
                os.killpg(serve.pid, signal.SIGKILL)
        if serve is not None and serve.stdout:
            serve.stdout.close()
        jwks.stop()
        subprocess.run(["sh", services, "stop"], env=env, capture_output=True, timeout=120)


def main():
    work = tempfile.mkdtemp(prefix="sh2-")
    try:
        run(work)
    except Failed as e:
        print(f"SMOKE SH2 FAILED: {e}", file=sys.stderr)
        return 1
    finally:
        shutil.rmtree(work, ignore_errors=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
