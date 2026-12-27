"""Asking for a claim, or taking it over (I4.3, freeshape/hosted/claims.py): a client refused with `claimed` sends
claim.request; the holder answers claim.answer; a grant moves the claim; claim.take succeeds after a refusal or 20 s
after a request nobody answered. The served tests reuse the in-process hosted server of test_hosted_claims, whose
registry runs on a fake clock, so the 20 seconds need no sleeping."""
import asyncio
import json

import aiohttp
import pytest

from freeshape.hosted.claims import TAKE_AFTER, ClaimError, ClaimRegistry
from test_hosted_claims import (A_CLIENT, B_CLIENT, AS_BOB, Clock, _ask, _dialog, _dialog_close, _people, _ws,  # noqa: F401
                                served)
from test_serve_hosted import _next, hosted  # noqa: F401  (hosted is a fixture)

KEY = ("doc", "main", "T1", "F2")


# ---------------------------------------------------------------- the registry alone
def test_a_grant_moves_the_claim_and_the_requester_is_no_longer_a_watcher():
    a, b = _people()
    clock, ended = Clock(), []
    reg = ClaimRegistry(lambda c, why: ended.append((c.client, c.holds, why)), clock=clock)
    reg.claim(KEY, a, "ca")
    reg.watch(KEY, "cb")
    reg.request(KEY, "cb", b)
    reg.answer(KEY, "ca", True)
    assert reg.holds(KEY, "cb") and not reg.holds(KEY, "ca")
    assert reg.held[KEY].watchers == set() and reg.held[KEY].request is None
    assert ended == [("ca", 1, "granted")]
    reg.claim(KEY, b, "cb")                                      # its next open succeeds
    assert reg.release(KEY, "cb") is not None and KEY not in reg.held


def test_a_take_waits_for_20_seconds_unless_the_holder_refused():
    a, b = _people()
    clock, ended = Clock(), []
    reg = ClaimRegistry(lambda c, why: ended.append(why), clock=clock)
    reg.claim(KEY, a, "ca")
    with pytest.raises(ClaimError, match="ask"):
        reg.take(KEY, "cb")
    reg.request(KEY, "cb", b)
    clock.advance(19)
    with pytest.raises(ClaimError, match="2 more seconds"):
        reg.take(KEY, "cb")
    clock.advance(2)
    reg.take(KEY, "cb")
    assert reg.holds(KEY, "cb") and ended == ["taken"]
    reg.request(KEY, "ca", a)                                    # the roles reverse; this time A is refused at once
    reg.answer(KEY, "cb", False)
    reg.take(KEY, "ca")
    assert reg.holds(KEY, "ca")


def test_one_unanswered_request_at_a_time_and_an_unopened_claim_lapses():
    a, b = _people()
    clock = Clock()
    reg = ClaimRegistry(clock=clock)
    reg.claim(KEY, a, "ca")
    reg.request(KEY, "cb", b)
    with pytest.raises(ClaimError, match="already asked"):
        reg.request(KEY, "cc", b)
    with pytest.raises(ClaimError, match="do not hold"):
        reg.answer(KEY, "cb", True)
    reg.answer(KEY, "ca", True)
    clock.advance(31)                                            # B never opened it
    assert reg.holder(KEY) is None


# ---------------------------------------------------------------- served
def test_b_requests_a_grants_and_b_holds_the_claim(served):
    h, server, _, doc = served
    key = (doc, "main", "T1", "F2")

    async def go():
        async with aiohttp.ClientSession() as s, _ws(s, h, doc, A_CLIENT) as a, _ws(s, h, doc, B_CLIENT, True) as b:
            await _next(a, "hello")
            await _next(b, "hello")
            status, opened = _dialog(h, doc, "T1", "F2", A_CLIENT)
            assert status == 201, opened
            assert _dialog(h, doc, "T1", "F2", B_CLIENT, bob=True)[0] == 409
            asked = await _ask(b, doc, "claim.request", tab="T1", feature="F2")
            assert asked["type"] == "claim.asked" and asked["take_after"] == TAKE_AFTER
            got = await _next(a, "claim.requested")
            assert got["by"]["name"] == "bob" and (got["tab"], got["feature"]) == ("T1", "F2")
            answered = await _ask(a, doc, "claim.answer", tab="T1", feature="F2", grant=True)
            assert answered["type"] == "claim.answered" and answered["grant"] is True
            granted = await _next(b, "claim.granted")
            assert granted["holder"]["name"] == "bob" and (granted["tab"], granted["feature"]) == ("T1", "F2")
            assert server.claims.held[key].client == B_CLIENT
            lost = await _next(a, "claim.lost")
            assert lost["by"]["name"] == "bob" and lost["discarded"] is True and lost["reason"] == "granted"
            status, body = _dialog(h, doc, "T1", "F2", B_CLIENT, bob=True)         # B's next open succeeds
            assert status == 201, body
            assert _dialog(h, doc, "T1", "F2", A_CLIENT)[0] == 409                 # and A is now the one refused
            _dialog_close(h, doc, "T1", body["dialog"], B_CLIENT)
    asyncio.run(asyncio.wait_for(go(), 180))


def test_a_refusal_lets_the_requester_take_and_so_does_20_seconds_of_silence(served):
    h, server, clock, doc = served

    async def go():
        async with aiohttp.ClientSession() as s, _ws(s, h, doc, A_CLIENT) as a, _ws(s, h, doc, B_CLIENT, True) as b:
            await _next(a, "hello")
            await _next(b, "hello")
            assert (await _ask(a, doc, "sketch.open", tab="T1", feature="F1"))["type"] == "sketch.opened"
            early = await _ask(b, doc, "claim.take", tab="T1", feature="F1")
            assert early["type"] == "error" and "ask" in early["message"]
            assert (await _ask(b, doc, "claim.request", tab="T1", feature="F1"))["type"] == "claim.asked"
            # the card's bare answer form: the holder has exactly one request waiting
            assert (await _ask(a, doc, "claim.answer", grant=False))["grant"] is False
            assert (await _next(b, "claim.refused"))["feature"] == "F1"
            taken = await _ask(b, doc, "claim.take", tab="T1", feature="F1")
            assert taken["type"] == "claim.granted" and taken["how"] == "taken"
            assert server.claims.held[(doc, "main", "T1", "F1")].client == B_CLIENT

            # the take closed A's sketch (I4.4), so A may open another at once
            assert (await _ask(a, doc, "sketch.open", tab="T1", feature="F4"))["type"] == "sketch.opened"
            assert (await _ask(b, doc, "claim.request", tab="T1", feature="F4"))["type"] == "claim.asked"
            clock.advance(19)
            late = await _ask(b, doc, "claim.take", tab="T1", feature="F4")
            assert late["type"] == "error" and late["for"] == "claim.take" and "2 more seconds" in late["message"]
            clock.advance(2)
            assert (await _ask(b, doc, "claim.take", tab="T1", feature="F4"))["type"] == "claim.granted"
    asyncio.run(asyncio.wait_for(go(), 180))


def test_after_a_take_of_a_dialog_the_former_holder_is_told_and_its_unaccepted_depth_is_not_in_the_model(served):
    h, server, clock, doc = served

    async def go():
        async with aiohttp.ClientSession() as s, _ws(s, h, doc, A_CLIENT) as a, _ws(s, h, doc, B_CLIENT, True) as b:
            await _next(a, "hello")
            await _next(b, "hello")
            status, body = _dialog(h, doc, "T1", "F2", A_CLIENT)
            assert status == 201, body
            did, depth = body["dialog"], body["values"]["depth"]
            assert depth != 80
            status, raw = await asyncio.get_running_loop().run_in_executor(
                None, lambda: h.request("POST", f"/documents/{doc}/tabs/T1/dialog/{did}/update",
                                        {"X-Client-Id": A_CLIENT}, {"values": {"depth": 80}}))
            assert status == 200, raw
            assert (await _ask(b, doc, "claim.request", tab="T1", feature="F2"))["type"] == "claim.asked"
            clock.advance(21)
            assert (await _ask(b, doc, "claim.take", tab="T1", feature="F2"))["type"] == "claim.granted"
            lost = await _next(a, "claim.lost")
            assert lost["discarded"] is True and lost["reason"] == "taken" and lost["by"]["name"] == "bob"
            assert lost["feature"] == "F2"
            loop = asyncio.get_running_loop()
            for verb in ("update", "accept"):                      # A's dialog is gone
                status, raw = await loop.run_in_executor(
                    None, lambda: h.request("POST", f"/documents/{doc}/tabs/T1/dialog/{did}/{verb}",
                                            {"X-Client-Id": A_CLIENT}, {"values": {"depth": 80}} if verb == "update" else {}))
                assert status == 404, (verb, raw)
            status, body = _dialog(h, doc, "T1", "F2", B_CLIENT, bob=True)
            assert status == 201, body
            assert body["values"]["depth"] == depth                # the model never saw 80
            _dialog_close(h, doc, "T1", body["dialog"], B_CLIENT)
    asyncio.run(asyncio.wait_for(go(), 180))


def test_a_taken_sketch_says_it_was_not_discarded_and_its_holders_session_is_closed(served):
    h, server, clock, doc = served

    async def go():
        async with aiohttp.ClientSession() as s, _ws(s, h, doc, A_CLIENT) as a, _ws(s, h, doc, B_CLIENT, True) as b:
            await _next(a, "hello")
            await _next(b, "hello")
            assert (await _ask(a, doc, "sketch.open", tab="T1", feature="F1"))["type"] == "sketch.opened"
            assert (await _ask(b, doc, "claim.request", tab="T1", feature="F1"))["type"] == "claim.asked"
            clock.advance(21)
            assert (await _ask(b, doc, "claim.take", tab="T1", feature="F1"))["type"] == "claim.granted"
            lost = await _next(a, "claim.lost")
            assert lost["discarded"] is False and lost["reason"] == "taken"
            assert lost["committed"] is False                    # I4.4: unchanged, so no Microversion was made
            for kind in ("sketch.commit", "sketch.state", "sketch.cancel"):     # I4.4: its session was closed
                refused = await _ask(a, doc, kind)
                assert refused["type"] == "error" and "no sketch is open" in refused["message"], (kind, refused)
            assert server.claims.held[(doc, "main", "T1", "F1")].client == B_CLIENT      # A's cancel took nothing
    asyncio.run(asyncio.wait_for(go(), 180))


def test_a_viewer_may_not_ask_or_take_and_folder_mode_answers_unknown(served):
    h, server, clock, doc = served
    viewer = "viewer@example.test"
    h.grant(viewer, "view")

    async def go():
        async with aiohttp.ClientSession() as s, _ws(s, h, doc, A_CLIENT) as a, \
                s.ws_connect(f"http://127.0.0.1:{h.port}/ws?document={doc}&client=cccccccc1",
                             headers={"X-Dev-Person": viewer}) as v:
            await _next(a, "hello")
            await _next(v, "hello")
            assert (await _ask(a, doc, "sketch.open", tab="T1", feature="F1"))["type"] == "sketch.opened"
            for kind in ("claim.request", "claim.take"):
                got = await _ask(v, doc, kind, tab="T1", feature="F1")
                assert got["type"] == "error" and "edit access" in got["message"], got
            assert server.claims.held[(doc, "main", "T1", "F1")].request is None
    asyncio.run(asyncio.wait_for(go(), 180))
