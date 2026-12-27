"""POST /documents/<id>/close under --hosted: one client's close ends only that client's stake (claims, presence,
dialogs, sketches); the session closes when no other client is on it, and stays open for the rest. Served tests over
the `served` fixture of test_hosted_claims (the Bracket as T1 and a copy as T2, a dev person and Bob with edit)."""
import asyncio
import json

import aiohttp

from test_hosted_claims import A_CLIENT, AS_BOB, B_CLIENT, _ask, _dialog, _ws, served  # noqa: F401  (served is a fixture)
from test_serve_hosted import EDIT, _next, hosted  # noqa: F401  (a fixture 'served' needs)


def _close(h, doc, client, bob=False, body=None):
    headers = {**({"X-Client-Id": client} if client else {}), **(AS_BOB if bob else {})}
    status, raw = h.request("POST", f"/documents/{doc}/close", headers, body)
    return status, json.loads(raw)


async def _quiet(ws, seconds=1.0):
    """The messages `ws` gets in `seconds`; none may be `closed`."""
    got = []
    try:
        while True:
            msg = await asyncio.wait_for(ws.receive(), seconds)
            assert msg.type == aiohttp.WSMsgType.TEXT, msg
            got.append(json.loads(msg.data))
    except asyncio.TimeoutError:
        pass
    assert not [m for m in got if m["type"] == "closed"], got
    return got


async def _still_works(h, ws, doc, rev_from=None):
    status, body = h.request("GET", f"/documents/{doc}/tabs/T1/outputs")
    assert status == 200 and body[:4] == b"FSW1"
    await ws.send_json({"type": "edit", "id": 4242, "document": doc, "tab": "T1", "edit": EDIT})
    while True:
        msg = await _next(ws, "edited")
        if msg.get("id") == 4242:
            return


def _two_clients(served, bob):
    h, server, _, doc = served

    async def go():
        async with aiohttp.ClientSession() as s, _ws(s, h, doc, A_CLIENT) as a, _ws(s, h, doc, B_CLIENT, bob) as b:
            await _next(a, "hello")
            await _next(b, "hello")
            status, body = await asyncio.get_running_loop().run_in_executor(None, _close, h, doc, A_CLIENT)
            assert status == 200 and body == {"closed": False, "open_for_others": True}, body
            assert doc in server.docs
            await _quiet(b)
            await _still_works(h, b, doc)
            status, body = await asyncio.get_running_loop().run_in_executor(None, _close, h, doc, B_CLIENT, bob)
            assert (status, body) == (200, {"closed": True})
            assert doc not in server.docs
        status, _ = h.request("POST", f"/documents/{doc}/open")                  # a third reopen works
        assert status == 200
    asyncio.run(asyncio.wait_for(go(), 180))


def test_one_of_two_clients_of_the_same_person_closing_leaves_the_session_open(served):
    _two_clients(served, bob=False)


def test_one_of_two_people_closing_leaves_the_session_open(served):
    _two_clients(served, bob=True)


def test_the_closers_claim_is_released_and_its_presence_leaves(served):
    h, server, _, doc = served

    async def go():
        async with aiohttp.ClientSession() as s, _ws(s, h, doc, A_CLIENT) as a, _ws(s, h, doc, B_CLIENT, True) as b:
            await _next(a, "hello")
            await _next(b, "hello")
            assert (await _ask(a, doc, "sketch.open", tab="T1", feature="F1"))["type"] == "sketch.opened"
            assert (await _ask(b, doc, "sketch.open", tab="T1", feature="F1"))["type"] == "claimed"
            status, body = _dialog(h, doc, "T1", "F2", A_CLIENT)
            assert status == 201, body
            assert _dialog(h, doc, "T1", "F2", B_CLIENT, bob=True)[0] == 409
            loop = asyncio.get_running_loop()
            status, body = await loop.run_in_executor(None, _close, h, doc, A_CLIENT)
            assert body == {"closed": False, "open_for_others": True}
            assert not any(c.client == A_CLIENT for c in server.claims.held.values())
            assert (await _ask(b, doc, "sketch.open", tab="T1", feature="F1"))["type"] == "sketch.opened"
            assert _dialog(h, doc, "T1", "F2", B_CLIENT, bob=True)[0] == 201
            assert [e.client for e in server._presence._sessions.get(doc, {}).values()] == [B_CLIENT]
            assert not server.clients.get(A_CLIENT).data.get("dialogs")
    asyncio.run(asyncio.wait_for(go(), 180))


def test_a_client_with_an_open_sketch_but_no_socket_keeps_the_session_open(served):
    h, server, _, doc = served

    async def go():
        async with aiohttp.ClientSession() as s, _ws(s, h, doc, A_CLIENT) as a:
            await _next(a, "hello")
            async with _ws(s, h, doc, B_CLIENT, True) as b:
                await _next(b, "hello")
                assert (await _ask(b, doc, "sketch.open", tab="T1", feature="F1"))["type"] == "sketch.opened"
            loop = asyncio.get_running_loop()
            status, body = await loop.run_in_executor(None, _close, h, doc, A_CLIENT)
            assert body == {"closed": False, "open_for_others": True} and doc in server.docs
    asyncio.run(asyncio.wait_for(go(), 180))


def test_a_close_without_a_client_id_closes_the_session_as_before(served):
    h, server, _, doc = served

    async def go():
        async with aiohttp.ClientSession() as s, _ws(s, h, doc, A_CLIENT) as a:
            await _next(a, "hello")
            status, body = await asyncio.get_running_loop().run_in_executor(None, _close, h, doc, None)
            assert (status, body) == (200, {"closed": True}) and doc not in server.docs
            assert (await _next(a, "closed"))["document"] == doc
    asyncio.run(asyncio.wait_for(go(), 180))


def test_the_last_client_closing_closes_it_and_the_idle_close_still_ends_a_left_open_session(served):
    h, server, _, doc = served

    async def go():
        async with aiohttp.ClientSession() as s, _ws(s, h, doc, A_CLIENT) as a:
            await _next(a, "hello")
            status, body = await asyncio.get_running_loop().run_in_executor(None, _close, h, doc, A_CLIENT)
            assert (status, body) == (200, {"closed": True}) and doc not in server.docs
        status, _ = h.request("POST", f"/documents/{doc}/open")
        assert status == 200
        async with aiohttp.ClientSession() as s, _ws(s, h, doc, A_CLIENT) as a, _ws(s, h, doc, B_CLIENT, True) as b:
            await _next(a, "hello")
            await _next(b, "hello")
            await asyncio.get_running_loop().run_in_executor(None, _close, h, doc, A_CLIENT)
            assert doc in server.docs
        loop = asyncio.get_running_loop()
        for _ in range(100):                                                     # b went: the idle close ends it
            if doc not in server.docs:
                break
            await loop.run_in_executor(None, server.expire_idle_now)
            await asyncio.sleep(0.1)
        assert doc not in server.docs
    asyncio.run(asyncio.wait_for(go(), 180))
