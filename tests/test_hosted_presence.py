"""Presence on the server (I3.5, freeshape/hosted/presence.py): who is in a Workspace, their tab and selection, sent
to every socket of that Workspace on join, leave and change; a client's changes are limited to 10 a second."""
import asyncio
import json
import time
import uuid

import aiohttp

from freeshape.hosted import presence as P
from freeshape.hosted.people import Person
from test_serve_hosted_workspaces import add_workspace
from test_serve_hosted import _next, hosted  # noqa: F401  (hosted is a fixture)

BOB = "bob@example.test"
AS_BOB = {"X-Dev-Person": BOB}


def _open(h):
    doc = str(h.document)
    assert h.request("POST", f"/documents/{doc}/open")[0] == 200
    return doc


async def _presence(ws, timeout=20):
    return await _next(ws, "presence", timeout)


async def _until(ws, ok, timeout=20):
    """The first presence on `ws` for which `ok(people)` holds."""
    while True:
        msg = await _presence(ws, timeout)
        if ok(msg["people"]):
            return msg


def _by_name(people):
    return {p["name"]: p for p in people}


def test_colour_is_stable_and_in_the_palette_of_twelve():
    assert len(set(P.PALETTE)) == 12
    ids = [uuid.uuid4() for _ in range(200)]
    assert all(P.colour(i) in P.PALETTE and P.colour(i) == P.colour(str(i)) for i in ids)
    assert len({P.colour(i) for i in ids}) == 12


def test_a_person_with_two_tabs_counts_once_with_clients_2():
    sent = []

    async def send(key, message):
        sent.append(message)

    async def go():
        tasks = []
        pr = P.Presence(send, lambda c: tasks.append(asyncio.ensure_future(c)))
        me = Person(uuid.uuid4(), "a@x.test", "A")
        pr.join("k", object(), me, "c1")
        second = object()
        pr.join("k", second, me, "c2")
        pr.change("k", second, "T2", [{"id": 1}])
        await asyncio.gather(*tasks)
    asyncio.run(go())
    people = sent[-1]["people"]
    assert len(people) == 1 and people[0]["clients"] == 2 and people[0]["tab"] == "T2"


def test_a_and_b_see_each_other_b_changes_its_selection_and_b_leaving_removes_b(hosted):
    hosted.start()
    doc = _open(hosted)
    hosted.grant(BOB, "view")
    url = f"http://127.0.0.1:{hosted.port}/ws?document={doc}"

    async def go():
        async with aiohttp.ClientSession() as s, \
                s.ws_connect(url + "&client=aaaaaaaa1") as a:
            joined = await _until(a, lambda p: len(p) == 1)
            assert joined["document"] == doc and joined["workspace"] == "main"
            async with s.ws_connect(url + "&client=bbbbbbbb1", headers=AS_BOB) as b:
                both = await _until(a, lambda p: len(p) == 2)
                assert "bob" in _by_name(both["people"])
                mine = await _until(b, lambda p: len(p) == 2)
                for msg in (both, mine):
                    assert len(msg["people"]) == 2
                    assert all(set(p) == {"person", "name", "colour", "clients", "tab", "selection"}
                               for p in msg["people"])
                    assert all(p["clients"] == 1 and p["colour"] in P.PALETTE for p in msg["people"])
                pick = {"kind": "face", "id": "F3.2"}
                await b.send_json({"type": "presence", "document": doc, "tab": "T1", "selection": [pick]})
                seen = await _until(a, lambda p: _by_name(p).get("bob", {}).get("selection") == [pick])
                bob = _by_name(seen["people"])["bob"]
                assert bob["tab"] == "T1"
            gone = await _until(a, lambda p: len(p) == 1)
            assert "bob" not in _by_name(gone["people"])
    asyncio.run(asyncio.wait_for(go(), 120))


def test_fifty_messages_in_a_second_make_at_most_eleven_pushes_and_the_last_wins(hosted):
    hosted.start()
    doc = _open(hosted)
    hosted.grant(BOB, "view")
    url = f"http://127.0.0.1:{hosted.port}/ws?document={doc}"

    async def go():
        async with aiohttp.ClientSession() as s, \
                s.ws_connect(url + "&client=aaaaaaaa1") as a, \
                s.ws_connect(url + "&client=bbbbbbbb1", headers=AS_BOB) as b:
            await _until(a, lambda p: len(p) == 2)           # both joined; the joins are not counted below
            await asyncio.sleep(0.5)
            for _ in range(2):                               # drain what the joins left queued
                try:
                    await asyncio.wait_for(_presence(a), 0.3)
                except asyncio.TimeoutError:
                    break
            pushes = []

            async def reader():
                while True:
                    msg = json.loads((await a.receive()).data)
                    if msg.get("type") == "presence":
                        pushes.append(msg)
            task = asyncio.ensure_future(reader())
            started = time.monotonic()
            for i in range(50):                              # a tight burst, no pauses
                await b.send_json({"type": "presence", "document": doc, "tab": "T1", "selection": [{"n": i}]})
            sent_in = time.monotonic() - started
            await asyncio.sleep(0.6)
            task.cancel()
            # The limit is 10 a second plus the first push. A slow machine may stretch the burst; the bound follows
            # the measured send time, and is the card's 11 whenever the 50 went out inside one second.
            limit = 11 if sent_in < 1.0 else int(sent_in * 10) + 2
            assert 1 < len(pushes) <= limit, (len(pushes), sent_in)
            assert _by_name(pushes[-1]["people"])["bob"]["selection"] == [{"n": 49}]
    asyncio.run(asyncio.wait_for(go(), 120))


def test_a_socket_on_another_workspace_gets_none_of_it(hosted):
    add_workspace(hosted, "b")
    hosted.start()
    doc = _open(hosted)
    hosted.grant(BOB, "view")
    assert hosted.request("POST", f"/documents/{doc}/open?workspace=b")[0] == 200
    url = f"http://127.0.0.1:{hosted.port}/ws?document={doc}"

    async def go():
        async with aiohttp.ClientSession() as s, \
                s.ws_connect(url + "&workspace=b&client=cccccccc1") as other:
            alone = await _presence(other)
            assert alone["workspace"] == "b" and len(alone["people"]) == 1
            async with s.ws_connect(url + "&client=aaaaaaaa1") as a, \
                    s.ws_connect(url + "&client=bbbbbbbb1", headers=AS_BOB) as b:
                await _until(a, lambda p: len(p) == 2)
                await b.send_json({"type": "presence", "document": doc, "tab": "T1", "selection": [{"n": 1}]})
                await _until(a, lambda p: _by_name(p).get("bob", {}).get("selection") == [{"n": 1}])
            heard = []
            while True:
                try:
                    msg = await asyncio.wait_for(other.receive(), 0.7)
                except asyncio.TimeoutError:
                    break
                heard.append(json.loads(msg.data))
            assert [m for m in heard if m.get("type") == "presence"] == []
    asyncio.run(asyncio.wait_for(go(), 120))


def test_presence_needs_a_subscribed_document_and_a_valid_selection(hosted):
    hosted.start()
    doc = _open(hosted)

    async def go():
        async with aiohttp.ClientSession() as s, \
                s.ws_connect(f"http://127.0.0.1:{hosted.port}/ws?document={doc}&client=aaaaaaaa1") as a:
            await _presence(a)
            await a.send_json({"type": "presence", "document": doc, "tab": "T1", "selection": "all"})
            assert (await _next(a, "error"))["for"] == "presence"
            await a.send_json({"type": "presence", "document": str(uuid.uuid4()), "tab": "T1", "selection": []})
            assert (await _next(a, "error"))["for"] == "presence"
    asyncio.run(asyncio.wait_for(go(), 120))
