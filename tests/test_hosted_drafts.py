"""Sketch drafts (I4.4, freeshape/hosted/drafts.py): under `serve --hosted` an open sketch is written to sketch_draft
1 s after a burst of changes (5 s at most while it keeps changing). When the claim ends without the holder's commit
(taken over, lapsed) the sketch is committed as one Microversion by the holder and the draft deleted. After a restart
the next sketch.open restores the draft and says so. The served tests run an in-process server over the Hosted
fixture of test_serve_hosted, with the fake claims clock of test_hosted_claims; the draft timer keeps its defaults."""
import asyncio
import json
import threading
import uuid

import aiohttp
import pytest

from freeshape import serve as SV
from freeshape.hosted import config as HC
from freeshape.hosted import db
from freeshape.hosted.drafts import DraftTimer, new_key
from freeshape.hosted.identity import Resolver
from test_hosted_claims import A_CLIENT, B_CLIENT, BOB, Clock, _ask, _until, _ws
from test_serve_hosted import _next, hosted  # noqa: F401  (hosted is a fixture)

LINE = {"shape": "line", "picks": [[3.0, 4.0], [33.0, 24.0]]}
TOP = {"kind": "std", "name": "Top"}


def _start(h):
    """A hosted server on the fixture's database, its claims on a fake clock, with the Bracket open."""
    backend = SV._HostedBackend(h.dsn, h.s3, host_id="host-a")
    server = SV.make_server(None, 0, hosted=backend, identity=Resolver("dev", dev_email=HC.DEV_EMAIL, dev_name="Dev"))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    assert server.wait_started(30)
    h.port = server.port
    clock = Clock()
    server.claims.clock = clock
    status, body = h.request("POST", f"/documents/{h.document}/open")
    assert status == 200, body
    return server, thread, clock


@pytest.fixture
def served(hosted):
    """(the Hosted fixture, start: a function that makes a server and returns (server, thread, clock))."""
    hosted.grant(BOB, "edit")
    made = []

    def start():
        made.append(_start(hosted))
        return made[-1]
    yield hosted, start
    for server, thread, _ in reversed(made):
        SV.close_all(server)
        thread.join(30)


def _drafts(h):
    """{feature: (tab, person, data)} of the Bracket's drafts."""
    with db.connect(h.dsn) as conn:
        rows = conn.execute("SELECT tab, feature, person, data FROM sketch_draft WHERE document = %s",
                            (h.document,)).fetchall()
    return {f: (t, p, json.loads(d)) for t, f, p, d in rows}


def _last_microversion(h):
    """(person, ops) of the Bracket's newest Microversion."""
    with db.connect(h.dsn) as conn:
        return conn.execute("SELECT person, ops FROM microversion WHERE document = %s ORDER BY created DESC LIMIT 1",
                            (h.document,)).fetchone()


# ---------------------------------------------------------------- the timer alone
def test_the_timer_writes_a_second_after_a_burst_and_every_five_seconds_while_changes_go_on():
    fired = []

    async def go():
        loop = asyncio.get_running_loop()
        began = loop.time()
        t = DraftTimer(lambda: fired.append(loop.time() - began), interval=1.0, burst=0.3)
        for _ in range(16):                                  # a change every 0.1 s for 1.5 s: one long burst
            t.touch()
            await asyncio.sleep(0.1)
        await asyncio.sleep(0.6)
    asyncio.run(go())
    assert len(fired) == 2, fired                            # at the interval, then 0.3 s after the last change
    assert 0.9 <= fired[0] <= 1.3 and fired[1] >= 1.7, fired


def test_a_new_sketch_draft_key_names_its_plane_and_client():
    a, b = new_key(TOP, "c1"), new_key({"name": "Top", "kind": "std"}, "c2")
    assert a.startswith("new:") and a.endswith(":c1")
    assert a.rsplit(":", 1)[0] == b.rsplit(":", 1)[0]       # the same plane, however its keys are ordered
    assert new_key({"kind": "std", "name": "Front"}, "c1") != a


# ---------------------------------------------------------------- served
def test_a_line_added_to_an_open_sketch_is_in_its_draft_within_2_seconds(served):
    h, start = served
    start()
    doc = str(h.document)

    async def go():
        async with aiohttp.ClientSession() as s, _ws(s, h, doc, A_CLIENT) as a:
            await _next(a, "hello")
            assert (await _ask(a, doc, "sketch.open", tab="T1", feature="F1"))["type"] == "sketch.opened"
            changed = await _ask(a, doc, "sketch.add", **LINE)
            assert changed["type"] == "sketch.changed", changed
            line = changed["made"]["entities"][0]
            await _until(lambda: "F1" in _drafts(h) and line in _drafts(h)["F1"][2]["sketch"]["entities"], 2)
            tab, person, data = _drafts(h)["F1"]
            assert tab == "T1" and person == h.person
            assert data["sketch"] == changed["sketch"] and data["plane"] == changed["plane"]
    asyncio.run(asyncio.wait_for(go(), 180))


def test_a_take_over_commits_the_holders_sketch_as_their_microversion_before_the_taker_opens_it(served):
    h, start = served
    server, _, clock = start()
    doc = str(h.document)

    async def go():
        async with aiohttp.ClientSession() as s, _ws(s, h, doc, A_CLIENT) as a, _ws(s, h, doc, B_CLIENT, True) as b:
            await _next(a, "hello")
            await _next(b, "hello")
            assert (await _ask(a, doc, "sketch.open", tab="T1", feature="F1"))["type"] == "sketch.opened"
            changed = await _ask(a, doc, "sketch.add", **LINE)
            line = changed["made"]["entities"][0]
            assert (await _ask(b, doc, "claim.request", tab="T1", feature="F1"))["type"] == "claim.asked"
            clock.advance(21)
            taken = await _ask(b, doc, "claim.take", tab="T1", feature="F1")
            assert taken["type"] == "claim.granted" and taken["how"] == "taken"
            person, ops = _last_microversion(h)                  # committed by the time the take is answered
            assert person == h.person and [o["op"] for o in ops] == ["replace_feature"]
            assert line in ops[0]["feature"]["params"]["sketch"]["entities"]
            lost = await _next(a, "claim.lost")
            assert lost["discarded"] is False and lost["committed"] is True and lost["reason"] == "taken"
            gone = await _ask(a, doc, "sketch.state")             # A's session was closed
            assert gone["type"] == "error" and "no sketch is open" in gone["message"]
            opened = await _ask(b, doc, "sketch.open", tab="T1", feature="F1")
            assert opened["type"] == "sketch.opened" and line in opened["sketch"]["entities"]
            assert "restored" not in opened and "F1" not in _drafts(h)
    asyncio.run(asyncio.wait_for(go(), 180))


def test_a_lapse_commits_the_holders_sketch_the_same_way(served):
    h, start = served
    server, _, clock = start()
    doc = str(h.document)
    key = (doc, "main", "T1", "F1")

    async def go():
        async with aiohttp.ClientSession() as s, _ws(s, h, doc, B_CLIENT, True) as b:
            await _next(b, "hello")
            async with _ws(s, h, doc, A_CLIENT) as a:
                await _next(a, "hello")
                assert (await _ask(a, doc, "sketch.open", tab="T1", feature="F1"))["type"] == "sketch.opened"
                line = (await _ask(a, doc, "sketch.add", **LINE))["made"]["entities"][0]
            await _until(lambda: key in server.claims.held and server.claims.held[key].lapse_at is not None)
            clock.advance(31)
            opened = await _ask(b, doc, "sketch.open", tab="T1", feature="F1")
            assert opened["type"] == "sketch.opened" and line in opened["sketch"]["entities"]
            person, ops = _last_microversion(h)
            assert person == h.person and [o["op"] for o in ops] == ["replace_feature"]
            assert "F1" not in _drafts(h)
    asyncio.run(asyncio.wait_for(go(), 180))


def test_after_a_restart_the_reopened_sketch_restores_its_draft_and_says_so(served):
    h, start = served
    first, _, _ = start()
    doc = str(h.document)
    lines = {}

    async def draw():                                        # A edits F1; B draws a new sketch on Top
        async with aiohttp.ClientSession() as s, _ws(s, h, doc, A_CLIENT) as a, _ws(s, h, doc, B_CLIENT, True) as b:
            await _next(a, "hello")
            await _next(b, "hello")
            assert (await _ask(a, doc, "sketch.open", tab="T1", feature="F1"))["type"] == "sketch.opened"
            lines["F1"] = (await _ask(a, doc, "sketch.add", **LINE))["made"]["entities"][0]
            assert (await _ask(b, doc, "sketch.open", tab="T1", plane=TOP))["type"] == "sketch.opened"
            lines["new"] = (await _ask(b, doc, "sketch.add", **LINE))["made"]["entities"][0]
            await _until(lambda: "F1" in _drafts(h) and new_key(TOP, B_CLIENT) in _drafts(h), 5)
    asyncio.run(asyncio.wait_for(draw(), 180))

    first.shutdown()                                         # the server stops; no close, so nothing is committed
    first.server_close()
    start()                                                  # a new server object on the same database

    async def reopen():
        async with aiohttp.ClientSession() as s, _ws(s, h, doc, A_CLIENT) as a:
            await _next(a, "hello")
            opened = await _ask(a, doc, "sketch.open", tab="T1", feature="F1")
            assert opened["type"] == "sketch.opened", opened
            assert lines["F1"] in opened["sketch"]["entities"] and opened["can_undo"] is True
            assert opened["restored"]["by"] == {"person": str(h.person), "name": "Dev"}
            assert opened["restored"]["updated"].endswith("Z")
            undone = await _ask(a, doc, "sketch.undo")       # undo goes back to the sketch as stored
            assert lines["F1"] not in undone["sketch"]["entities"]
            assert (await _ask(a, doc, "sketch.redo"))["type"] == "sketch.changed"
            assert (await _ask(a, doc, "sketch.commit"))["type"] == "sketch.committed"
            # B's new-sketch draft is offered to the next new sketch on Top (here A's), which takes it over
            new = await _ask(a, doc, "sketch.open", tab="T1", plane=TOP)
            assert new["type"] == "sketch.opened" and lines["new"] in new["sketch"]["entities"]
            assert new["restored"]["by"]["name"] == "bob"
            assert set(_drafts(h)) == {new_key(TOP, A_CLIENT)}
            assert (await _ask(a, doc, "sketch.cancel"))["type"] == "sketch.cancelled"
            assert _drafts(h) == {}                          # cancel keeps no draft
    asyncio.run(asyncio.wait_for(reopen(), 180))


def test_sketch_commit_deletes_the_draft(served):
    h, start = served
    start()
    doc = str(h.document)

    async def go():
        async with aiohttp.ClientSession() as s, _ws(s, h, doc, A_CLIENT) as a:
            await _next(a, "hello")
            assert (await _ask(a, doc, "sketch.open", tab="T1", feature="F1"))["type"] == "sketch.opened"
            await _ask(a, doc, "sketch.add", **LINE)
            await _until(lambda: "F1" in _drafts(h), 5)
            assert (await _ask(a, doc, "sketch.commit"))["type"] == "sketch.committed"
            assert "F1" not in _drafts(h)
            await asyncio.sleep(1.5)                             # no write of the old timer comes after it
            assert "F1" not in _drafts(h)
    asyncio.run(asyncio.wait_for(go(), 180))


def test_drafts_are_keyed_by_the_workspace_id_of_the_session(served):
    h, start = served
    start()
    doc = str(h.document)

    async def go():
        async with aiohttp.ClientSession() as s, _ws(s, h, doc, A_CLIENT) as a:
            await _next(a, "hello")
            assert (await _ask(a, doc, "sketch.open", tab="T1", feature="F1"))["type"] == "sketch.opened"
            await _ask(a, doc, "sketch.add", **LINE)
            await _until(lambda: "F1" in _drafts(h), 5)
    asyncio.run(asyncio.wait_for(go(), 180))
    with db.connect(h.dsn) as conn:
        ws = conn.execute("SELECT d.workspace FROM sketch_draft d JOIN workspace w ON w.id = d.workspace "
                          "WHERE d.document = %s AND w.name = 'main'", (h.document,)).fetchone()
    assert ws is not None and isinstance(ws[0], uuid.UUID)


def test_a_clients_close_commits_its_own_open_sketch_and_leaves_the_others_open(served):
    h, start = served
    server, _, _ = start()
    doc = str(h.document)

    def close_a():
        status, raw = h.request("POST", f"/documents/{doc}/close", {"X-Client-Id": A_CLIENT}, None)
        return status, json.loads(raw)

    async def go():
        async with aiohttp.ClientSession() as s, _ws(s, h, doc, A_CLIENT) as a, _ws(s, h, doc, B_CLIENT, True) as b:
            await _next(a, "hello")
            await _next(b, "hello")
            assert (await _ask(a, doc, "sketch.open", tab="T1", feature="F1"))["type"] == "sketch.opened"
            line = (await _ask(a, doc, "sketch.add", **LINE))["made"]["entities"][0]
            assert (await _ask(b, doc, "sketch.open", tab="T1", feature="F4"))["type"] == "sketch.opened"
            bline = (await _ask(b, doc, "sketch.add", **LINE))["made"]["entities"][0]
            status, body = await asyncio.get_running_loop().run_in_executor(None, close_a)
            assert status == 200 and body == {"closed": False, "open_for_others": True}, body
            person, ops = _last_microversion(h)                  # committed by the time the close answers
            assert person == h.person and [o["op"] for o in ops] == ["replace_feature"]
            assert ops[0]["feature"]["id"] == "F1" and line in ops[0]["feature"]["params"]["sketch"]["entities"]
            assert "F1" not in _drafts(h)
            assert doc in server.docs                            # B's session and sketch are untouched
            state = await _ask(b, doc, "sketch.state")
            assert state["type"] == "sketch.state" and state["feature"] == "F4"
            assert bline in state["sketch"]["entities"]
            assert (await _ask(b, doc, "sketch.commit"))["type"] == "sketch.committed"
    asyncio.run(asyncio.wait_for(go(), 180))
