"""FS-78: an open sketch can move to another plane (`sketch.plane`).

The browser client used to ask "Sketch on which plane?" before a sketch opened. It now opens on a default plane and
offers Top, Front and Right while the sketch is open, so the session has to take a new plane after the open. Points are
in plane coordinates: what is drawn keeps its numbers and goes with the plane. Each test builds what it needs."""
import aiohttp
import pytest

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


# ---------------------------------------------------------------------------------------------- review of bd08f0a
# The plane change is a step of the session: each undo entry holds the plane with the sketch, so undo and redo move
# them together, and a used edge never ends up on a plane it was not projected on.

def _end_on(edges):
    """Picks of straight edges seen end-on from the sketch plane (both ends over one sketch point)."""
    return [e["pick"] for e in edges
            if len(e["points"]) == 2 and all(abs(a - b) < 1e-9 for a, b in zip(e["points"][0][:2], e["points"][1][:2]))]


def _src(sketch):
    return [k for k, e in sketch["entities"].items() if "src" in e]


def test_a_used_edge_that_was_undone_cannot_be_redone_onto_another_plane(root):
    """Use an edge on Top, Undo, move to Front, Redo: the redo used to bring the edge back, at its Top coordinates,
    on Front. The plane change is a step, so it drops the redo stack as any step does."""
    r = root()
    _open_doc(r)

    async def go():
        async with aiohttp.ClientSession() as s:
            ws = await _connect(s, r)
            op = await _ask(ws, {"type": "sketch.open", "document": r.doc, "tab": "T1", "plane": TOP})
            used = await _ask(ws, {"type": "sketch.use_edge", "pick": _flat_line(op["edges"])})
            assert _src(used["sketch"])
            await _ask(ws, {"type": "sketch.undo"})
            got = await _ask(ws, {"type": "sketch.plane", "plane": FRONT})
            assert got["type"] == "sketch.state" and got["plane"] == FRONT and got["can_redo"] is False, got
            redo = await _ask(ws, {"type": "sketch.redo"})
            assert redo["type"] == "error" and "nothing to redo" in redo["message"], redo
            state = await _ask(ws, {"type": "sketch.state"})
            assert state["plane"] == FRONT and _src(state["sketch"]) == []
            await ws.close()
    _run(go())


def test_undo_past_a_plane_change_puts_the_plane_back_with_the_used_edge(root):
    """The route the refusal names: delete the used edge, change the plane, then Undo. Undo used to bring the edge
    back on the new plane. Now the first Undo undoes the plane change and the second brings the edge back on Top."""
    r = root()
    _open_doc(r)

    async def go():
        async with aiohttp.ClientSession() as s:
            ws = await _connect(s, r)
            op = await _ask(ws, {"type": "sketch.open", "document": r.doc, "tab": "T1", "plane": TOP})
            used = await _ask(ws, {"type": "sketch.use_edge", "pick": _flat_line(op["edges"])})
            gone = await _ask(ws, {"type": "sketch.delete", "ids": [used["made"]["entity"]]})
            assert gone["type"] == "sketch.changed" and _src(gone["sketch"]) == [], gone
            moved = await _ask(ws, {"type": "sketch.plane", "plane": FRONT})
            assert moved["type"] == "sketch.state" and moved["plane"] == FRONT
            back = await _ask(ws, {"type": "sketch.undo"})
            # the answer carries the plane's frame and edges, as sketch.plane's does
            assert back["type"] == "sketch.state" and back["plane"] == TOP, back
            assert back["frame"] == op["frame"] and back["edges"] == op["edges"] and _src(back["sketch"]) == []
            again = await _ask(ws, {"type": "sketch.undo"})
            assert again["type"] == "sketch.changed" and again["plane"] == TOP and _src(again["sketch"])
            # and forward: the delete, then the plane change, each with its own plane
            await _ask(ws, {"type": "sketch.redo"})
            fwd = await _ask(ws, {"type": "sketch.redo"})
            assert fwd["type"] == "sketch.state" and fwd["plane"] == FRONT and fwd["frame"] == moved["frame"]
            assert _src(fwd["sketch"]) == []
            await ws.close()
    _run(go())


def test_a_plane_change_is_one_undo_step_and_undo_leaves_what_was_drawn(root):
    r = root()
    _open_doc(r)

    async def go():
        async with aiohttp.ClientSession() as s:
            ws = await _connect(s, r)
            op = await _ask(ws, {"type": "sketch.open", "document": r.doc, "tab": "T1", "plane": TOP})
            assert op["can_undo"] is False
            # a plane change alone is a change of the sketch: there is something to undo (and to ask about at Cancel)
            only = await _ask(ws, {"type": "sketch.plane", "plane": RIGHT})
            assert only["can_undo"] is True, only
            # the plane it is on already is no step
            same = await _ask(ws, {"type": "sketch.plane", "plane": RIGHT})
            assert same["type"] == "sketch.state" and same["plane"] == RIGHT
            back = await _ask(ws, {"type": "sketch.undo"})
            assert back["type"] == "sketch.state" and back["plane"] == TOP and back["frame"] == op["frame"]
            assert back["can_undo"] is False and back["can_redo"] is True
            # a line, then the wrong plane: Undo takes the plane change back, not the line
            drawn = await _ask(ws, {"type": "sketch.add", "shape": "line", "picks": [[200.0, 200.0], [230.0, 210.0]]})
            await _ask(ws, {"type": "sketch.plane", "plane": FRONT})
            undone = await _ask(ws, {"type": "sketch.undo"})
            assert undone["plane"] == TOP and undone["sketch"] == drawn["sketch"] and undone["can_undo"] is True
            await ws.close()
    _run(go())


def test_undo_of_a_plane_change_on_a_stored_sketch_gives_the_frame_it_was_built_on(root):
    r = root()
    _open_doc(r)

    async def go():
        async with aiohttp.ClientSession() as s:
            ws = await _connect(s, r)
            op = await _ask(ws, {"type": "sketch.open", "document": r.doc, "tab": "T1", "feature": "F1"})
            await _ask(ws, {"type": "sketch.plane", "plane": RIGHT})
            back = await _ask(ws, {"type": "sketch.undo"})
            assert back["type"] == "sketch.state" and back["plane"] == op["plane"], back
            assert back["frame"] == op["frame"] and back["edges"] == op["edges"] and back["sketch"] == op["sketch"]
            await ws.close()
    _run(go())


def test_an_edge_used_end_on_is_a_fixed_point_and_still_keeps_the_plane(root):
    """A straight edge the plane sees end-on is added as a fixed point: no entity, so no `src`. It is used model
    geometry all the same."""
    r = root()
    _open_doc(r)

    async def go():
        async with aiohttp.ClientSession() as s:
            ws = await _connect(s, r)
            op = await _ask(ws, {"type": "sketch.open", "document": r.doc, "tab": "T1", "plane": TOP})
            picks = _end_on(op["edges"])
            assert picks, "the bracket has edges along the Top plane's normal"
            used = await _ask(ws, {"type": "sketch.use_edge", "pick": picks[0]})
            assert used["type"] == "sketch.changed" and _src(used["sketch"]) == [], used
            got = await _ask(ws, {"type": "sketch.plane", "plane": RIGHT})
            assert got["type"] == "error" and "uses edges of the model" in got["message"], got
            # undone, the point is gone and the plane can change; deleted likewise
            await _ask(ws, {"type": "sketch.undo"})
            assert (await _ask(ws, {"type": "sketch.plane", "plane": RIGHT}))["type"] == "sketch.state"
            await ws.close()
    _run(go())


def test_a_used_copy_with_no_reference_keeps_the_plane_until_it_is_deleted():
    """The engine gives no reference for some edges: the copy is a fixed entity with no `src`."""
    from freeshape.sketch_session import SketchError, SketchSession
    sk = SketchSession("D1", "T1", None, TOP, None, name="Sketch 1")
    body = {"pick": {"part": "F2/1", "index": 3}}
    made = sk.use_edge(body, {"kind": "line", "entity": {"a": [0.0, 0.0], "b": [10.0, 0.0]}, "ref": None}, TOP)
    assert "src" not in sk.sk.entities[made["entity"]]
    with pytest.raises(SketchError, match="uses edges of the model"):
        sk.set_plane(FRONT)
    assert sk.plane == TOP and len(sk.undo_stack) == 1
    sk.delete({"ids": [made["entity"]]})
    assert sk.set_plane(FRONT) is True and sk.plane == FRONT


def test_an_edge_projected_before_the_plane_changed_is_refused():
    """Two sockets of one client: use_edge asks the engine on Top, sketch.plane lands meanwhile, and the answer
    would be added on Front at its Top coordinates."""
    from freeshape.sketch_session import SketchError, SketchSession
    sk = SketchSession("D1", "T1", None, TOP, None, name="Sketch 1")
    sk.set_plane(FRONT)
    got = {"kind": "line", "entity": {"a": [0.0, 0.0], "b": [10.0, 0.0]}, "ref": {"part": "F2/1"}}
    with pytest.raises(SketchError, match="plane has changed"):
        sk.use_edge({"pick": {"part": "F2/1", "index": 3}}, got, TOP)
    assert sk.sk.entities == {} and len(sk.undo_stack) == 1
    assert sk.use_edge({"pick": {"part": "F2/1", "index": 3}}, got, FRONT)["reused"] is False


def test_only_a_default_plane_is_taken(root):
    """A flat face of the part is a plane reference sketch.open takes. sketch.plane does not: a stored sketch could
    be moved onto a face its own later features make."""
    r = root()
    _open_doc(r)

    async def go():
        async with aiohttp.ClientSession() as s:
            ws = await _connect(s, r)
            op = await _ask(ws, {"type": "sketch.open", "document": r.doc, "tab": "T1", "feature": "F1"})
            part = op["edges"][0]["pick"]["part"]
            face = None
            for i in range(1, 30):
                got = await _post(s, r, f"/documents/{r.doc}/tabs/T1/refs",
                                  {"picks": [{"part": part, "kind": "face", "index": i, "want": ["plane"]}]})
                if got["items"][0].get("ok"):
                    face = got["items"][0]["ref"]
                    break
            assert face is not None and face["kind"] == "face"
            for ref in (face, {"kind": "plane", "fid": "F1"}):
                got = await _ask(ws, {"type": "sketch.plane", "plane": ref})
                assert got["type"] == "error" and "default plane" in got["message"], got
            state = await _ask(ws, {"type": "sketch.state"})
            assert state["plane"] == op["plane"] and state["can_undo"] is False
            await ws.close()
    _run(go())


# ---------------------------------------------------------------------------------------------- review of c4e7b2b

def test_after_a_save_the_stored_plane_is_the_one_the_frame_is_asked_by_id_for(root):
    """New sketch on Top, a line, Front, Save (the sketch is now a feature stored on Front), back to Top. Top is the
    plane the sketch was opened on, and the frame used to be asked for by feature id again: the Front frame, under
    a sketch that says Top. Seen at Redo, and at the next rebuild's sketch.frame."""
    r = root()
    _open_doc(r)

    async def go():
        async with aiohttp.ClientSession() as s:
            ws = await _connect(s, r, A)
            other = await _connect(s, r, B)
            op = await _ask(ws, {"type": "sketch.open", "document": r.doc, "tab": "T1", "plane": TOP})
            await _ask(ws, {"type": "sketch.add", "shape": "line", "picks": [[200.0, 200.0], [230.0, 210.0]]})
            front = await _ask(ws, {"type": "sketch.plane", "plane": FRONT})
            async with s.post(f"{r.base}/documents/{r.doc}/save", json={}, headers={"X-Client": A}) as resp:
                assert resp.status == 200, await resp.text()
            at_save = await _next(ws, "sketch.frame")                    # the save's own push: on Front, as stored
            assert at_save["frame"]["normal"] == front["frame"]["normal"]
            saved = await _ask(ws, {"type": "sketch.state"})
            assert saved["feature"] is not None and saved["plane"] == FRONT
            top = await _ask(ws, {"type": "sketch.plane", "plane": TOP})
            assert top["frame"]["normal"] == op["frame"]["normal"]
            back = await _ask(ws, {"type": "sketch.undo"})
            assert back["plane"] == FRONT and back["frame"]["normal"] == front["frame"]["normal"]
            again = await _ask(ws, {"type": "sketch.redo"})
            assert again["plane"] == TOP and again["frame"]["normal"] == op["frame"]["normal"], again["frame"]
            # and a rebuild by another client pushes the Top frame, not the stored sketch's
            done = await _ask(other, {"type": "edit", "document": r.doc, "tab": "T1",
                                      "edit": {"op": "delete_features", "ids": LATE}, "base": None})
            assert done["type"] == "edited", done
            pushed = await _next(ws, "sketch.frame")
            assert pushed["frame"]["normal"] == op["frame"]["normal"], pushed["frame"]
            await ws.close()
            await other.close()
    _run(go())


def test_a_stored_sketch_moved_saved_and_moved_back_gets_its_first_planes_frame(root):
    r = root()
    _open_doc(r)

    async def go():
        async with aiohttp.ClientSession() as s:
            ws = await _connect(s, r, A)
            op = await _ask(ws, {"type": "sketch.open", "document": r.doc, "tab": "T1", "feature": "F1"})
            await _ask(ws, {"type": "sketch.plane", "plane": RIGHT})
            async with s.post(f"{r.base}/documents/{r.doc}/save", json={}, headers={"X-Client": A}) as resp:
                assert resp.status == 200, await resp.text()
            home = await _ask(ws, {"type": "sketch.plane", "plane": op["plane"]})
            assert home["type"] == "sketch.state" and home["frame"]["normal"] == op["frame"]["normal"]
            await _ask(ws, {"type": "sketch.undo"})
            again = await _ask(ws, {"type": "sketch.redo"})
            assert again["plane"] == op["plane"] and again["frame"]["normal"] == op["frame"]["normal"], again["frame"]
            await ws.close()
    _run(go())


def test_a_frame_asked_for_before_the_sketch_moved_is_dropped():
    """A rebuild asks the engine for the frame of Top; sketch.plane moves the sketch to Front meanwhile; the Top
    frame must not land on the session afterwards."""
    from freeshape import serve as SV
    from freeshape.sketch_session import SketchSession
    top = {"origin": [0, 0, 0], "xdir": [1, 0, 0], "ydir": [0, 1, 0], "normal": [0, 0, 1], "edges": []}
    front = {"origin": [0, 0, 0], "xdir": [1, 0, 0], "ydir": [0, 0, 1], "normal": [0, -1, 0], "edges": []}
    sk = SketchSession("D1", "T1", None, TOP, None, name="Sketch 1")
    assert SV._Server._take_frame(sk, top, 1, plane=TOP) is True
    assert SV._Server._take_frame(sk, front, 1, first=lambda: sk.set_plane(FRONT)) is True
    assert SV._Server._take_frame(sk, top, 2, plane=TOP) is False                # asked for while still on Top
    assert sk.frame["normal"] == [0.0, -1.0, 0.0] and sk.frame_revision == 1
    assert SV._Server._take_frame(sk, front, 2, plane=FRONT) is True and sk.frame_revision == 2


def test_an_undo_across_a_plane_change_is_taken_back_when_its_frame_cannot_be_read(root, monkeypatch):
    """The client gets only the error, so the session must stay where the client thinks it is: on Front, with the
    plane change still the step to undo."""
    from freeshape import session as SE
    r = root()
    _open_doc(r)
    fail = []
    real = SE.DocumentSession.sketch_frame

    def sketch_frame(self, tab, plane):
        if fail:
            raise SE.SessionError("tab 'T1': the engine is away")
        return real(self, tab, plane)
    monkeypatch.setattr(SE.DocumentSession, "sketch_frame", sketch_frame)

    async def go():
        async with aiohttp.ClientSession() as s:
            ws = await _connect(s, r)
            await _ask(ws, {"type": "sketch.open", "document": r.doc, "tab": "T1", "plane": TOP})
            front = await _ask(ws, {"type": "sketch.plane", "plane": FRONT})
            fail.append(1)
            got = await _ask(ws, {"type": "sketch.undo"})
            assert got["type"] == "error" and got["for"] == "sketch.undo", got
            fail.clear()
            state = await _ask(ws, {"type": "sketch.state"})
            assert state["plane"] == FRONT and state["frame"] == front["frame"]
            assert state["can_undo"] is True and state["can_redo"] is False
            back = await _ask(ws, {"type": "sketch.undo"})
            assert back["type"] == "sketch.state" and back["plane"] == TOP
            await ws.close()
    _run(go())
