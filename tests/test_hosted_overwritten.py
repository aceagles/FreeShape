"""Overwrite notices (I3.4, freeshape/hosted/notices.py): a set_param is applied (last writer wins), and when the
value it replaces was set by another person in a Microversion newer than the sender's base revision, that person's
sockets get {"type": "overwritten", ...}. Runs `serve --hosted` on the fixtures of test_serve_hosted; the record and
notice rules alone need no services."""
import asyncio
import functools
import json
import uuid

import aiohttp

from freeshape.hosted import db
from freeshape.hosted.blobs import ObjectBlobStore
from freeshape.hosted.microversions import HostedSession, SetValue
from freeshape.hosted.notices import overwritten
from freeshape.hosted.people import Person
from freeshape.hosted.store_pg import PostgresStore
from test_serve_hosted import _next, hosted  # noqa: F401  (hosted is a fixture)

BOB = "bob@example.test"
A_CLIENT, B_CLIENT = "client-aaaa1111", "client-bbbb2222"


def _depths(h):
    """(depth, depth2) of Extrude F2 of tab T1 as the database's head holds it."""
    s3 = h.s3
    store = PostgresStore(functools.partial(db.connect, h.dsn),
                          ObjectBlobStore(s3.url, s3.bucket, s3.access_key, s3.secret_key), h.document)
    try:
        f2 = next(f for f in json.loads(bytes(store.read_tab("T1")).decode("utf-8"))["features"] if f["id"] == "F2")
    finally:
        store.close()
    return f2["params"]["depth"], f2["params"]["depth2"]


def _set(h, doc, key, value, base, person=None, client=A_CLIENT):
    """set_param F2 `key` = `value` over HTTP on base revision `base`, as `person` (an email; None: the owner)."""
    headers = {"X-Client-Id": client, "X-Base-Revision": str(base)}
    if person is not None:
        headers["X-Dev-Person"] = person
    status, raw = h.request("POST", f"/documents/{doc}/tabs/T1/edit", headers,
                            {"op": "set_param", "feature": "F2", "key": key, "value": value})
    assert status == 200, raw


async def _drain(ws, t):
    """Every message on `ws` up to the pong for a ping sent now. An edit's HTTP reply comes after its notices are
    sent, so a notice for it is among these."""
    await ws.send_json({"type": "ping", "t": t})
    got = []
    while True:
        msg = await asyncio.wait_for(ws.receive(), 60)
        assert msg.type == aiohttp.WSMsgType.TEXT, msg
        data = json.loads(msg.data)
        if data.get("type") == "pong" and data.get("t") == t:
            return got
        got.append(data)


def _notices(msgs):
    return [m for m in msgs if m.get("type") == "overwritten"]


def _revision(msgs):
    """T1's revision in the last `changed` of `msgs`."""
    return [m for m in msgs if m.get("type") == "changed"][-1]["revisions"]["T1"]


async def _start(h):
    """Start the server, open the Bracket, give Bob edit; (doc, Bob's id, the session, A's socket, T1's revision)."""
    h.start()
    doc = str(h.document)
    assert h.request("POST", f"/documents/{doc}/open")[0] == 200
    for _ in range(1200):                # I3.2: the tabs load after the open; the hello gives T1's revision once loaded
        if all(t["state"] != "loading" for t in json.loads(h.request("GET", f"/documents/{doc}/tabs")[1])["tabs"]):
            break
        await asyncio.sleep(0.1)
    bob = h.grant(BOB, "edit")
    s = aiohttp.ClientSession()
    a = await s.ws_connect(f"http://127.0.0.1:{h.port}/ws?document={doc}&client=aaaaaaaa1")
    hello = await _next(a, "hello")
    r0 = next(t["revision"] for t in hello["tabs"] if t["id"] == "T1")
    return doc, bob, s, a, r0


def test_a_stale_overwrite_applies_and_tells_the_person_whose_value_it_replaced(hosted):
    async def go():
        doc, bob, s, a, r0 = await _start(hosted)
        try:
            _set(hosted, doc, "depth", 20, r0)                               # A
            r_a = _revision(await _drain(a, 1))
            assert r_a > r0
            _set(hosted, doc, "depth", 30, r0, BOB, B_CLIENT)                # B has not seen A's edit
            got = _notices(await _drain(a, 2))
        finally:
            await a.close()
            await s.close()
        assert got == [{"type": "overwritten", "document": doc, "workspace": "main", "tab": "T1", "feature": "F2",
                        "key": "depth", "by": {"person": str(bob), "name": "bob"}, "value": 30, "was": 20}]
    asyncio.run(go())
    assert _depths(hosted)[0] == 30


def test_no_notice_for_a_base_at_or_after_the_edit_or_for_replacing_your_own_value(hosted):
    async def go():
        doc, _, s, a, r0 = await _start(hosted)
        try:
            _set(hosted, doc, "depth", 20, r0)                               # A
            r_a = _revision(await _drain(a, 1))
            _set(hosted, doc, "depth", 30, r_a, BOB, B_CLIENT)               # B saw A's edit: at it
            at = await _drain(a, 2)
            r_b = _revision(at)
            _set(hosted, doc, "depth", 25, r_b)                              # A, after B's edit
            after = await _drain(a, 3)
            r_a2 = _revision(after)
            _set(hosted, doc, "depth", 35, r_a2 + 5, BOB, B_CLIENT)          # B, a base after A's edit
            later = await _drain(a, 4)
            _set(hosted, doc, "depth", 45, r0, BOB, B_CLIENT)                # B over B's own value, a stale base
            own = await _drain(a, 5)
        finally:
            await a.close()
            await s.close()
        assert _notices(at) == _notices(after) == _notices(later) == _notices(own) == []
    asyncio.run(go())
    assert _depths(hosted)[0] == 45


def test_no_notice_for_another_key_of_the_same_feature(hosted):
    async def go():
        doc, _, s, a, r0 = await _start(hosted)
        try:
            _set(hosted, doc, "depth", 20, r0)                               # A
            await _drain(a, 1)
            _set(hosted, doc, "depth2", 12, r0, BOB, B_CLIENT)               # B, stale, another key
            got = _notices(await _drain(a, 2))
        finally:
            await a.close()
            await s.close()
        assert got == []
    asyncio.run(go())
    assert _depths(hosted) == (20, 12)


# ---------------------------------------------------------------- the record and notice rules, no services
def _bare_session():
    s = HostedSession.__new__(HostedSession)             # only set_values and pending_sets are used
    s.set_values, s.pending_sets = {}, []
    return s


def test_a_batch_records_each_key_a_nested_key_is_a_list_and_replace_feature_drops_the_feature():
    s = _bare_session()
    a, b = Person(uuid.uuid4(), "a@x.test", "A"), Person(uuid.uuid4(), "b@x.test", "B")
    s.pending_sets = s._record_sets("T1", [{"op": "set_param", "feature": "F2", "key": ["end", "upto"], "value": 1},
                                           {"op": "set_param", "feature": "F2", "key": "depth", "value": 2}], a.id)
    assert overwritten(s, None, 4, a) == []
    assert s.set_values[("T1", "F2", ("end", "upto"))] == SetValue(a.id, 1, 4)
    s.pending_sets = s._record_sets("T1", [{"op": "set_param", "feature": "F2", "key": ["end", "upto"], "value": 9},
                                           {"op": "set_param", "feature": "F2", "key": ["end", "upto"], "value": 8}],
                                    b.id)
    got = overwritten(s, 3, 5, b)
    assert got == [(a.id, {"type": "overwritten", "tab": "T1", "feature": "F2", "key": ["end", "upto"],
                           "by": {"person": str(b.id), "name": "B"}, "value": 9, "was": 1})]   # 8 replaced B's own
    s._record_sets("T1", [{"op": "rename_feature", "feature": "F2", "name": "Boss"}], a.id)
    assert len([k for k in s.set_values if k[1] == "F2"]) == 2         # a rename leaves the values' setters
    s._record_sets("T1", [{"op": "replace_feature", "feature": {"id": "F2", "params": {}}}], a.id)
    assert not [k for k in s.set_values if k[1] == "F2"]               # a replaced feature: nobody's values now
