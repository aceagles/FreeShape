"""Test services for Hosted Mode: a throwaway Postgres cluster and a throwaway SeaweedFS (S3).

conftest.py imports the fixtures below, so any test can ask for them.

* ``pg_dsn``: the DSN of a fresh, empty database, made for the one test from a template database on a Postgres
  cluster that ``pg_server`` (session scope) started with ``initdb`` and ``pg_ctl`` in a temp dir, on a free loopback
  port. The database is dropped when the test ends.
* ``s3_endpoint``: an ``S3Endpoint`` (URL, generated credentials, a fresh bucket for the one test) on a SeaweedFS
  ``weed server -s3`` that ``s3_server`` (session scope) started in a temp dir on free loopback ports.

Both session-scoped servers are stopped, and their temp dirs removed, when the session ends. A binary that is not
installed (``initdb``, ``pg_ctl``, ``weed``) or a Python package that is not importable fails the test with a message
naming it. It never skips: the gate image carries all of them (Dockerfile.harness), so a missing one is a broken image.

scripts/hosted/services.sh does the same job for the smoke scripts, from the shell.
"""
from __future__ import annotations

import contextlib
import glob
import os
import secrets
import shutil
import signal
import socket
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
from dataclasses import dataclass

import pytest

PG_USER = "freeshape"
PG_TEMPLATE_DB = "fs_template"
S3_REGION = "us-east-1"
START_TIMEOUT = 90.0  # seconds a server gets to come up on a loaded box


# --------------------------------------------------------------------------- helpers


def _fail(message: str):
    pytest.fail(f"hosted test services: {message}", pytrace=False)


def _find_binary(name: str) -> str:
    """Path of an executable on PATH, or (for Postgres, which Debian keeps off PATH) under /usr/lib/postgresql."""
    found = shutil.which(name)
    if found is None:
        # newest major version first
        for candidate in sorted(glob.glob(f"/usr/lib/postgresql/*/bin/{name}"), reverse=True):
            if os.access(candidate, os.X_OK):
                found = candidate
                break
    if found is None:
        _fail(f"the `{name}` binary is not installed (it is not on PATH or under /usr/lib/postgresql/*/bin). "
              "The gate image installs it in Dockerfile.harness; install it to run the hosted tests elsewhere.")
    return found


def _import(module: str, package: str):
    try:
        return __import__(module)
    except ImportError:
        _fail(f"the Python package `{package}` is not importable. It is in the `hosted` extra "
              "(pip install -e '.[hosted]') and in the gate image.")


def _free_ports(count: int) -> list[int]:
    """`count` distinct loopback ports that were free a moment ago. All are held open until all are chosen."""
    socks = []
    try:
        for _ in range(count):
            s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            s.bind(("127.0.0.1", 0))
            socks.append(s)
        return [s.getsockname()[1] for s in socks]
    finally:
        for s in socks:
            s.close()


def _tail(path: str, lines: int = 25) -> str:
    try:
        with open(path, errors="replace") as fh:
            return "".join(fh.readlines()[-lines:])
    except OSError:
        return "(no log)"


def _die_with_parent():
    """preexec for child processes: the kernel kills them if the test process dies, so a crash leaves no orphans."""
    try:
        import ctypes
        ctypes.CDLL("libc.so.6", use_errno=True).prctl(1, signal.SIGKILL)  # PR_SET_PDEATHSIG
    except (OSError, AttributeError):
        pass
    os.setsid()


# --------------------------------------------------------------------------- Postgres


class _PgServer:
    def __init__(self, root: str, port: int, pg_ctl: str):
        self.root = root
        self.port = port
        self.pg_ctl = pg_ctl
        self.data = os.path.join(root, "data")
        self.log = os.path.join(root, "postgres.log")
        self.counter = 0

    def dsn(self, dbname: str) -> str:
        return f"postgresql://{PG_USER}@127.0.0.1:{self.port}/{dbname}"

    def stop(self):
        subprocess.run([self.pg_ctl, "-D", self.data, "-m", "immediate", "-w", "-t", "30", "stop"],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)


@pytest.fixture(scope="session")
def pg_server():
    """A running Postgres cluster in a temp dir, with an empty template database. Stopped at session end."""
    initdb = _find_binary("initdb")
    pg_ctl = _find_binary("pg_ctl")
    psycopg = _import("psycopg", "psycopg[binary]")

    root = tempfile.mkdtemp(prefix="fs-pg-")
    server = None
    try:
        port = _free_ports(1)[0]
        server = _PgServer(root, port, pg_ctl)
        init = subprocess.run(
            [initdb, "-D", server.data, "-U", PG_USER, "-A", "trust", "-E", "UTF8", "--locale=C.UTF-8", "--no-sync"],
            capture_output=True, text=True)
        if init.returncode != 0:
            _fail(f"initdb failed:\n{init.stdout}{init.stderr}")
        options = " ".join([
            f"-p {port}", "-c listen_addresses=127.0.0.1", f"-c unix_socket_directories={root}",
            # a throwaway cluster: trade durability for speed
            "-c fsync=off", "-c synchronous_commit=off", "-c full_page_writes=off", "-c max_connections=50",
        ])
        start = subprocess.run(
            [pg_ctl, "-D", server.data, "-l", server.log, "-o", options, "-w", "-t", str(int(START_TIMEOUT)), "start"],
            capture_output=True, text=True, stdin=subprocess.DEVNULL)
        if start.returncode != 0:
            _fail(f"pg_ctl start failed:\n{start.stdout}{start.stderr}\n{_tail(server.log)}")
        with psycopg.connect(server.dsn("postgres"), autocommit=True) as conn:
            conn.execute(f'CREATE DATABASE "{PG_TEMPLATE_DB}"')
        yield server
    finally:
        if server is not None:
            server.stop()
        shutil.rmtree(root, ignore_errors=True)


@pytest.fixture
def pg_dsn(pg_server):
    """DSN of an empty database made for this test from the template; dropped when the test ends."""
    import psycopg

    pg_server.counter += 1
    name = f"fs_t{pg_server.counter}_{secrets.token_hex(3)}"
    with psycopg.connect(pg_server.dsn("postgres"), autocommit=True) as admin:
        admin.execute(f'CREATE DATABASE "{name}" TEMPLATE "{PG_TEMPLATE_DB}"')
    try:
        yield pg_server.dsn(name)
    finally:
        with psycopg.connect(pg_server.dsn("postgres"), autocommit=True) as admin:
            admin.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')


# --------------------------------------------------------------------------- SeaweedFS (S3)


@dataclass(frozen=True)
class S3Endpoint:
    """Where a test's bucket is, and how to sign in. Use ``client()`` for a ready boto3 client."""

    url: str
    access_key: str
    secret_key: str
    bucket: str
    region: str = S3_REGION

    def client(self):
        import boto3
        from botocore.config import Config

        return boto3.client(
            "s3", endpoint_url=self.url, aws_access_key_id=self.access_key, aws_secret_access_key=self.secret_key,
            region_name=self.region,
            config=Config(signature_version="s3v4", s3={"addressing_style": "path"}, retries={"max_attempts": 3}))


class _S3Server:
    def __init__(self, root: str, port: int, access_key: str, secret_key: str):
        self.root = root
        self.port = port
        self.access_key = access_key
        self.secret_key = secret_key
        self.log = os.path.join(root, "weed.log")
        self.proc: subprocess.Popen | None = None
        self.counter = 0

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def stop(self):
        """SIGTERM the process group, then SIGKILL: weed can hang on SIGTERM and holds nothing worth saving."""
        proc = self.proc
        if proc is None:
            return
        for sig, wait in ((signal.SIGTERM, 3.0), (signal.SIGKILL, 10.0)):
            with contextlib.suppress(ProcessLookupError):
                os.killpg(proc.pid, sig)
            try:
                proc.wait(timeout=wait)
                return
            except subprocess.TimeoutExpired:
                continue


@pytest.fixture(scope="session")
def s3_server():
    """A running `weed server -s3` in a temp dir with generated admin credentials. Stopped at session end."""
    weed = _find_binary("weed")
    _import("boto3", "boto3")

    root = tempfile.mkdtemp(prefix="fs-weed-")
    server = None
    try:
        # master, volume, filer and s3 each take an http and a grpc port
        master, master_grpc, volume, volume_grpc, filer, filer_grpc, s3, s3_grpc = _free_ports(8)
        server = _S3Server(root, s3, "AK" + secrets.token_hex(8).upper(), secrets.token_hex(20))
        config = os.path.join(root, "s3.json")
        with open(config, "w") as fh:
            fh.write('{"identities": [{"name": "freeshape", "credentials": [{"accessKey": "%s", "secretKey": "%s"}], '
                     '"actions": ["Admin", "Read", "Write", "List", "Tagging"]}]}' % (server.access_key, server.secret_key))
        data = os.path.join(root, "data")
        os.mkdir(data)
        for sub in ("log", "sock"):  # weed's logs and unix sockets default to /tmp; keep them in root
            os.mkdir(os.path.join(root, sub))
        args = [
            weed, f"-logdir={os.path.join(root, 'log')}", "server", f"-dir={data}", "-ip=127.0.0.1", "-ip.bind=127.0.0.1",
            f"-master.port={master}", f"-master.port.grpc={master_grpc}",
            f"-volume.port={volume}", f"-volume.port.grpc={volume_grpc}", "-volume.max=0",
            "-volume.minFreeSpace=1", "-master.volumeSizeLimitMB=32", "-master.defaultReplication=000",
            "-filer", f"-filer.port={filer}", f"-filer.port.grpc={filer_grpc}",
            "-s3", f"-s3.port={s3}", f"-s3.port.grpc={s3_grpc}", "-s3.port.iceberg=0", "-s3.port.lance=0",
            f"-s3.config={config}",
            f"-filer.localSocket={os.path.join(root, 'sock', 'filer')}",
            f"-s3.localSocket={os.path.join(root, 'sock', 's3')}",
            f"-grpc.localSocketDir={os.path.join(root, 'sock')}",
        ]
        with open(server.log, "wb") as log:
            server.proc = subprocess.Popen(args, stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                           preexec_fn=_die_with_parent)
        _wait_for_s3(server)
        yield server
    finally:
        if server is not None:
            server.stop()
        shutil.rmtree(root, ignore_errors=True)


def _wait_for_s3(server: _S3Server):
    """Block until the S3 gateway answers a signed request (the filer behind it is up), or fail with the log tail."""
    import botocore.exceptions

    probe = S3Endpoint(server.url, server.access_key, server.secret_key, bucket="").client()
    deadline = time.monotonic() + START_TIMEOUT
    last: Exception | None = None
    while time.monotonic() < deadline:
        if server.proc.poll() is not None:
            _fail(f"weed exited with code {server.proc.returncode}:\n{_tail(server.log)}")
        try:
            probe.list_buckets()
            return
        except (botocore.exceptions.BotoCoreError, botocore.exceptions.ClientError, urllib.error.URLError) as exc:
            last = exc
            time.sleep(0.3)
    _fail(f"weed did not serve S3 within {START_TIMEOUT:.0f}s (last error: {last}):\n{_tail(server.log)}")


@pytest.fixture
def s3_endpoint(s3_server):
    """An ``S3Endpoint`` with an empty bucket made for this test; the bucket is emptied and removed afterwards."""
    s3_server.counter += 1
    bucket = f"fs-t{s3_server.counter}-{secrets.token_hex(3)}"
    endpoint = S3Endpoint(s3_server.url, s3_server.access_key, s3_server.secret_key, bucket)
    client = endpoint.client()
    client.create_bucket(Bucket=bucket)
    try:
        yield endpoint
    finally:
        # best effort: frees the bucket's volumes; session end deletes everything anyway
        import botocore.exceptions

        with contextlib.suppress(botocore.exceptions.ClientError, botocore.exceptions.BotoCoreError):
            for page in client.get_paginator("list_objects_v2").paginate(Bucket=bucket):
                for obj in page.get("Contents", []):
                    client.delete_object(Bucket=bucket, Key=obj["Key"])
            client.delete_bucket(Bucket=bucket)
