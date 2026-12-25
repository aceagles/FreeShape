"""FS-78: an open sketch can move to another plane (`sketch.plane`).

The browser client used to ask "Sketch on which plane?" before a sketch opened. It now opens on a default plane and
offers Top, Front and Right while the sketch is open, so the session has to take a new plane after the open. Points are
in plane coordinates: what is drawn keeps its numbers and goes with the plane. Each test builds what it needs."""
import aiohttp

from test_sketch_session import (A, B, TOP, _ask, _connect, _next, _open_doc, _post, _run, root)  # noqa: F401
from test_sketch_edges_refresh import LATE, _flat_line

FRONT = {"kind": "std", "name": "Front"}
RIGHT = {"kind": "std", "name": "Right"}


def test_a_new_sketch_moves_to_another_plane_with_what_is_drawn_and_commits_there(root):
    r = root()
    _open_doc(r)

    async def go():
        async with aiohttp.ClientSession() as s:
            ws = await _connect(s, r)
            op = await _ask(ws, {"type": "sketch.open", "document": r.doc, "tab": "T1", "plane": TOP})
            drawn = await _ask(ws, {"type": "sketch.add", "shape": "line", "picks": [[200.0, 200.0], [230.0, 210.0]]})
            got = await _ask(ws, {"type": "sketch.plane", "plane": FRONT})
            assert got["type"] == "sketch.state", got
            assert got["plane"] == FRONT and got["feature"] is None
            assert got["frame"]["normal"] != op["frame"]["normal"]
            assert got["sketch"] == drawn["sketch"]                       # the same numbers, on the new plane
            assert got["can_undo"] is True                               # the line is still the step to undo
            assert got["edges"] and got["revision"] == op["revision"]
            # what sketch.state answers afterwards is the same, and the commit stores the new plane
            assert (await _ask(ws, {"type": "sketch.state"}))["plane"] == FRONT
            done = await _ask(ws, {"type": "sketch.commit"})
            assert done["type"] == "sketch.committed", done
            again = await _ask(ws, {"type": "sketch.open", "document": r.doc, "tab": "T1", "feature": done["feature"]})
            assert again["plane"] == FRONT and again["frame"]["normal"] == got["frame"]["normal"]
            await ws.close()
    _run(go())


def test_a_sketch_that_uses_a_model_edge_keeps_its_plane_and_says_why(root):
    r = root()
    _open_doc(r)

    async def go():
        async with aiohttp.ClientSession() as s:
            ws = await _connect(s, r)
            op = await _ask(ws, {"type": "sketch.open", "document": r.doc, "tab": "T1", "plane": TOP})
            used = await _ask(ws, {"type": "sketch.use_edge", "pick": _flat_line(op["edges"])})
            assert used["type"] == "sketch.changed", used
            got = await _ask(ws, {"type": "sketch.plane", "plane": RIGHT})
            assert got["type"] == "error" and got["for"] == "sketch.plane"
            assert "uses edges of the model" in got["message"], got
            state = await _ask(ws, {"type": "sketch.state"})
            assert state["plane"] == TOP and state["frame"] == op["frame"]
            await ws.close()
    _run(go())


def test_a_reference_that_is_not_a_plane_changes_nothing(root):
    r = root()
    _open_doc(r)

    async def go():
        async with aiohttp.ClientSession() as s:
            ws = await _connect(s, r)
            op = await _ask(ws, {"type": "sketch.open", "document": r.doc, "tab": "T1", "plane": TOP})
            for bad in ({"kind": "std", "name": "Side"}, {"kind": "plane", "fid": "nope"}, None):
                got = await _ask(ws, {"type": "sketch.plane", "plane": bad})
                assert got["type"] == "error" and got["for"] == "sketch.plane", got
            state = await _ask(ws, {"type": "sketch.state"})
            assert state["plane"] == TOP and state["frame"] == op["frame"]
            # and with no sketch open there is nothing to move
            await _ask(ws, {"type": "sketch.cancel"})
            got = await _ask(ws, {"type": "sketch.plane", "plane": FRONT})
            assert got["type"] == "error" and "no sketch is open" in got["message"]
            await ws.close()
    _run(go())


def test_a_stored_sketch_that_was_moved_keeps_its_new_frame_when_the_model_rebuilds(root):
    """A stored sketch's frame is asked for by its feature id, which gives the plane as built. After sketch.plane the
    session's plane is the one to ask for, or the next rebuild would put the old frame back."""
    r = root()
    _open_doc(r)

    async def go():
        async with aiohttp.ClientSession() as s:
            ws = await _connect(s, r, A)
            other = await _connect(s, r, B)
            op = await _ask(ws, {"type": "sketch.open", "document": r.doc, "tab": "T1", "feature": "F1"})
            got = await _ask(ws, {"type": "sketch.plane", "plane": RIGHT})
            assert got["type"] == "sketch.state" and got["plane"] == RIGHT and got["feature"] == "F1", got
            assert got["frame"]["normal"] != op["frame"]["normal"]
            assert got["sketch"] == op["sketch"]
            done = await _ask(other, {"type": "edit", "document": r.doc, "tab": "T1",
                                      "edit": {"op": "delete_features", "ids": LATE}, "base": None})
            assert done["type"] == "edited", done
            pushed = await _next(ws, "sketch.frame")
            assert pushed["frame"] == got["frame"]
            await ws.close()
            await other.close()
    _run(go())
