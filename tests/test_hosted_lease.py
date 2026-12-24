"""The placement lease (I7.1, freeshape/hosted/lease.py): one `serve --hosted` host at a time has a (Document,
Workspace) open. Two in-process servers, host-a and host-b, share one database (the Hosted fixture of
test_serve_hosted) and one fake clock that stands in for the database's now(), so expiry needs no sleeping."""
import asyncio
import datetime as dt
import json
import socket
import threading

import aiohttp
import pytest

from freeshape import serve as SV
from freeshape.hosted import config as HC
from freeshape.hosted import db
from freeshape.hosted.identity import Resolver
from test_serve_hosted import CLIENT, _next, hosted  # noqa: F401  (hosted is a fixture)
from test_serve_hosted_workspaces import add_workspace


class Clock:
    """A fake now(): starts at a fixed instant and only moves when the test says so."""

    def __init__(self):
        self.t = dt.datetime(2030, 1, 1, tzinfo=dt.timezone.utc)

    def __call__(self):
        return self.t

    def advance(self, seconds):
        self.t += dt.timedelta(seconds=seconds)


class Host:
    """An in-process `serve --hosted` named `name`, over the Hosted fixture's database and bucket."""

    def __init__(self, h, name, clock):
        self.h = h
        backend = SV._HostedBackend(h.dsn, h.s3, host_id=name, clock=clock)
        backend.lease.heartbeat = 3600                       # the test beats by hand
        self.server = SV.make_server(None, 0, hosted=backend, identity=Resolver("dev", dev_email=HC.DEV_EMAIL,
                                                                                 dev_name="Dev"))
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        assert self.server.wait_started(30)
        self.port = self.server.port

    def request(self, method, path):
        self.h.port = self.port
        return self.h.request(method, path)

    def open(self, workspace=None):
        suffix = f"?workspace={workspace}" if workspace else ""
        return self.request("POST", f"/documents/{self.h.document}/open{suffix}")

    def close(self):
        return self.request("POST", f"/documents/{self.h.document}/close")

    def stop(self):
        SV.close_all(self.server)
        self.thread.join(30)


@pytest.fixture
def hosts(hosted):
    clock = Clock()
    made = []

    def make(name):
        made.append(Host(hosted, name, clock))
        return made[-1]
    yield hosted, clock, make
    for host in made:
        host.stop()


def _leases(h):
    with db.connect(h.dsn) as conn:
        return conn.execute("SELECT workspace, host FROM document_lease WHERE document = %s ORDER BY workspace",
                            (h.document,)).fetchall()


def test_a_second_host_gets_409_naming_the_holder(hosts):
    h, _, make = hosts
    a, b = make("host-a"), make("host-b")
    status, body = a.open()
    assert status == 200, body
    status, body = b.open()
    assert status == 409
    assert json.loads(body)["holder"] == "host-a" and "error" in json.loads(body)
    assert _leases(h) == [("main", "host-a")]
    assert a.open()[0] == 200                                # the holder opening it again is not refused
    assert b.request("GET", "/documents")[0] == 200 and not b.server.docs


def test_leases_are_per_workspace(hosts):
    h, _, make = hosts
    a, b = make("host-a"), make("host-b")
    add_workspace(h, "side")
    assert a.open()[0] == 200
    assert b.open("side")[0] == 200
    assert _leases(h) == [("main", "host-a"), ("side", "host-b")]


def test_a_host_that_stops_heartbeating_loses_the_lease_at_31_seconds_and_closes_its_session(hosts):
    h, clock, make = hosts
    a, b = make("host-a"), make("host-b")
    doc = str(h.document)
    assert a.open()[0] == 200
    clock.advance(25)
    assert a.server.beat_leases_now() == {doc: True}         # a heartbeat pushes expiry to 25 + 30
    clock.advance(30)                                        # 30 s since the heartbeat: still held
    assert b.open()[0] == 409
    clock.advance(1)                                         # 31 s with no heartbeat
    status, body = b.open()
    assert status == 200, body
    assert _leases(h) == [("main", "host-b")]

    async def go():
        async with aiohttp.ClientSession() as s, \
                s.ws_connect(f"http://127.0.0.1:{a.port}/ws?client={CLIENT}&document={doc}") as ws:
            await _next(ws, "hello")
            beat = asyncio.get_running_loop().run_in_executor(None, a.server.beat_leases_now)
            closed = await _next(ws, "closed")
            assert closed["document"] == doc and closed["reason"] == "lease lost"
            assert await beat == {doc: False}
    asyncio.run(asyncio.wait_for(go(), 120))
    assert not a.server.docs
    assert _leases(h) == [("main", "host-b")]                # A's close did not delete B's lease
    assert a.server.beat_leases_now() == {}


def test_a_heartbeat_extends_the_lease_so_it_is_not_taken(hosts):
    h, clock, make = hosts
    a, b = make("host-a"), make("host-b")
    assert a.open()[0] == 200
    for _ in range(4):
        clock.advance(20)
        assert a.server.beat_leases_now() == {str(h.document): True}
        assert b.open()[0] == 409


def test_a_close_frees_the_lease_at_once(hosts):
    h, _, make = hosts
    a, b = make("host-a"), make("host-b")
    assert a.open()[0] == 200
    assert b.open()[0] == 409
    assert a.close()[0] == 200
    assert _leases(h) == []
    assert b.open()[0] == 200
    assert _leases(h) == [("main", "host-b")]


def test_serve_host_id_names_the_holder_and_defaults_to_the_host_name(hosted):
    hosted.start("--host-id", "edge-7")
    assert hosted.request("POST", f"/documents/{hosted.document}/open")[0] == 200
    assert _leases(hosted) == [("main", "edge-7")]
    assert hosted.request("POST", f"/documents/{hosted.document}/close")[0] == 200
    assert _leases(hosted) == []
    hosted.stop(hosted.procs[-1])
    hosted.start()
    assert hosted.request("POST", f"/documents/{hosted.document}/open")[0] == 200
    assert _leases(hosted) == [("main", socket.gethostname())]
