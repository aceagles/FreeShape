"""The Hosted Mode test services (tests/hosted_fixtures.py, scripts/hosted/services.sh) work and isolate tests."""
from __future__ import annotations

import os
import socket
import subprocess
import tempfile

import pytest

import hosted_fixtures

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SERVICES_SH = os.path.join(ROOT, "scripts", "hosted", "services.sh")


def test_pg_dsn_runs_a_query(pg_dsn):
    import psycopg

    with psycopg.connect(pg_dsn) as conn:
        assert conn.execute("select 1").fetchone() == (1,)


def _make_marker_table(pg_dsn):
    """Fails if the database is not empty; then leaves a table behind for the next test to trip over."""
    import psycopg

    with psycopg.connect(pg_dsn, autocommit=True) as conn:
        assert conn.execute("select to_regclass('public.marker')").fetchone() == (None,)
        assert conn.execute("select count(*) from pg_tables where schemaname = 'public'").fetchone() == (0,)
        conn.execute("create table marker (id int)")


def test_pg_database_is_empty_first(pg_dsn):
    _make_marker_table(pg_dsn)


def test_pg_database_is_empty_second(pg_dsn):
    _make_marker_table(pg_dsn)


def test_s3_put_reads_back_the_same_bytes(s3_endpoint):
    client = s3_endpoint.client()
    body = bytes(range(256)) * 40
    client.put_object(Bucket=s3_endpoint.bucket, Key="a/b.bin", Body=body)
    assert client.get_object(Bucket=s3_endpoint.bucket, Key="a/b.bin")["Body"].read() == body


def _put_marker_object(s3_endpoint):
    client = s3_endpoint.client()
    assert client.list_objects_v2(Bucket=s3_endpoint.bucket).get("KeyCount") == 0
    client.put_object(Bucket=s3_endpoint.bucket, Key="marker", Body=b"x")


def test_s3_bucket_is_empty_first(s3_endpoint):
    _put_marker_object(s3_endpoint)


def test_s3_bucket_is_empty_second(s3_endpoint):
    _put_marker_object(s3_endpoint)


def test_a_missing_binary_fails_naming_it():
    with pytest.raises(pytest.fail.Exception, match="no-such-binary-xyz"):
        hosted_fixtures._find_binary("no-such-binary-xyz")


def _listening(port: int) -> bool:
    with socket.socket() as s:
        s.settimeout(1)
        return s.connect_ex(("127.0.0.1", port)) == 0


def test_services_script_starts_and_stops_cleanly():
    import boto3
    import psycopg
    from botocore.config import Config

    with tempfile.TemporaryDirectory(prefix="fs-hosted-test-") as state:
        env = dict(os.environ, FS_HOSTED_DIR=os.path.join(state, "svc"))

        def run(cmd):
            return subprocess.run(["sh", SERVICES_SH, cmd], env=env, capture_output=True, text=True, timeout=180)

        started = run("start")
        try:
            assert started.returncode == 0, started.stderr
            line = started.stdout.strip()
            assert line.count("\n") == 0 and line.startswith("export ")
            settings = dict(item.split("=", 1) for item in line[len("export "):].split())
            assert set(settings) == {"FS_PG_DSN", "FS_S3_URL", "FS_S3_ACCESS_KEY", "FS_S3_SECRET_KEY"}
            assert run("env").stdout == started.stdout  # `env` repeats it

            with psycopg.connect(settings["FS_PG_DSN"]) as conn:
                assert conn.execute("select 1").fetchone() == (1,)
            s3 = boto3.client(
                "s3", endpoint_url=settings["FS_S3_URL"], aws_access_key_id=settings["FS_S3_ACCESS_KEY"],
                aws_secret_access_key=settings["FS_S3_SECRET_KEY"], region_name="us-east-1",
                config=Config(s3={"addressing_style": "path"}))
            s3.create_bucket(Bucket="smoke")
            s3.put_object(Bucket="smoke", Key="k", Body=b"v")
            assert s3.get_object(Bucket="smoke", Key="k")["Body"].read() == b"v"

            pg_port = int(settings["FS_PG_DSN"].rsplit(":", 1)[1].split("/")[0])
            s3_port = int(settings["FS_S3_URL"].rsplit(":", 1)[1])
        finally:
            stopped = run("stop")
        assert stopped.returncode == 0, stopped.stderr
        assert not os.path.exists(env["FS_HOSTED_DIR"])
        assert not _listening(pg_port) and not _listening(s3_port)
        assert run("stop").returncode == 0  # stopping twice is fine
