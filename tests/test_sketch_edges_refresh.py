"""FS-78: the model edges an open sketch picks from follow the model.

`sketch.opened` lists the tab's model edges, each with the pick (part id, edge number) that `sketch.use_edge` sends
back. The list used to be captured once, at the open. An edit of the tab while the sketch stayed open (another
client's edit, an undo, a save that commits the open sketch) renumbered the edges, and the next pick was refused:
"picks[0].index: part 'F1/2' has edges: it has 3 (got 7, the first is 1)". Now every rebuild of the tab pushes
`sketch.frame` with the edges as they are, and a pick made from an older list is refused by its revision instead of
being read against the new numbers. Each test builds what it needs, so each passes alone."""
import aiohttp

from freeshape import serve as SV

from test_sketch_session import (A, B, TOP, _ask, _connect, _next, _open_doc, _post, _run, root)  # noqa: F401

LATE = ["F7", "F8"]                    # the bracket's slot cut and chamfer: without them the part has fewer edges


def _last(edges):
    """The pick with the highest edge number in `edges`."""
    return max((e["pick"] for e in edges), key=lambda p: p["index"])


def _flat_line(edges):
    """The pick of a straight edge lying in the sketch plane (one that can be used)."""
    return next(e["pick"] for e in edges if e["height"] < 1e-9 and len(e["points"]) == 2)


async def _edit(s, r, edit, tab="T1"):
    return await _post(s, r, f"/documents/{r.doc}/tabs/{tab}/edit", edit)


def test_an_edit_by_another_client_pushes_the_new_edges_to_the_open_sketch(root):
    r = root()
    _open_doc(r)

    async def go():
        async with aiohttp.ClientSession() as s:
            ws = await _connect(s, r, A)
            other = await _connect(s, r, B)
            op = await _ask(ws, {"type": "sketch.open", "document": r.doc, "tab": "T1", "plane": TOP})
            await _ask(ws, {"type": "sketch.add", "shape": "circle", "picks": [[200.0, 200.0]], "radius": 3.0})
            done = await _ask(other, {"type": "edit", "document": r.doc, "tab": "T1",
                                      "edit": {"op": "delete_features", "ids": LATE}, "base": None})
            assert done["type"] == "edited", done
            got = await _next(ws, "sketch.frame")
            assert got["document"] == r.doc and got["tab"] == "T1" and got["feature"] is None
            assert got["revision"] != op["revision"]
            assert len(got["edges"]) < len(op["edges"]) and _last(got["edges"])["index"] < _last(op["edges"])["index"]
            assert set(got["frame"]) == {"origin", "xdir", "ydir", "normal"}
            # the sketch itself is as it was, and so is what sketch.state answers
            state = await _ask(ws, {"type": "sketch.state"})
            assert state["edges"] == got["edges"] and state["revision"] == got["revision"]
            assert sum(1 for e in state["sketch"]["entities"].values() if e["type"] == "circle") == 1
            assert state["can_undo"] is True
            # a pick from the new list is taken
            used = await _ask(ws, {"type": "sketch.use_edge", "pick": _flat_line(got["edges"]),
                                   "revision": got["revision"]})
            assert used["type"] == "sketch.changed" and used["made"]["reused"] is False, used
            await ws.close()
            await other.close()
    _run(go())


def test_a_pick_from_the_list_before_the_edit_is_refused_by_its_revision(root):
    r = root()
    _open_doc(r)

    async def go():
        async with aiohttp.ClientSession() as s:
            ws = await _connect(s, r)
            op = await _ask(ws, {"type": "sketch.open", "document": r.doc, "tab": "T1", "plane": TOP})
            stale = _flat_line(op["edges"])
            await _edit(s, r, {"op": "delete_features", "ids": LATE})
            got = await _ask(ws, {"type": "sketch.use_edge", "pick": stale, "revision": op["revision"]})
            assert got["type"] == "error" and got["for"] == "sketch.use_edge"
            assert "model has changed" in got["message"], got
            state = await _ask(ws, {"type": "sketch.state"})
            assert state["sketch"]["entities"] == {}                      # nothing was added
            await ws.close()
    _run(go())


def test_undo_and_redo_of_the_model_each_push_the_edges(root):
    r = root()
    _open_doc(r)

    async def go():
        async with aiohttp.ClientSession() as s:
            ws = await _connect(s, r)
            op = await _ask(ws, {"type": "sketch.open", "document": r.doc, "tab": "T1", "plane": TOP})
            await _edit(s, r, {"op": "delete_features", "ids": LATE})
            fewer = await _next(ws, "sketch.frame")
            await _edit(s, r, {"op": "undo"})
            back = await _next(ws, "sketch.frame")
            assert [e["pick"] for e in back["edges"]] == [e["pick"] for e in op["edges"]]
            await _edit(s, r, {"op": "redo"})
            again = await _next(ws, "sketch.frame")
            assert [e["pick"] for e in again["edges"]] == [e["pick"] for e in fewer["edges"]]
            # the highest number of the full list is past the end now: it is the pick the old client sent
            old = await _ask(ws, {"type": "sketch.use_edge", "pick": _last(op["edges"])})
            assert old["type"] == "error" and "has edges" in old["message"]
            await ws.close()
    _run(go())


def test_a_save_that_commits_the_open_sketch_pushes_the_edges_its_rebuild_made(root):
    """The open sketch is the profile of the bracket's extrude. Saving writes it, the extrude rebuilds from it, and
    the part's edges are new ones: the sketch gets them, though the commit was its own."""
    r = root()
    _open_doc(r)

    async def go():
        async with aiohttp.ClientSession() as s:
            ws = await _connect(s, r)
            op = await _ask(ws, {"type": "sketch.open", "document": r.doc, "tab": "T1", "feature": "F1"})
            # a hole through the profile's foot: the extrude gains a cylinder's edges
            await _ask(ws, {"type": "sketch.add", "shape": "circle", "picks": [[30.0, 3.0]], "radius": 1.0})
            await _post(s, r, f"/documents/{r.doc}/save")
            got = await _next(ws, "sketch.frame")
            assert got["feature"] == "F1" and got["revision"] != op["revision"]
            state = await _ask(ws, {"type": "sketch.state"})
            assert state["edges"] == got["edges"] and state["revision"] == got["revision"]
            await ws.close()
    _run(go())


def test_a_refused_sketch_message_is_logged_with_its_tab_sketch_and_kind(root, monkeypatch):
    r = root()
    _open_doc(r)
    lines = []
    monkeypatch.setattr(SV, "_log", lines.append)

    async def go():
        async with aiohttp.ClientSession() as s:
            ws = await _connect(s, r)
            await _ask(ws, {"type": "sketch.open", "document": r.doc, "tab": "T1", "plane": TOP})
            got = await _ask(ws, {"type": "sketch.use_edge", "pick": {"part": "F2:1", "index": 99999}})
            assert got["type"] == "error"
            ok = await _ask(ws, {"type": "sketch.add", "shape": "circle", "picks": [[0.0, 0.0]], "radius": 3.0})
            assert ok["type"] == "sketch.changed"
            await ws.close()
    _run(go())
    refused = [x for x in lines if x.startswith("sketch refused")]
    assert len(refused) == 1, lines
    assert "tab T1" in refused[0] and "Sketch 1" in refused[0] and "sketch.use_edge" in refused[0]
    assert "has edges" in refused[0]
