"""POST /documents/<id>/open?at=<microversion> (hosted/at_microversion.py): a past state of a Document opens
read-only beside the live Workspace, named `@<id>` on every other route and on the socket. Runs serve --hosted on
the Hosted fixture of test_serve_hosted."""
import asyncio
import json
import os
import uuid

import aiohttp
import pytest

from freeshape.engine import wire
from freeshape.hosted import config as HC
from freeshape.hosted import db
from test_serve import Served
from test_serve_hosted import CLIENT, EDIT, _next, hosted  # noqa: F401  (hosted is a fixture)

BOB, CARA = "bob@example.test", "cara@example.test"
AS_BOB, AS_CARA = {"X-Dev-Person": BOB}, {"X-Dev-Person": CARA}


def _json(h, method, path, headers=None, body=None):
    status, raw = h.request(method, path, headers, body)
    return status, json.loads(raw)


def _head(h, document=None):
    with db.connect(h.dsn) as conn:
        return str(conn.execute("SELECT head FROM workspace WHERE document = %s AND name = 'main'",
                                (document or h.document,)).fetchone()[0])


def _parts(h, doc, query=""):
    """Part name -> mesh key of the Bracket's Part Studio as its display manifest says; the key is a hash of the
    mesh, and the block is fetched."""
    status, raw = h.request("GET", f"/documents/{doc}/tabs/T1/display{query}")
    assert status == 200, raw
    out = {p.name: p.mesh for p in wire.from_wire(raw).parts}
    for key in out.values():
        assert h.request("GET", f"/documents/{doc}/meshes/{key}{query}")[0] == 200
    return out


def _edit(h, doc, value, query="", headers=None):
    return _json(h, "POST", f"/documents/{doc}/tabs/T1/edit{query}", headers, {**EDIT, "value": value})


def _three_edits(h):
    """Open the Bracket, edit it three times; (document id, the first edit's Microversion, the part hashes then)."""
    h.config.write_text(f'admins = ["{HC.DEV_EMAIL}"]\n' + h.config.read_text())      # to read /metrics
    h.start("--max-open", "1")
    doc = str(h.document)
    assert _json(h, "POST", f"/documents/{doc}/open")[0] == 200
    assert _edit(h, doc, 13)[0] == 200
    first, then = _head(h), _parts(h, doc)
    assert _edit(h, doc, 17)[0] == 200 and _edit(h, doc, 21)[0] == 200
    assert _parts(h, doc) != then
    return doc, first, then


def test_open_at_shows_the_past_state_and_refuses_every_change(hosted):
    doc, mv, then = _three_edits(hosted)
    status, body = _json(hosted, "POST", f"/documents/{doc}/open?at={mv}")
    assert status == 200, body
    assert (body["workspace"], body["at"]) == (f"@{mv}", mv)
    q = f"?workspace=@{mv}"
    assert _parts(hosted, doc, q) == then
    for path in ("tabs", "tabs/T1/outputs", "tabs/T1/mesh.json"):
        assert hosted.request("GET", f"/documents/{doc}/{path}{q}")[0] == 200, path
    count = hosted.microversions()
    refused = (409, {"error": "read_only", "at": mv})
    assert _edit(hosted, doc, 30, q) == refused
    for path in ("tabs", "rename", "save", "tabs/T1/rename", "tabs/T1/features/F2/dialog", "tabs/T1/import-jobs"):
        assert _json(hosted, "POST", f"/documents/{doc}/{path}{q}", None, {"name": "x", "kind": "studio"}) == refused, \
            path
    assert _json(hosted, "DELETE", f"/documents/{doc}/tabs/T1{q}") == refused
    assert _json(hosted, "DELETE", f"/documents/{doc}{q}") == refused
    assert hosted.microversions() == count

    # the live Workspace still takes an edit while the at-session is open, with --max-open 1: both are the one Document
    assert _edit(hosted, doc, 25)[0] == 200
    assert hosted.microversions() == count + 1
    assert _parts(hosted, doc, q) == then
    status, metrics = hosted.request("GET", "/metrics")
    assert status == 200 and "\nfreeshape_open_documents 2\n" in metrics.decode()     # both are in the open table
    with db.connect(hosted.dsn) as conn:
        leases = conn.execute("SELECT workspace FROM document_lease WHERE document = %s", (hosted.document,)).fetchall()
        assert leases == [("main",)]
        # main's later displays replaced the manifest stored at `mv`, and the at-session's display stored none
        assert conn.execute("SELECT count(*) FROM display_manifest WHERE microversion = %s",
                            (uuid.UUID(mv),)).fetchone() == (0,)

    # closing the at-session leaves the live one open
    assert _json(hosted, "POST", f"/documents/{doc}/close{q}") == (200, {"closed": True})
    assert hosted.request("GET", f"/documents/{doc}/tabs{q}")[0] == 409
    assert hosted.request("GET", f"/documents/{doc}/tabs")[0] == 200


def test_socket_changes_on_an_at_session_are_read_only(hosted):
    doc, mv, _ = _three_edits(hosted)
    assert hosted.request("POST", f"/documents/{doc}/open?at={mv}")[0] == 200
    count = hosted.microversions()

    async def go():
        url = f"http://127.0.0.1:{hosted.port}/ws?client={CLIENT}&document={doc}&workspace=@{mv}"
        async with aiohttp.ClientSession() as http, http.ws_connect(url) as ws:
            hello = await _next(ws, "hello")
            assert hello["workspace"] == f"@{mv}"
            base = {"document": doc, "workspace": f"@{mv}", "tab": "T1"}
            for ident, message in enumerate(({"type": "edit", "edit": EDIT}, {"type": "edit", "edit": {"op": "undo"}},
                                             {"type": "sketch.open", "feature": "F1"},
                                             {"type": "claim.request", "feature": "F1"})):
                await ws.send_json({**base, **message, "id": ident})
                got = await _next(ws, "error")
                assert (got["error"], got["at"], got["id"]) == ("read_only", mv, ident)
    asyncio.run(go())
    assert hosted.microversions() == count


def test_who_may_open_at_and_what_at_may_name(hosted):
    doc, mv, _ = _three_edits(hosted)
    other = uuid.uuid4()
    with db.connect(hosted.dsn) as conn:
        conn.execute("INSERT INTO document (id, name, owner) VALUES (%s, 'Other', %s)", (other, hosted.person))
        foreign = uuid.uuid4()
        conn.execute("INSERT INTO workspace (id, document, name) VALUES (%s, %s, 'main')", (uuid.uuid4(), other))
        conn.execute("INSERT INTO microversion (id, document, workspace, parents, person, ops, summary, op_format, "
                     "tabs, manifest_hash) SELECT %s, %s, (SELECT id FROM workspace WHERE document = %s), '{}', "
                     "person, ops, summary, op_format, tabs, manifest_hash FROM microversion WHERE id = %s",
                     (foreign, other, other, uuid.UUID(mv)))
        conn.commit()
    open_ = f"/documents/{doc}/open?at="
    for at in (str(foreign), str(uuid.uuid4()), "nonsense", ""):
        assert hosted.request("POST", open_ + at)[0] == 404, at
    assert hosted.request("POST", open_ + mv, AS_CARA)[0] == 404              # no grant
    assert hosted.request("POST", f"{open_}{mv}&workspace=main")[0] == 400
    hosted.grant(BOB, "view")
    status, body = _json(hosted, "POST", open_ + mv, AS_BOB)
    assert (status, body["role"], body["at"]) == (200, "view", mv)
    assert hosted.request("GET", f"/documents/{doc}/tabs?workspace=@{mv}", AS_BOB)[0] == 200
    assert _edit(hosted, doc, 30, f"?workspace=@{mv}", AS_BOB)[0] == 403     # access is answered first


def test_folder_mode_has_no_at(tmp_path):
    served = Served(os.fspath(tmp_path))
    try:
        status, _, body = served.request("POST", f"/documents/{served.session.id}/open?at={uuid.uuid4()}", body={})
        assert status == 400, body
    finally:
        served.close()
