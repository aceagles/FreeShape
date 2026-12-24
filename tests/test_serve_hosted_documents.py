"""`serve --hosted` Document routes (I1.9): list, create, rename and soft-delete Documents as database rows. Runs the
command as a subprocess on the fixtures of test_serve_hosted (a throwaway Postgres and SeaweedFS)."""
import asyncio
import json
import uuid

import aiohttp

from freeshape.hosted import db
from test_serve_hosted import CLIENT, _next, hosted  # noqa: F401  (hosted is a fixture)


def _list(h):
    status, body = h.request("GET", "/documents")
    assert status == 200, body
    return {d["id"]: d for d in json.loads(body)["documents"]}


def _create(h, name):
    status, body = h.request("POST", "/documents", body={"name": name})
    assert status == 201, body
    return json.loads(body)


def _summaries(h, doc):
    with db.connect(h.dsn) as conn:
        return [r[0] for r in conn.execute("SELECT summary FROM microversion WHERE document = %s ORDER BY created",
                                           (uuid.UUID(doc),)).fetchall()]


def test_create_list_rename_delete_and_open_answers_404(hosted):
    hosted.start()
    assert hosted.request("GET", "/documents")[0] == 200 and str(hosted.document) in _list(hosted)
    made = _create(hosted, "  Widget ")
    doc = made["id"]
    assert made["name"] == "Widget" and uuid.UUID(doc)
    assert _list(hosted)[doc]["name"] == "Widget"
    assert _summaries(hosted, doc) == ["created"]
    with db.connect(hosted.dsn) as conn:
        head, tabs = conn.execute("SELECT m.manifest_hash, m.tabs FROM workspace w JOIN microversion m ON m.id = w.head "
                                  "WHERE w.document = %s AND w.name = 'main'", (uuid.UUID(doc),)).fetchone()
        manifest = json.loads(conn.execute("SELECT data FROM tab_content WHERE hash = %s", (head,)).fetchone()[0])
    assert tabs == {} and manifest["tabs"] == [] and manifest["id"] == doc and manifest["name"] == "Widget"
    status, body = hosted.request("POST", f"/documents/{doc}/open")
    assert status == 200 and json.loads(body)["document"] == {"id": doc, "name": "Widget"}

    status, body = hosted.request("POST", f"/documents/{doc}/rename", body={"name": "Gadget"})
    assert status == 200 and json.loads(body)["name"] == "Gadget", body
    assert _list(hosted)[doc]["name"] == "Gadget"
    assert _summaries(hosted, doc) == ["created", "rename to Gadget"]
    status, body = hosted.request("GET", f"/documents/{doc}/tabs")          # the open session has the new name
    assert json.loads(body)["document"]["name"] == "Gadget"
    assert hosted.request("POST", f"/documents/{doc}/close")[0] == 200
    assert hosted.request("POST", f"/documents/{doc}/rename", body={"name": "Gizmo"})[0] == 200    # closed
    assert _list(hosted)[doc]["name"] == "Gizmo"
    status, body = hosted.request("POST", f"/documents/{doc}/open")
    assert status == 200 and json.loads(body)["document"]["name"] == "Gizmo"
    assert hosted.request("POST", f"/documents/{doc}/close")[0] == 200

    assert hosted.request("DELETE", f"/documents/{doc}")[0] == 200
    assert doc not in _list(hosted) and str(hosted.document) in _list(hosted)
    assert hosted.request("POST", f"/documents/{doc}/open")[0] == 404
    assert hosted.request("DELETE", f"/documents/{doc}")[0] == 404
    assert hosted.request("POST", f"/documents/{doc}/rename", body={"name": "x"})[0] == 404
    assert hosted.request("DELETE", f"/documents/{uuid.uuid4()}")[0] == 404
    assert hosted.request("DELETE", "/documents/not-a-uuid")[0] == 404
    with db.connect(hosted.dsn) as conn:                                     # soft: the rows are still there
        assert conn.execute("SELECT deleted IS NOT NULL FROM document WHERE id = %s", (uuid.UUID(doc),)).fetchone()[0]


def test_deleting_an_open_document_sends_closed_deleted_to_its_socket(hosted):
    hosted.start()
    doc = str(hosted.document)
    assert hosted.request("POST", f"/documents/{doc}/open")[0] == 200

    async def go():
        async with aiohttp.ClientSession() as s, \
                s.ws_connect(f"http://127.0.0.1:{hosted.port}/ws?client={CLIENT}&document={doc}") as ws:
            await _next(ws, "hello")
            status, _ = await asyncio.get_running_loop().run_in_executor(
                None, hosted.request, "DELETE", f"/documents/{doc}")
            assert status == 200
            msg = await _next(ws, "closed")
            assert msg["document"] == doc and msg["reason"] == "deleted"
    asyncio.run(asyncio.wait_for(go(), 120))
    assert doc not in _list(hosted)
    assert hosted.request("POST", f"/documents/{doc}/open")[0] == 404


def test_an_empty_name_and_a_300_character_name_are_400(hosted):
    hosted.start()
    before = _list(hosted)
    for bad in ("", "   ", "x" * 300, 5, None):
        assert hosted.request("POST", "/documents", body={"name": bad})[0] == 400, bad
    assert hosted.request("POST", "/documents", body={})[0] == 400
    assert _list(hosted) == before
    doc = _create(hosted, "Fine")["id"]
    for bad in ("", "x" * 300):
        assert hosted.request("POST", f"/documents/{doc}/rename", body={"name": bad})[0] == 400
    assert _list(hosted)[doc]["name"] == "Fine" and _summaries(hosted, doc) == ["created"]
