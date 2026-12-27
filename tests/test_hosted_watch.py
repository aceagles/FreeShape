"""Watchers (I4.2, freeshape/hosted/claims.py): a client refused with `claimed`, or that sends `watch`, is sent the
holder's solved sketch (`watch.sketch`) and dialog previews (`watch.preview`), at most 20 a second per claim, latest
wins. The served tests reuse the in-process hosted server of test_hosted_claims. None of them bounds a count by how
fast the test sends: the bound is the elapsed time of the burst, and the one-second card bound is asserted only for a
burst that took one second or less."""
import asyncio
import json
import time

import aiohttp

from freeshape import sketch as SK
from freeshape import sketch_session as SS
from freeshape.hosted.claims import WATCH_GAP, ClaimRegistry
from test_hosted_claims import (A_CLIENT, B_CLIENT, _ask, _dialog, _dialog_close, _people, _ws,  # noqa: F401
                                served)
from test_serve_hosted import _next, hosted  # noqa: F401  (hosted is a fixture)

TOP = {"kind": "std", "name": "Top"}


async def _drain(ws, quiet=0.4):
    """Every message on `ws` until none comes for `quiet` seconds."""
    out = []
    while True:
        try:
            msg = await asyncio.wait_for(ws.receive(), quiet)
        except asyncio.TimeoutError:
            return out
        assert msg.type == aiohttp.WSMsgType.TEXT, msg
        out.append(json.loads(msg.data))


async def _drag_scenario(h, doc, moves, watch):
    """A opens F1, adds a circle and drags it with `moves` moves sent without waiting for answers; B (when `watch`)
    is refused the sketch and so watches. (what B got, A's drag.end answer, seconds from first move to that answer)."""
    import aiohttp as http
    async with http.ClientSession() as s, _ws(s, h, doc, A_CLIENT) as a, _ws(s, h, doc, B_CLIENT, True) as b:
        await _next(a, "hello")
        await _next(b, "hello")
        assert (await _ask(a, doc, "sketch.open", tab="T1", feature="F1"))["type"] == "sketch.opened"
        if watch:
            assert (await _ask(b, doc, "sketch.open", tab="T1", feature="F1"))["type"] == "claimed"
        made = (await _ask(a, doc, "sketch.add", shape="circle", picks=[[0.0, 0.0]], radius=5))["made"]
        circle = made["entities"][0]
        assert (await _ask(a, doc, "sketch.drag.begin", entity=circle, at=[5, 0]))["type"] == "sketch.drag.begun"
        await _drain(b, 0.2)                                   # the add's watch.sketch, and the rest before the burst
        began = time.monotonic()
        for i in range(moves):
            await a.send_json({"type": "sketch.drag.move", "document": doc, "at": [5 + i * 0.1, 0]})
        end = await _ask(a, doc, "sketch.drag.end")
        took = time.monotonic() - began
        got = [m for m in await _drain(b) if m["type"].startswith("watch.")]
        return got, end, took


def test_100_drag_moves_reach_a_watcher_at_most_20_a_second_and_the_last_is_the_final_sketch(served):
    h, _, _, doc = served
    got, end, took = asyncio.run(asyncio.wait_for(_drag_scenario(h, doc, 100, True), 180))
    assert end["type"] == "sketch.changed"
    assert all(m["type"] == "watch.sketch" and (m["document"], m["workspace"], m["tab"], m["feature"]) ==
               (doc, "main", "T1", "F1") for m in got)
    assert 1 <= len(got) <= took / WATCH_GAP + 2, (len(got), took)
    if took <= 1.0:
        assert len(got) <= 21, (len(got), took)
    last = got[-1]
    assert last["of"] == "sketch.changed" and last["sketch"] == end["sketch"] and last["status"] == end["status"]
    assert all(m["of"] in ("sketch.drag.moved", "sketch.changed") for m in got)


def test_a_preview_update_in_the_holders_dialog_sends_the_watcher_the_preview_revision(served):
    h, _, _, doc = served

    async def go():
        async with aiohttp.ClientSession() as s, _ws(s, h, doc, B_CLIENT, True) as b:
            await _next(b, "hello")
            status, body = _dialog(h, doc, "T1", "F2", A_CLIENT)
            assert status == 201, body
            did, revision = body["dialog"], body["revision"]
            assert _dialog(h, doc, "T1", "F2", B_CLIENT, bob=True)[0] == 409      # refused: B watches
            status, raw = await asyncio.get_running_loop().run_in_executor(
                None, lambda: h.request("POST", f"/documents/{doc}/tabs/T1/dialog/{did}/update",
                                        {"X-Client-Id": A_CLIENT}, {"values": {"depth": 80}}))
            assert status == 200, raw
            n = json.loads(raw)["preview"]
            assert n is not None
            msg = await _next(b, "watch.preview")
            assert msg["preview"] == n and msg["revision"] == revision and msg["ok"] is True
            assert (msg["document"], msg["workspace"], msg["tab"], msg["feature"]) == (doc, "main", "T1", "F2")
            _dialog_close(h, doc, "T1", did, A_CLIENT)
    asyncio.run(asyncio.wait_for(go(), 180))


def test_the_solver_runs_as_often_with_a_watcher_as_without(served, monkeypatch):
    h, _, _, doc = served
    counts = {"solve": 0, "drag_move": 0}
    solve, drag_move = SK.Sketch.solve, SS.SketchSession.drag_move

    def counted_solve(self, *a, **k):
        counts["solve"] += 1
        return solve(self, *a, **k)

    def counted_move(self, *a, **k):
        counts["drag_move"] += 1
        return drag_move(self, *a, **k)
    monkeypatch.setattr(SK.Sketch, "solve", counted_solve)
    monkeypatch.setattr(SS.SketchSession, "drag_move", counted_move)

    async def run(watch):
        """One session, each move answered before the next so none is replaced; the counts it made."""
        import aiohttp as http
        before = dict(counts)
        async with http.ClientSession() as s, _ws(s, h, doc, A_CLIENT) as a, _ws(s, h, doc, B_CLIENT, True) as b:
            await _next(a, "hello")
            await _next(b, "hello")
            assert (await _ask(a, doc, "sketch.open", tab="T1", feature="F1"))["type"] == "sketch.opened"
            if watch:
                assert (await _ask(b, doc, "sketch.open", tab="T1", feature="F1"))["type"] == "claimed"
            circle = (await _ask(a, doc, "sketch.add", shape="circle", picks=[[0.0, 0.0]], radius=5))["made"]["entities"][0]
            await _ask(a, doc, "sketch.drag.begin", entity=circle, at=[5, 0])
            for i in range(10):
                assert (await _ask(a, doc, "sketch.drag.move", at=[5 + i, 0]))["type"] == "sketch.drag.moved"
            await _ask(a, doc, "sketch.drag.end")
            await _ask(a, doc, "sketch.undo")
            assert (await _ask(a, doc, "sketch.cancel"))["type"] == "sketch.cancelled"
            if watch:
                assert any(m["type"] == "watch.sketch" for m in await _drain(b))
        return {k: counts[k] - before[k] for k in counts}

    without = asyncio.run(asyncio.wait_for(run(False), 180))
    with_watcher = asyncio.run(asyncio.wait_for(run(True), 180))
    assert without["drag_move"] == 10 and without["solve"] > 0
    assert with_watcher == without


def test_watch_and_unwatch_by_message_and_a_watcher_is_dropped_when_it_leaves_or_the_claim_ends(served):
    h, server, _, doc = served
    key = (doc, "main", "T1", "F1")

    async def go():
        async with aiohttp.ClientSession() as s, _ws(s, h, doc, A_CLIENT) as a, _ws(s, h, doc, B_CLIENT, True) as b:
            await _next(a, "hello")
            await _next(b, "hello")
            nobody = await _ask(b, doc, "watch", tab="T1", feature="F1")
            assert nobody["type"] == "error" and nobody["for"] == "watch"
            assert (await _ask(a, doc, "sketch.open", tab="T1", feature="F1"))["type"] == "sketch.opened"
            assert (await _ask(a, doc, "watch", tab="T1", feature="F1"))["type"] == "error"       # the holder itself
            got = await _ask(b, doc, "watch", tab="T1", feature="F1")
            assert got["type"] == "watching" and got["holder"]["name"] == "Dev" and got["feature"] == "F1"
            assert server.claims.held[key].watchers == {B_CLIENT}
            await _ask(a, doc, "sketch.add", shape="circle", picks=[[0.0, 0.0]], radius=5)
            assert (await _next(b, "watch.sketch"))["of"] == "sketch.changed"
            assert (await _ask(b, doc, "unwatch", tab="T1", feature="F1"))["type"] == "unwatched"
            assert server.claims.held[key].watchers == set()
            await _ask(b, doc, "watch", tab="T1", feature="F1")
            await b.send_json({"type": "unsubscribe", "document": doc})
            for _ in range(100):
                if not server.claims.held[key].watchers:
                    break
                await asyncio.sleep(0.05)
            assert server.claims.held[key].watchers == set()
            await b.send_json({"type": "subscribe", "document": doc})
            await _next(b, "hello")
            assert (await _ask(b, doc, "watch", tab="T1", feature="F1"))["type"] == "watching"
            assert (await _ask(a, doc, "sketch.cancel"))["type"] == "sketch.cancelled"
            assert key not in server.claims.held
        assert server.claims.held == {}
    asyncio.run(asyncio.wait_for(go(), 180))


def test_a_new_watcher_is_sent_the_holders_current_sketch_before_any_step(served):
    """Refused on sketch.open, or by an explicit watch: B's next message is A's sketch as a watch.sketch."""
    h, _, _, doc = served

    async def go():
        async with aiohttp.ClientSession() as s, _ws(s, h, doc, A_CLIENT) as a, _ws(s, h, doc, B_CLIENT, True) as b:
            await _next(a, "hello")
            await _next(b, "hello")
            opened = await _ask(a, doc, "sketch.open", tab="T1", feature="F1")
            assert opened["type"] == "sketch.opened"
            assert (await _ask(b, doc, "sketch.open", tab="T1", feature="F1"))["type"] == "claimed"
            for how in ("refusal", "watch"):
                if how == "watch":
                    assert (await _ask(b, doc, "unwatch", tab="T1", feature="F1"))["type"] == "unwatched"
                    assert (await _ask(b, doc, "watch", tab="T1", feature="F1"))["type"] == "watching"
                msg = json.loads((await asyncio.wait_for(b.receive(), 20)).data)
                assert msg["type"] == "watch.sketch" and msg["of"] == "sketch.changed", (how, msg)
                assert (msg["document"], msg["workspace"], msg["tab"], msg["feature"]) == (doc, "main", "T1", "F1")
                assert msg["sketch"] == opened["sketch"] and msg["status"] == opened["status"], how
                assert "id" not in msg
    asyncio.run(asyncio.wait_for(go(), 180))


def test_a_watcher_socket_that_closes_stops_watching(served):
    h, server, _, doc = served
    key = (doc, "main", "T1", "F1")

    async def go():
        async with aiohttp.ClientSession() as s, _ws(s, h, doc, A_CLIENT) as a:
            await _next(a, "hello")
            assert (await _ask(a, doc, "sketch.open", tab="T1", feature="F1"))["type"] == "sketch.opened"
            async with _ws(s, h, doc, B_CLIENT, True) as b:
                await _next(b, "hello")
                assert (await _ask(b, doc, "watch", tab="T1", feature="F1"))["type"] == "watching"
                assert server.claims.held[key].watchers == {B_CLIENT}
            for _ in range(100):
                if not server.claims.held[key].watchers:
                    break
                await asyncio.sleep(0.05)
            assert server.claims.held[key].watchers == set()
    asyncio.run(asyncio.wait_for(go(), 180))


def test_the_registry_sends_the_first_at_once_then_one_a_window_with_the_latest_and_stops_when_the_claim_ends():
    a, b = _people()
    ticks, sent = [100.0], []
    reg = ClaimRegistry(deliver=lambda c, w, m: sent.append([x["n"] for x in m]), tick=lambda: ticks[0])
    key = ("d", "main", "T1", "F1")
    c = reg.claim(key, a, "ca")
    assert reg.watch(key, "ca") is None and reg.watch(("d", "main", "T1", "F9"), "cb") is None
    assert reg.watch(key, "cb") is c

    async def go():
        reg.offer(c, "sketch", {"n": 1})
        reg.offer(c, "sketch", {"n": 2})
        reg.offer(c, "sketch", {"n": 3})
        reg.offer(c, "preview", {"n": 4})
        assert sent == [[1]] and c.timer is not None            # n 2 and 3 wait; n 3 replaces n 2
        ticks[0] += WATCH_GAP
        await asyncio.sleep(WATCH_GAP + 0.1)
        assert sent == [[1], [3, 4]] and c.timer is None
        reg.offer(c, "sketch", {"n": 5})                        # inside the window the flush set: held
        assert sent == [[1], [3, 4]] and c.timer is not None
        reg.release(key, "ca")
        assert c.timer is None and c.watchers == set() and c.pending == {}
        await asyncio.sleep(WATCH_GAP + 0.1)
        assert sent == [[1], [3, 4]]
    asyncio.run(go())
