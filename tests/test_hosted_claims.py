"""Feature claims (I4.1, freeshape/hosted/claims.py): one client at a time edits a feature. sketch.open of an existing
sketch and an existing feature's dialog take the claim; a second opener gets `claimed` on the socket or 409 over HTTP.
The claim ends on close, and 30 s after the holder's last socket closes unless the same client id reconnects. The
served tests run an in-process `serve --hosted` over the Hosted fixture of test_serve_hosted (the Bracket, with a
copy of its Part Studio as tab T2) and swap a fake clock into the server's registry, so a lapse needs no sleeping."""
import asyncio
import functools
import json
import threading
import uuid

import aiohttp
import pytest

from freeshape import serve as SV
from freeshape.hosted import config as HC
from freeshape.hosted import db
from freeshape.hosted.blobs import ObjectBlobStore
from freeshape.hosted.claims import Claimed, ClaimRegistry
from freeshape.hosted.identity import Resolver
from freeshape.hosted.microversions import OP_FORMAT_VERSION
from freeshape.hosted.people import Person
from freeshape.hosted.store_pg import PostgresStore
from test_serve_hosted import _next, hosted  # noqa: F401  (hosted is a fixture)

BOB = "bob@example.test"
AS_BOB = {"X-Dev-Person": BOB}
A_CLIENT, B_CLIENT = "aaaaaaaa1", "bbbbbbbb1"


class Clock:
    """A fake monotonic clock: it only moves when the test says so."""

    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t

    def advance(self, seconds):
        self.t += seconds


# ---------------------------------------------------------------- the registry alone, no services
def _people():
    return Person(uuid.uuid4(), "a@x.test", "A"), Person(uuid.uuid4(), "b@x.test", "B")


def test_a_second_client_is_refused_and_the_holder_may_open_again():
    a, b = _people()
    reg = ClaimRegistry(clock=Clock())
    key = ("doc", "main", "T1", "F2")
    reg.claim(key, a, "ca")
    with pytest.raises(Claimed) as e:
        reg.claim(key, b, "cb")
    msg = e.value.message()
    assert msg["type"] == "claimed" and msg["holder"] == {"person": str(a.id), "name": "A"}
    assert (msg["document"], msg["workspace"], msg["tab"], msg["feature"]) == key and msg["since"].endswith("Z")
    reg.claim(key, a, "ca")                                  # a sketch and a dialog of one client: two holds
    assert reg.release(key, "cb") is None                    # not the holder: nothing
    assert reg.release(key, "ca") is None and reg.holder(key).client == "ca"
    assert reg.release(key, "ca").client == "ca" and reg.holder(key) is None
    reg.claim(key, b, "cb")


def test_a_claim_lapses_after_30_seconds_unless_the_client_reconnects_and_every_end_reaches_the_hook():
    a, b = _people()
    clock, ended = Clock(), []
    reg = ClaimRegistry(lambda c, why: ended.append((c.key[3], why)), clock=clock)
    reg.claim(("d", "main", "T1", "F1"), a, "ca")
    reg.claim(("d", "main", "T1", "F4"), a, "ca2")
    assert reg.lapse_after_disconnect("ca") == 1 and reg.lapse_after_disconnect("ca2") == 1
    clock.advance(20)
    reg.reconnect("ca2")
    clock.advance(9)                                         # 29 s
    with pytest.raises(Claimed):
        reg.claim(("d", "main", "T1", "F1"), b, "cb")
    clock.advance(2)                                         # 31 s
    reg.claim(("d", "main", "T1", "F1"), b, "cb")
    assert reg.holder(("d", "main", "T1", "F4")).client == "ca2"
    reg.release_session("d", "main")
    assert ended[0] == ("F1", "lapsed")
    assert sorted(ended[1:]) == [("F1", "document closed"), ("F4", "document closed")]


# ---------------------------------------------------------------- served
def _add_tab_copy(h):
    """Tab T2 of the Bracket Document: a copy of T1, so both tabs have features F1..F8."""
    s3 = h.s3
    store = PostgresStore(functools.partial(db.connect, h.dsn),
                          ObjectBlobStore(s3.url, s3.bucket, s3.access_key, s3.secret_key), h.document)
    try:
        manifest = json.loads(store.read_manifest())
        manifest["tabs"].append({"id": "T2", "kind": "studio", "file": "copy.fshape", "name": "copy"})
        data = bytes(store.read_tab("T1"))
        store.write_manifest(json.dumps(manifest).encode("utf-8"))
        store.place_tab("T2", "copy.fshape")
        store.write_tab("T2", data)
        store.commit([{"op": "add_tab"}], h.person, "add a copy of T1", OP_FORMAT_VERSION)
    finally:
        store.close()


@pytest.fixture
def served(hosted):
    """(the Hosted fixture, the in-process server, its claims' fake clock, the open Document's id)."""
    _add_tab_copy(hosted)
    hosted.grant(BOB, "edit")
    backend = SV._HostedBackend(hosted.dsn, hosted.s3, host_id="host-a")
    server = SV.make_server(None, 0, hosted=backend, identity=Resolver("dev", dev_email=HC.DEV_EMAIL, dev_name="Dev"))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    assert server.wait_started(30)
    hosted.port = server.port
    clock = Clock()
    server.claims.clock = clock
    doc = str(hosted.document)
    status, body = hosted.request("POST", f"/documents/{doc}/open")
    assert status == 200, body
    yield hosted, server, clock, doc
    SV.close_all(server)
    thread.join(30)


def _ws(s, h, doc, client, bob=False):
    return s.ws_connect(f"http://127.0.0.1:{h.port}/ws?document={doc}&client={client}",
                        headers=AS_BOB if bob else None)


_ids = iter(range(1, 10 ** 6))


async def _ask(ws, doc, kind, **fields):
    """Send a sketch message; its answer (the first message carrying its id)."""
    ident = next(_ids)
    await ws.send_json({"type": kind, "id": ident, "document": doc, **fields})
    while True:
        msg = await asyncio.wait_for(ws.receive(), 60)
        assert msg.type == aiohttp.WSMsgType.TEXT, msg
        data = json.loads(msg.data)
        if data.get("id") == ident:
            return data


def _dialog(h, doc, tab, fid, client, bob=False):
    """Open the dialog of feature `fid`; (status, body)."""
    headers = {"X-Client-Id": client, **(AS_BOB if bob else {})}
    status, raw = h.request("POST", f"/documents/{doc}/tabs/{tab}/features/{fid}/dialog", headers, {})
    return status, json.loads(raw)


def _dialog_close(h, doc, tab, did, client, verb="cancel"):
    status, raw = h.request("POST", f"/documents/{doc}/tabs/{tab}/dialog/{did}/{verb}", {"X-Client-Id": client}, {})
    assert status == 200, raw


async def _until(ok, timeout=20):
    """Wait for the server thread to make `ok()` true."""
    for _ in range(int(timeout / 0.05)):
        if ok():
            return
        await asyncio.sleep(0.05)
    raise AssertionError("timed out")


def test_a_second_opener_of_a_sketch_or_a_dialog_is_refused_naming_the_holder(served):
    h, _, _, doc = served
    dev = {"person": str(h.person), "name": "Dev"}

    async def go():
        async with aiohttp.ClientSession() as s, _ws(s, h, doc, A_CLIENT) as a, _ws(s, h, doc, B_CLIENT, True) as b:
            await _next(a, "hello")
            await _next(b, "hello")
            assert (await _ask(a, doc, "sketch.open", tab="T1", feature="F1"))["type"] == "sketch.opened"
            got = await _ask(b, doc, "sketch.open", tab="T1", feature="F1")
            assert got["type"] == "claimed" and got["for"] == "sketch.open" and got["holder"] == dev
            assert (got["document"], got["workspace"], got["tab"], got["feature"]) == (doc, "main", "T1", "F1")
            status, body = _dialog(h, doc, "T1", "F1", B_CLIENT, bob=True)
            assert status == 409 and body["holder"] == dev and body["type"] == "claimed" and "error" in body
            assert {k: v for k, v in body.items() if k != "error"} == \
                {k: v for k, v in got.items() if k not in ("id", "for")}
            status, body = _dialog(h, doc, "T1", "F2", A_CLIENT)              # A's dialog on the extrude
            assert status == 201, body
            status, refused = _dialog(h, doc, "T1", "F2", B_CLIENT, bob=True)
            assert status == 409 and refused["holder"] == dev and refused["feature"] == "F2"
            new = await _ask(b, doc, "sketch.open", tab="T1", plane={"kind": "std", "name": "Top"})
            assert new["type"] == "sketch.opened", new                         # a new sketch claims nothing
    asyncio.run(asyncio.wait_for(go(), 180))


def test_after_the_holder_closes_the_sketch_or_dialog_another_may_open_it(served):
    h, _, _, doc = served

    async def go():
        async with aiohttp.ClientSession() as s, _ws(s, h, doc, A_CLIENT) as a, _ws(s, h, doc, B_CLIENT, True) as b:
            await _next(a, "hello")
            await _next(b, "hello")
            assert (await _ask(a, doc, "sketch.open", tab="T1", feature="F1"))["type"] == "sketch.opened"
            assert (await _ask(b, doc, "sketch.open", tab="T1", feature="F1"))["type"] == "claimed"
            assert (await _ask(a, doc, "sketch.cancel"))["type"] == "sketch.cancelled"
            assert (await _ask(b, doc, "sketch.open", tab="T1", feature="F1"))["type"] == "sketch.opened"
            assert (await _ask(a, doc, "sketch.open", tab="T1", feature="F4"))["type"] == "sketch.opened"
            assert (await _ask(a, doc, "sketch.commit"))["type"] == "sketch.committed"
            assert (await _ask(b, doc, "sketch.cancel"))["type"] == "sketch.cancelled"
            assert (await _ask(b, doc, "sketch.open", tab="T1", feature="F4"))["type"] == "sketch.opened"
            status, body = _dialog(h, doc, "T1", "F2", A_CLIENT)
            assert status == 201, body
            assert _dialog(h, doc, "T1", "F2", B_CLIENT, bob=True)[0] == 409
            _dialog_close(h, doc, "T1", body["dialog"], A_CLIENT)
            assert _dialog(h, doc, "T1", "F2", B_CLIENT, bob=True)[0] == 201
    asyncio.run(asyncio.wait_for(go(), 180))


def test_a_claim_lapses_30_seconds_after_the_holders_socket_closes(served):
    h, server, clock, doc = served
    key = (doc, "main", "T1", "F1")

    async def go():
        async with aiohttp.ClientSession() as s, _ws(s, h, doc, B_CLIENT, True) as b:
            await _next(b, "hello")
            async with _ws(s, h, doc, A_CLIENT) as a:
                await _next(a, "hello")
                assert (await _ask(a, doc, "sketch.open", tab="T1", feature="F1"))["type"] == "sketch.opened"
            await _until(lambda: key in server.claims.held and server.claims.held[key].lapse_at is not None)
            clock.advance(29)
            assert (await _ask(b, doc, "sketch.open", tab="T1", feature="F1"))["type"] == "claimed"
            clock.advance(2)                                                   # 31 s
            assert (await _ask(b, doc, "sketch.open", tab="T1", feature="F1"))["type"] == "sketch.opened"
    asyncio.run(asyncio.wait_for(go(), 180))


def test_the_holder_reconnecting_with_the_same_client_id_at_20_seconds_keeps_the_claim(served):
    h, server, clock, doc = served
    key = (doc, "main", "T1", "F1")

    async def go():
        async with aiohttp.ClientSession() as s, _ws(s, h, doc, B_CLIENT, True) as b:
            await _next(b, "hello")
            async with _ws(s, h, doc, A_CLIENT) as a:
                await _next(a, "hello")
                assert (await _ask(a, doc, "sketch.open", tab="T1", feature="F1"))["type"] == "sketch.opened"
            await _until(lambda: server.claims.held[key].lapse_at is not None)
            clock.advance(20)
            async with _ws(s, h, doc, A_CLIENT) as again:
                await _next(again, "hello")
                await _until(lambda: server.claims.held[key].lapse_at is None)
                clock.advance(20)                                              # 40 s since the close
                got = await _ask(b, doc, "sketch.open", tab="T1", feature="F1")
                assert got["type"] == "claimed" and got["holder"]["name"] == "Dev"
                assert (await _ask(again, doc, "sketch.state"))["type"] == "sketch.state"   # A's sketch is still open
    asyncio.run(asyncio.wait_for(go(), 180))


def test_features_of_the_same_id_in_two_tabs_are_claimed_independently(served):
    h, server, _, doc = served

    async def go():
        async with aiohttp.ClientSession() as s, _ws(s, h, doc, A_CLIENT) as a, _ws(s, h, doc, B_CLIENT, True) as b:
            await _next(a, "hello")
            await _next(b, "hello")
            assert (await _ask(a, doc, "sketch.open", tab="T1", feature="F1"))["type"] == "sketch.opened"
            assert (await _ask(b, doc, "sketch.open", tab="T2", feature="F1"))["type"] == "sketch.opened"
            status, body = _dialog(h, doc, "T2", "F2", B_CLIENT, bob=True)
            assert status == 201, body
            assert _dialog(h, doc, "T1", "F2", A_CLIENT)[0] == 201
        held = {k: c.client for k, c in server.claims.held.items()}
        assert held[(doc, "main", "T1", "F1")] == A_CLIENT and held[(doc, "main", "T2", "F1")] == B_CLIENT
        assert held[(doc, "main", "T1", "F2")] == A_CLIENT and held[(doc, "main", "T2", "F2")] == B_CLIENT
    asyncio.run(asyncio.wait_for(go(), 180))
