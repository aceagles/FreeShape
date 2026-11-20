"""FS-78 (#76): a save with a sketch open writes what the sketch shows, and keeps the autosave of a gone client's sketch.

The save route commits every open sketch of the Document into its tab (as sketch.commit does) and leaves it open, so
the file on disk has the sketch's current state. A sketch kept for the autosave (its client expired) is not in the
saved file, so the save rewrites the autosave instead of removing it."""
import asyncio
import json
import os

import aiohttp
import pytest

from freeshape import autosave as AS

from test_sketch_session import (A, B, RECT, TOP, _ask, _connect, _lines, _open_doc, _post, _run,  # noqa: F401
                                 root)


def _saved_features(r):
    with open(os.path.join(r.folder, "bracket.fshape")) as fh:
        return json.load(fh)["features"]


def _circles(feature):
    return sum(1 for e in feature["params"]["sketch"]["entities"].values() if e["type"] == "circle")


def test_saving_writes_an_open_existing_sketch_and_leaves_it_open(root):
    r = root()
    _open_doc(r)

    async def go():
        async with aiohttp.ClientSession() as s:
            ws = await _connect(s, r)
            before = next(f for f in _saved_features(r) if f["id"] == "F4")
            await _ask(ws, {"type": "sketch.open", "document": r.doc, "tab": "T1", "feature": "F4"})
            await _ask(ws, {"type": "sketch.add", "shape": "circle", "picks": [[0.0, 0.0]], "radius": 3.0})
            await _post(s, r, f"/documents/{r.doc}/save")
            after = next(f for f in _saved_features(r) if f["id"] == "F4")
            assert _circles(after) == _circles(before) + 1
            state = await _ask(ws, {"type": "sketch.state"})
            assert state["type"] == "sketch.state" and state["feature"] == "F4"
            await _ask(ws, {"type": "sketch.add", "shape": "circle", "picks": [[1.0, 1.0]], "radius": 2.0})
            done = await _ask(ws, {"type": "sketch.commit"})
            assert done["type"] == "sketch.committed" and done["feature"] == "F4"
            await _post(s, r, f"/documents/{r.doc}/save")
            assert _circles(next(f for f in _saved_features(r) if f["id"] == "F4")) == _circles(before) + 2
            await ws.close()
    _run(go())


def test_saving_writes_an_open_new_sketch_once_and_its_commit_replaces_it(root):
    r = root()
    _open_doc(r)

    async def go():
        async with aiohttp.ClientSession() as s:
            ws = await _connect(s, r)
            ids = [f["id"] for f in _saved_features(r)]
            await _ask(ws, {"type": "sketch.open", "document": r.doc, "tab": "T1", "plane": TOP})
            await _post(s, r, f"/documents/{r.doc}/save")                  # nothing drawn: nothing written
            assert [f["id"] for f in _saved_features(r)] == ids
            await _ask(ws, {"type": "sketch.add", **RECT})
            await _post(s, r, f"/documents/{r.doc}/save")
            new = [f for f in _saved_features(r) if f["id"] not in ids]
            assert len(new) == 1 and new[0]["name"] == "Sketch 1" and len(_lines(new[0]["params"]["sketch"])) == 4
            state = await _ask(ws, {"type": "sketch.state"})
            assert state["type"] == "sketch.state" and state["feature"] == new[0]["id"]
            await _ask(ws, {"type": "sketch.add", "shape": "circle", "picks": [[0.0, 0.0]], "radius": 4.0})
            done = await _ask(ws, {"type": "sketch.commit"})
            assert done["type"] == "sketch.committed" and done["feature"] == new[0]["id"]
            await _post(s, r, f"/documents/{r.doc}/save")
            again = [f for f in _saved_features(r) if f["id"] not in ids]
            assert [f["id"] for f in again] == [new[0]["id"]] and _circles(again[0]) == 1
            await ws.close()
    _run(go())


def test_a_save_keeps_the_autosave_of_an_expired_clients_sketch(root):
    r = root(client_ttl=0.3)
    _open_doc(r)

    async def go():
        async with aiohttp.ClientSession() as s:
            keeper = await _connect(s, r, B)                      # B holds the Document open and saves
            ws = await _connect(s, r, A)
            await _ask(ws, {"type": "sketch.open", "document": r.doc, "tab": "T1", "plane": TOP})
            await _ask(ws, {"type": "sketch.add", **RECT})
            await ws.close()                                      # A's entry expires; its sketch goes to the autosave
            for _ in range(600):
                if AS.index(r.data).get(r.doc):
                    break
                await asyncio.sleep(0.1)
            else:
                pytest.fail("no autosave was written when the client expired")
            await _post(s, r, f"/documents/{r.doc}/save")
            infos = AS.index(r.data).get(r.doc)
            assert infos, "the save removed the only copy of the expired client's sketch"
            data = json.loads(AS.load(r.data, infos[-1])["tabs"]["T1"].decode("utf-8"))
            new = [f for f in data["features"] if f["name"] == "Sketch 1"]
            assert len(new) == 1 and len(_lines(new[0]["params"]["sketch"])) == 4
            await keeper.close()
    _run(go())
