"""The history of a Workspace and restore (freeshape/hosted/timeline.py), through `serve --hosted` on the Hosted
fixture of test_serve_hosted. The dev person ("Dev", the Bracket's owner) is A; B has an edit grant."""
import asyncio
import functools
import json
import uuid

import aiohttp

from freeshape.engine import wire
from freeshape.hosted import db
from freeshape.hosted.blobs import ObjectBlobStore
from freeshape.hosted.store_pg import PostgresStore
from test_serve_hosted import CLIENT, _next, hosted  # noqa: F401  (hosted is a fixture)

BOB, VIEWER = "bob@example.test", "viewer@example.test"
AS_BOB = {"X-Dev-Person": BOB}
B_CLIENT = "bbbbbbbb1"


def _json(h, method, path, body=None, headers=None):
    status, raw = h.request(method, path, headers, body)
    return status, json.loads(raw)


def _start(h):
    h.start()
    h.grant(BOB, "edit")
    doc = str(h.document)
    status, body = _json(h, "POST", f"/documents/{doc}/open")
    assert status == 200, body
    return doc


def _depth(h, doc, value, headers=None, tab="T1"):
    status, body = _json(h, "POST", f"/documents/{doc}/tabs/{tab}/edit",
                         {"op": "set_param", "feature": "F2", "key": "depth", "value": value}, headers)
    assert status == 200, body


def _hashes(h, doc, tab="T1"):
    status, raw = h.request("GET", f"/documents/{doc}/tabs/{tab}/outputs")
    assert status == 200, raw
    return {p.id: p.hash for p in wire.from_wire(raw).parts}


def _history(h, doc, query="", headers=None):
    status, body = _json(h, "GET", f"/documents/{doc}/history{query}", headers=headers)
    assert status == 200, body
    return body


def _restore(h, doc, microversion, headers=None):
    return _json(h, "POST", f"/documents/{doc}/restore", {"workspace": "main", "microversion": microversion}, headers)


def _sql(h, query, args=()):
    with db.connect(h.dsn) as conn:
        cur = conn.execute(query, args)
        rows = cur.fetchall() if cur.description else None
        conn.commit()
        return rows


def _three_edits(h, doc):
    """A, B, A set the depth; the hashes after each."""
    seen = []
    for value, who in ((11, None), (17, AS_BOB), (23, None)):
        _depth(h, doc, value, who)
        seen.append(_hashes(h, doc))
    assert seen[0] != seen[1] != seen[2]
    return seen


def test_history_lists_newest_first_with_each_person_and_pages(hosted):
    doc = _start(hosted)
    _three_edits(hosted, doc)
    got = _history(hosted, doc)
    items = got["items"]
    assert [i["person"] for i in items] == ["Dev", "bob", "Dev", "Dev"] and got["next"] is None
    assert [i["kind"] for i in items] == ["edit"] * 4
    assert items[0]["parents"] == [items[1]["id"]] and items[0]["summary"] == "set_param Extrude 1 depth"
    assert items[0]["created"].endswith("Z")
    first = _history(hosted, doc, "?limit=2")
    assert first["items"] == items[:2] and first["next"] == items[1]["id"]
    rest = _history(hosted, doc, f"?limit=2&before={first['next']}")
    assert rest["items"] == items[2:] and rest["next"] is None
    assert hosted.request("GET", f"/documents/{doc}/history?limit=0")[0] == 400
    assert hosted.request("GET", f"/documents/{doc}/history?before={uuid.uuid4()}")[0] == 404
    assert hosted.request("GET", f"/documents/{doc}/history?workspace=nowhere")[0] == 404
    assert hosted.request("GET", f"/documents/{doc}/history", {"X-Dev-Person": "x@example.test"})[0] == 404


def test_adding_renaming_and_deleting_a_tab_name_who_did_it(hosted):
    doc = _start(hosted)
    status, made = _json(hosted, "POST", f"/documents/{doc}/tabs", {"kind": "studio"}, AS_BOB)
    assert status == 201, made
    tab = made["tab"]["id"]
    assert _json(hosted, "POST", f"/documents/{doc}/tabs/{tab}/rename", {"name": "Spare"})[0] == 200
    assert _json(hosted, "DELETE", f"/documents/{doc}/tabs/{tab}", headers=AS_BOB)[0] == 200
    assert [i["person"] for i in _history(hosted, doc)["items"][:3]] == ["bob", "Dev", "bob"]


def test_an_imported_row_gets_its_summary_once_and_lists_person_import(hosted):
    doc = _start(hosted)
    _sql(hosted, "UPDATE microversion SET person = NULL, kind = 'import', summary = 'import' WHERE document = %s",
         (hosted.document,))
    (item,) = _history(hosted, doc)["items"]
    assert item["person"] == "import" and item["kind"] == "import" and item["summary"].startswith("added tab ")
    assert _sql(hosted, "SELECT summary FROM microversion WHERE document = %s", (hosted.document,)) \
        == [(item["summary"],)]
    _depth(hosted, doc, 11)
    _sql(hosted, "UPDATE microversion SET summary = '' WHERE document = %s", (hosted.document,))
    assert _history(hosted, doc)["items"][0]["summary"].endswith("changed Extrude 1")


def test_restore_writes_an_earlier_state_as_one_more_microversion_and_pushes_it(hosted):
    doc = _start(hosted)
    seen = _three_edits(hosted, doc)
    before = _history(hosted, doc)["items"]
    target = before[2]["id"]                                 # A's first edit

    async def go():
        async with aiohttp.ClientSession() as s, s.ws_connect(
                f"http://127.0.0.1:{hosted.port}/ws?document={doc}&client={CLIENT}") as ws:
            old = {t["id"]: t["revision"] for t in (await _next(ws, "hello"))["tabs"]}
            status, body = await asyncio.to_thread(_restore, hosted, doc, target)
            assert status == 200, body
            changed = await _next(ws, "changed")
            assert changed["rebuilt"] == ["T1"] and changed["revisions"]["T1"] > old["T1"]
            return body
    body = asyncio.run(asyncio.wait_for(go(), 120))
    assert _hashes(hosted, doc) == seen[0]
    after = _history(hosted, doc)["items"]
    assert after[1:] == before
    assert (after[0]["id"], after[0]["kind"], after[0]["person"]) == (body["microversion"], "restore", "Dev")
    assert after[0]["summary"].startswith("Restore to 2")
    assert _restore(hosted, doc, target) == (200, {"unchanged": True})
    assert len(_history(hosted, doc)["items"]) == len(after)
    _depth(hosted, doc, 31)                                  # the session edits on from the restored state
    assert _hashes(hosted, doc) != seen[0]
    assert _restore(hosted, doc, str(uuid.uuid4()))[0] == 404
    assert _restore(hosted, doc, "nonsense")[0] == 404


def test_restore_is_refused_while_another_holds_a_claim_and_to_a_viewer(hosted):
    doc = _start(hosted)
    _three_edits(hosted, doc)
    target = _history(hosted, doc)["items"][2]["id"]
    hosted.grant(VIEWER, "view")
    assert _restore(hosted, doc, target, {"X-Dev-Person": VIEWER})[0] == 403
    assert _history(hosted, doc, headers={"X-Dev-Person": VIEWER})["items"]
    status, body = _json(hosted, "POST", f"/documents/{doc}/tabs/T1/features/F2/dialog", {},
                         {**AS_BOB, "X-Client-Id": B_CLIENT})
    assert status == 201, body
    rows = hosted.microversions()
    status, body = _restore(hosted, doc, target)
    assert status == 409 and body["error"] == "claimed" and [x["name"] for x in body["holders"]] == ["bob"], body
    assert hosted.microversions() == rows


def test_restore_of_a_closed_document_refuses_a_draft_and_then_writes(hosted):
    doc = _start(hosted)
    seen = _three_edits(hosted, doc)
    target = _history(hosted, doc)["items"][2]["id"]
    assert _json(hosted, "POST", f"/documents/{doc}/close")[0] == 200
    _sql(hosted, "INSERT INTO sketch_draft (document, workspace, tab, feature, person, data) "
                 "SELECT document, id, 'T1', 'F1', %s, '{}' FROM workspace WHERE document = %s",
         (hosted.person, hosted.document))
    status, body = _restore(hosted, doc, target)
    assert status == 409 and [x["name"] for x in body["holders"]] == ["Dev"], body
    _sql(hosted, "DELETE FROM sketch_draft")
    status, body = _restore(hosted, doc, target)
    assert status == 200, body
    assert _history(hosted, doc)["items"][0]["kind"] == "restore"
    assert _json(hosted, "POST", f"/documents/{doc}/open")[0] == 200
    assert _hashes(hosted, doc) == seen[0]


def _tabs(h, doc):
    status, body = _json(h, "GET", f"/documents/{doc}/tabs")
    assert status == 200, body
    return {t["id"]: (t["name"], t["state"]) for t in body["tabs"]}


def test_restore_removes_a_tab_added_since_and_brings_back_a_removed_one_with_its_id(hosted):
    doc = _start(hosted)
    status, body = _json(hosted, "POST", f"/documents/{doc}/tabs", {"kind": "studio", "name": "Second"})
    assert status in (200, 201), body
    (second,) = set(_tabs(hosted, doc)) - {"T1"}
    with_second = _history(hosted, doc)["items"][0]["id"]
    without = _history(hosted, doc)["items"][1]["id"]
    assert _restore(hosted, doc, without)[0] == 200
    assert set(_tabs(hosted, doc)) == {"T1"}
    assert _restore(hosted, doc, with_second)[0] == 200
    assert _tabs(hosted, doc)[second] == ("Second", "ok")
    assert _hashes(hosted, doc, second) == {}
    # the same with the Document closed
    assert _json(hosted, "POST", f"/documents/{doc}/close")[0] == 200
    assert _restore(hosted, doc, without)[0] == 200
    assert _json(hosted, "POST", f"/documents/{doc}/open")[0] == 200
    assert set(_tabs(hosted, doc)) == {"T1"}


def test_restore_reloads_the_assembly_that_reads_a_restored_part_studio(hosted):
    doc = _start(hosted)
    status, body = _json(hosted, "POST", f"/documents/{doc}/tabs", {"kind": "assembly", "name": "Asm"})
    assert status in (200, 201), body
    (asm,) = set(_tabs(hosted, doc)) - {"T1"}
    status, body = _json(hosted, "POST", f"/documents/{doc}/tabs/{asm}/edit",
                         {"op": "insert", "tab": "T1", "part": next(iter(_hashes(hosted, doc)))})
    assert status == 200, body
    target = _history(hosted, doc)["items"][0]["id"]

    def box():
        status, raw = hosted.request("GET", f"/documents/{doc}/tabs/{asm}/mesh.json")
        assert status == 200, raw
        out = json.loads(raw)
        return {k: v for k, v in out.items() if k != "revision"}

    then = box()
    _depth(hosted, doc, 90)
    assert box() != then
    status, body = _restore(hosted, doc, target)
    assert status == 200, body
    assert box() == then and _tabs(hosted, doc)[asm] == ("Asm", "ok")
