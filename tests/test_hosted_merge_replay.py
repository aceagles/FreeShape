"""Replaying a merge plan (freeshape/hosted/merge_apply.py, I3.2).

Branch `alt` is made from the Bracket's head; both sides are edited through HostedSessions and `alt` is merged into
`main`. The last tests run an in-process `serve --hosted` and merge through `preview` and `merge`, as the merge routes
do."""
import asyncio
import functools
import json
import os
import sys
import threading
import uuid

sys.path.insert(0, os.path.dirname(__file__))

import aiohttp  # noqa: E402
import pytest  # noqa: E402

from freeshape import serve as SV  # noqa: E402
from freeshape.hosted import config as HC  # noqa: E402
from freeshape.hosted import db, merge_apply as MA, workspaces  # noqa: E402
from freeshape.hosted.identity import Resolver  # noqa: E402
from freeshape.hosted.people import Person  # noqa: E402
from freeshape.hosted.store_pg import PostgresStore  # noqa: E402
from freeshape.hosted.undo import redo, undo  # noqa: E402
from freeshape.session import DocumentSession  # noqa: E402
from test_hosted_microversions import TAB, env  # noqa: E402,F401  (env is a fixture)
from test_serve_hosted import CLIENT, _next, hosted  # noqa: E402,F401  (hosted is a fixture)

BOB = "bob@example.test"


def _set(feature, key, value):
    return {"op": "set_param", "feature": feature, "key": key, "value": value}


class Merge:
    """The Bracket with a Workspace `alt` branched from main's head; a session on each is made when first used."""

    def __init__(self, env):
        self.env = env
        first = env.session()
        first.submit_edit(TAB, {"op": "rename_feature", "feature": "F8", "name": "Chamfer A"}, env.person)
        self.connect = first.store._connect
        self.blobs = first.store._blobstore
        workspaces.create(self.connect, Person(env.person, "t@x.test", "Tester"), env.document, {"name": "alt"})
        self._sessions = {"main": first}

    def session(self, name="main"):
        if name not in self._sessions:
            store = PostgresStore(self.connect, self.blobs, self.env.document, name)
            self._sessions[name] = self.env.session_on(store)
        return self._sessions[name]

    def edit(self, workspace, *edits):
        for e in edits:
            self.session(workspace).submit_edit(TAB, e, self.env.person)

    def plan(self):
        return MA.plan_for(self.connect, self.blobs, self.env.document, "alt", "main")

    def apply(self, plan=None):
        return MA.apply_plan(self.session(), plan or self.plan(), self.env.person, "alt", "main")[0]

    def data(self, workspace="main"):
        row = self.env.sql("SELECT m.tabs FROM microversion m JOIN workspace w ON w.head = m.id "
                           "WHERE w.document = %s AND w.name = %s", (self.env.document, workspace))[0]
        text = self.env.sql("SELECT data FROM tab_content WHERE hash = %s", (row[0][TAB],))[0][0]
        return json.loads(text)

    def features(self, workspace="main"):
        return {f["id"]: f for f in self.data(workspace)["features"]}

    def head(self, name="main"):
        return self.env.sql("SELECT head FROM workspace WHERE document = %s AND name = %s",
                            (self.env.document, name))[0][0]


@pytest.fixture
def merge(env):
    made = []

    def session_on(store):
        from freeshape.hosted.microversions import HostedSession
        s = HostedSession(store, spares=0)
        made.append(s)
        return s

    env.session_on = session_on
    yield Merge(env)
    for s in made:
        s.close()
        s.store.close()


def test_a_merge_with_a_clash_and_a_skip_is_one_microversion_with_two_parents(merge):
    merge.edit("alt", _set("F2", "depth", 20.0), _set("F8", "distance", 3.0), _set("F5", "diameter", 8.0))
    merge.edit("main", _set("F2", "depth", 15.0), {"op": "delete_features", "ids": ["F8"]})
    rows, target, source = merge.env.rows(), merge.head(), merge.head("alt")
    report = merge.apply()
    assert merge.env.rows() == rows + 1
    parents, kind, person, summary = merge.env.sql(
        "SELECT parents, kind, person, summary FROM microversion WHERE id = %s", (merge.head(),))[0]
    assert parents == [target, source] and kind == "merge" and person == merge.env.person
    assert report["microversion"] == str(merge.head())
    assert summary == "Merge alt into main: 2 applied, 1 clashes, 1 skipped, 0 failed"
    f = merge.features()
    assert f["F2"]["params"]["depth"] == 20.0 and f["F5"]["params"]["diameter"] == 8.0 and "F8" not in f
    assert [(c["feature"], c["source"], c["target"]) for c in report["clashes"]] == [("F2", 20.0, 15.0)]
    assert [(s["feature"], s["reason"]) for s in report["skipped"]] == [("F8", "deleted")]
    assert report["failed"] == []
    # the session goes on from the merge, and the next merge has nothing to bring
    merge.edit("main", _set("F2", "depth2", 11.0))
    again = merge.apply()
    assert again["up_to_date"] and again["microversion"] is None and merge.env.rows() == rows + 2


def test_additions_on_both_sides_survive_and_a_second_merge_brings_only_what_is_new(merge):
    def fillet(name, radius):
        return {"op": "add_feature", "feature": {"type": "fillet", "name": name,
                                                 "params": {"edges": [], "radius": radius}}}

    merge.edit("alt", _set("F2", "depth", 20.0), fillet("From alt", 1.0), _set("F7", "depth", 30.0))
    merge.edit("main", _set("F2", "depth", 15.0), {"op": "delete_features", "ids": ["F7"]}, fillet("From main", 2.0))
    source = merge.head("alt")
    report = merge.apply()
    names = [f["name"] for f in merge.data()["features"]]
    assert "From alt" in names and "From main" in names and len(report["clashes"]) == 1
    assert [(s["feature"], s["reason"]) for s in report["skipped"]] == [("F7", "deleted")]
    mine = next(f["id"] for f in merge.data("alt")["features"] if f["name"] == "From alt")
    assert mine in merge.features(), "a replayed addition keeps its id"
    merge.edit("alt", _set(mine, "radius", 1.5))
    plan = merge.plan()
    assert plan["base"] == str(source) and plan["clashes"] == [] and plan["skips"] == []
    assert [e["ops"] for e in plan["tabs"]] == [[{"op": "set_param", "feature": mine, "key": "radius",
                                                  "value": 1.5}]]
    merge.apply(plan)
    assert merge.features()[mine]["params"]["radius"] == 1.5


def test_an_edit_the_engine_refuses_is_skipped_with_its_error_and_the_rest_lands(merge, monkeypatch):
    from freeshape.session import SessionError
    merge.edit("alt", _set("F2", "depth", 20.0), _set("F5", "diameter", 8.0))
    submit = DocumentSession.submit_edit

    def refuse(session, tab, edit):
        if edit.get("feature") == "F5":
            raise SessionError("no such hole")
        return submit(session, tab, edit)

    monkeypatch.setattr(DocumentSession, "submit_edit", refuse)
    report = merge.apply()
    assert [(s["feature"], s["reason"], s["message"]) for s in report["skipped"]] == [("F5", "refused", "no such hole")]
    assert merge.features()["F2"]["params"]["depth"] == 20.0
    assert merge.features()["F5"]["params"]["diameter"] == 6.5


def _slot_edge(session):
    """A stored reference to an edge the Slot cut (F7) made in the x = 0 face."""
    part = session.outputs(TAB).parts[0].id
    for n in range(1, 80):
        pick = {"part": part, "kind": "edge", "index": n, "want": ["edge"]}
        ref = session.refs(TAB, [pick])[0]["ref"]
        c = ref["c"]
        if abs(c[0]) < 0.01 and abs(c[1]) < 13 and 27 < c[2] < 37 and ref.get("len", 0) > 5:
            return ref
    raise AssertionError("no slot edge")


def test_a_source_that_deletes_the_face_a_target_fillet_uses_lands_and_lists_the_fillet_as_failed(merge):
    ref = _slot_edge(merge.session())
    merge.edit("main", {"op": "add_feature", "feature": {"type": "fillet", "name": "Slot fillet",
                                                         "params": {"edges": [ref], "radius": 0.5}}})
    fid = next(f["id"] for f in merge.data()["features"] if f["name"] == "Slot fillet")
    assert merge.session().tabs()[0]["state"] == "ok"
    merge.edit("alt", {"op": "delete_features", "ids": ["F7"]})
    report = merge.apply()
    assert report["microversion"] == str(merge.head())
    assert "F7" not in merge.features() and fid in merge.features()
    (failed,) = report["failed"]
    assert (failed["tab"], failed["feature"], failed["name"], failed["new"]) == (TAB, fid, "Slot fillet", True)
    assert failed["error"]


def test_a_plan_whose_target_moved_is_stale_and_writes_nothing(merge):
    merge.edit("alt", _set("F2", "depth", 20.0))
    plan = merge.plan()
    merge.edit("main", _set("F2", "depth2", 11.0))
    rows, head = merge.env.rows(), merge.head()
    with pytest.raises(MA.Stale):
        merge.apply(plan)
    assert (merge.env.rows(), merge.head()) == (rows, head)


def test_an_exception_after_the_third_edit_leaves_the_head_and_the_tab_as_they_were(merge, monkeypatch):
    merge.edit("alt", _set("F2", "depth", 20.0), _set("F2", "depth2", 12.0), _set("F5", "diameter", 8.0),
               _set("F8", "distance", 3.0))
    session = merge.session()
    rows, head, data = merge.env.rows(), merge.head(), merge.data()
    hashes = {p.id: p.hash for p in session.outputs(TAB).parts}
    submit, done = DocumentSession.submit_edit, []

    def fail(s, tab, edit):
        if len(done) == 3:
            raise RuntimeError("injected")
        done.append(edit)
        return submit(s, tab, edit)

    monkeypatch.setattr(DocumentSession, "submit_edit", fail)
    with pytest.raises(RuntimeError, match="injected"):
        merge.apply()
    monkeypatch.undo()
    assert len(done) == 3
    assert (merge.env.rows(), merge.head(), merge.data()) == (rows, head, data)
    assert {p.id: p.hash for p in session.outputs(TAB).parts} == hashes, "the engine is back at the head"
    assert not session.store.dirty
    assert merge.apply()["microversion"] == str(merge.head())


def test_the_merger_s_undo_takes_the_merge_back_and_redo_makes_it_again(merge):
    merge.edit("alt", _set("F2", "depth", 20.0), _set("F5", "diameter", 8.0))
    session = merge.session()
    other = uuid.uuid4()
    merge.env.sql("INSERT INTO person (id, email, name) VALUES (%s, %s, %s) RETURNING id",
                  (other, "o@x.test", "Olive"))
    merge.apply()
    merged = merge.data()
    session.submit_edit(TAB, _set("F5", "diameter", 9.0), other)
    out = undo(session, merge.env.person)
    f = merge.features()
    assert f["F2"]["params"]["depth"] == 40.0 and f["F5"]["params"]["diameter"] == 9.0
    assert [(s["feature"], s["reason"], s["by"]) for s in out["skipped"]] == [("F5", "changed", "Olive")]
    redo(session, merge.env.person)
    assert merge.features()["F2"]["params"]["depth"] == merged_depth(merged) == 20.0


def merged_depth(data):
    return next(f for f in data["features"] if f["id"] == "F2")["params"]["depth"]


def test_tabs_the_source_added_and_deleted_are_merged_and_undone(merge):
    alt = merge.session("alt")
    second = alt.add_tab("studio", "Second")
    session = merge.session()
    first = merge.apply()
    assert [t["id"] for t in session.tabs()] == [TAB, second] and first["failed"] == []
    assert {"tab": second, "op": "add_tab", "feature": None} in first["applied"]
    out = undo(session, merge.env.person)
    assert [t["id"] for t in session.tabs()] == [TAB], out
    redo(session, merge.env.person)
    assert [t["id"] for t in session.tabs()] == [TAB, second]
    alt.delete_tab(second)
    rows = merge.env.rows()
    report = merge.apply()
    assert [t["id"] for t in session.tabs()] == [TAB] and merge.env.rows() == rows + 1
    assert report["applied"] == [{"tab": second, "op": "delete_tab", "feature": None}]
    undo(session, merge.env.person)
    assert [(t["id"], t["name"], t["state"]) for t in session.tabs()][1] == (second, "Second", "ok")


# --------------------------------------------------------------------------- through the server

@pytest.fixture
def served(hosted):
    hosted.grant(BOB, "edit")
    backend = SV._HostedBackend(hosted.dsn, hosted.s3, host_id="host-a")
    server = SV.make_server(None, 0, hosted=backend, identity=Resolver("dev", dev_email=HC.DEV_EMAIL, dev_name="Dev"))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    assert server.wait_started(30)
    hosted.port = server.port
    yield hosted, server, str(hosted.document)
    SV.close_all(server)
    thread.join(30)


def _edit(h, doc, workspace, value, key="depth"):
    status, body = h.request("POST", f"/documents/{doc}/tabs/T1/edit?workspace={workspace}", None,
                             _set("F2", key, value))
    assert status == 200, body


def _branch_and_edit(h, doc):
    assert h.request("POST", f"/documents/{doc}/open")[0] == 200
    _edit(h, doc, "main", 41.0, "depth2")
    status, body = h.request("POST", f"/documents/{doc}/workspaces", None, {"name": "alt"})
    assert status == 201, body
    status, body = h.request("POST", f"/documents/{doc}/open?workspace=alt")
    assert status == 200, body
    _edit(h, doc, "alt", 22.0)


def _call(server, coroutine):
    return asyncio.run_coroutine_threadsafe(coroutine, server._loop).result(90)


def test_merge_into_an_open_workspace_refuses_a_claim_then_pushes_changed_and_merged(served):
    h, server, doc = served
    _branch_and_edit(h, doc)
    as_bob = {"X-Dev-Person": BOB, "X-Client-Id": "bbbbbbbb1"}
    status, body = h.request("POST", f"/documents/{doc}/tabs/T1/features/F2/dialog", as_bob, {})
    assert status == 201, body
    got = _call(server, MA.preview(server, doc, "alt", "main"))
    assert [x["name"] for x in got["claimed"]] == ["bob"] and not got["plan"]["up_to_date"]
    rows = h.microversions()
    with pytest.raises(MA.Claimed) as refused:
        _call(server, MA.merge(server, doc, "alt", "main", got["plan"]["hash"], h.person))
    assert [x["name"] for x in refused.value.holders] == ["bob"] and h.microversions() == rows
    status, _ = h.request("POST", f"/documents/{doc}/tabs/T1/dialog/{json.loads(body)['dialog']}/cancel", as_bob, {})
    assert status == 200

    async def go():
        async with aiohttp.ClientSession() as s, s.ws_connect(
                f"http://127.0.0.1:{h.port}/ws?document={doc}&client={CLIENT}") as ws:
            await _next(ws, "hello")
            task = asyncio.wrap_future(asyncio.run_coroutine_threadsafe(
                MA.merge(server, doc, "alt", "main", got["plan"]["hash"], h.person), server._loop))
            changed = await _next(ws, "changed")
            merged = await _next(ws, "merged")
            return await task, changed, merged

    report, changed, merged = asyncio.run(asyncio.wait_for(go(), 90))
    assert changed["rebuilt"] == ["T1"]
    assert merged["microversion"] == report["microversion"] and merged["source"] == "alt"
    assert h.microversions() == rows + 1
    with pytest.raises(MA.Stale):
        _call(server, MA.merge(server, doc, "alt", "main", got["plan"]["hash"], h.person))


def test_merge_into_a_closed_workspace_refuses_a_draft_and_then_writes(served):
    h, server, doc = served
    _branch_and_edit(h, doc)
    assert h.request("POST", f"/documents/{doc}/close")[0] == 200
    plan = _call(server, MA.preview(server, doc, "alt", "main"))["plan"]
    with db.connect(h.dsn) as conn:
        conn.execute("INSERT INTO sketch_draft (document, workspace, tab, feature, person, data) "
                     "SELECT document, id, 'T1', 'F1', %s, '{}' FROM workspace WHERE document = %s AND name = 'main'",
                     (h.person, h.document))
        conn.commit()
    with pytest.raises(MA.Claimed):
        _call(server, MA.merge(server, doc, "alt", "main", plan["hash"], h.person))
    with db.connect(h.dsn) as conn:
        conn.execute("DELETE FROM sketch_draft")
        conn.commit()
    rows = h.microversions()
    report = _call(server, MA.merge(server, doc, "alt", "main", plan["hash"], h.person))
    assert h.microversions() == rows + 1
    assert [(f["feature"], f["name"]) for f in report["failed"]] == [("F8", "Chamfer 1")]   # its edge moved
    assert h.request("POST", f"/documents/{doc}/open")[0] == 200
    with pytest.raises(MA.Invalid):
        _call(server, MA.merge(server, doc, "main", "main", "x", h.person))
