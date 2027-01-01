"""Open a Workspace other than main (hosted-versions I2.2, US-12/13): every route and the socket take ?workspace=,
edits move only that Workspace's head, and claims, presence, leases, dialogs, undo and Import jobs stay in it.
Serve runs in dev identity mode on the Hosted fixture of test_serve_hosted; `alt` is made over POST /workspaces."""
import asyncio
import json
import re
import uuid

import aiohttp
import pytest

from freeshape.engine import wire
from freeshape.hosted import config as HC
from freeshape.hosted import db
from freeshape.hosted.lease import Lease
from test_hosted_claims import AS_BOB, BOB, _ask
from test_hosted_import_jobs import _upload, _wait, step_bytes  # noqa: F401  (step_bytes is a fixture)
from test_hosted_presence import _by_name, _until
from test_serve_canvas import png
from test_serve_hosted import EDIT, _next, hosted  # noqa: F401  (hosted is a fixture)

ALT = "?workspace=alt"
CLIENT, OTHER = "aaaaaaaa1", "bbbbbbbb1"


def _call(h, method, path, body=None, headers=None, client=CLIENT):
    """(status, reply) of a request under /documents/<the Bracket>; a JSON reply is parsed."""
    status, raw = h.request(method, f"/documents/{h.document}{path}", {"X-Client-Id": client, **(headers or {})}, body)
    return status, json.loads(raw) if raw[:1] == b"{" else raw


def _ok(h, method, path, body=None, expect=200, **kw):
    status, out = _call(h, method, path, body, **kw)
    assert status == expect, (method, path, status, out)
    return out


def _sql(h, query, *args):
    with db.connect(h.dsn) as conn:
        return conn.execute(query, args).fetchall()


def _head(h, workspace="main"):
    return _sql(h, "SELECT head::text FROM workspace WHERE document = %s AND name = %s AND deleted IS NULL",
                h.document, workspace)[0][0]


def _row(h, microversion):
    """(parents, Workspace name, ops) of a Microversion."""
    parents, name, ops = _sql(h, "SELECT m.parents::text[], w.name, m.ops FROM microversion m "
                                 "JOIN workspace w ON w.id = m.workspace WHERE m.id = %s", microversion)[0]
    return parents, name, ops


def _parts(h, query=""):
    """{part id: mesh key}; a mesh key is a hash of the part's geometry."""
    return {p.id: p.mesh for p in wire.from_wire(_ok(h, "GET", f"/tabs/T1/display{query}")).parts}


def _branch(h):
    """Start serve, open main and a new Workspace `alt` made from its head; return that head."""
    h.start()
    _ok(h, "POST", "/open", {})
    head = _head(h)
    _ok(h, "POST", "/workspaces", {"name": "alt"}, expect=201)
    assert _ok(h, "POST", f"/open{ALT}", {})["workspace"] == "alt"
    return head


def _edit(h, value, query=ALT):
    return _ok(h, "POST", f"/tabs/T1/edit{query}", {**EDIT, "value": value})


def test_an_edit_in_alt_moves_only_alt_from_the_branch_microversion(hosted):
    branch = _branch(hosted)
    before = _parts(hosted)
    assert _parts(hosted, ALT) == before
    _edit(hosted, 25)
    first = _head(hosted, "alt")
    assert _head(hosted) == branch and _parts(hosted) == before
    assert _parts(hosted, ALT) != before
    assert _row(hosted, first)[:2] == ([branch], "alt")
    _edit(hosted, 26)
    assert _row(hosted, _head(hosted, "alt"))[0] == [first] and _head(hosted) == branch


def test_claims_and_presence_in_alt_do_not_reach_main(hosted):
    hosted.grant(BOB, "edit")
    _branch(hosted)
    doc = str(hosted.document)
    url = f"http://127.0.0.1:{hosted.port}/ws?document={doc}"

    async def go():
        async with aiohttp.ClientSession() as s, \
                s.ws_connect(f"{url}&workspace=alt&client={CLIENT}") as a, \
                s.ws_connect(f"{url}&client={OTHER}", headers=AS_BOB) as b:
            assert (await _next(a, "hello"))["workspace"] == "alt"
            seen = await _until(b, lambda p: p)
            assert seen["workspace"] == "main" and list(_by_name(seen["people"])) == ["bob"]
            _ok(hosted, "POST", f"/tabs/T1/features/F2/dialog{ALT}", {}, expect=201)
            got = await _ask(a, doc, "sketch.open", workspace="alt", tab="T1", feature="F1")
            assert got["type"] == "sketch.opened", got
            _ok(hosted, "POST", "/tabs/T1/features/F2/dialog", {}, expect=201, headers=AS_BOB, client=OTHER)
            assert (await _ask(b, doc, "sketch.open", tab="T1", feature="F1"))["type"] == "sketch.opened"
    asyncio.run(asyncio.wait_for(go(), 180))


def test_a_lease_on_alt_does_not_refuse_main_and_an_unknown_workspace_is_404(hosted):
    hosted.start()
    _ok(hosted, "POST", "/workspaces", {"name": "alt"}, expect=201)
    other = Lease(lambda: db.connect(hosted.dsn), "host-b")
    assert other.take(hosted.document, "alt") is None
    _ok(hosted, "POST", "/open", {})
    assert _call(hosted, "POST", f"/open{ALT}", {})[0] == 409
    q = "?workspace=nosuch"
    for method, path in (("POST", "/open"), ("POST", "/close"), ("GET", "/tabs"), ("GET", "/tabs/T1/display"),
                         ("POST", "/tabs/T1/edit"), ("GET", "/archive"), ("GET", "/import-jobs"), ("GET", "/shares"),
                         ("GET", "/versions"), ("POST", "/versions"), ("GET", "/workspaces"), ("POST", "/workspaces"),
                         ("GET", "/thumbnail")):
        assert _call(hosted, method, path + q, {"name": "n"})[0] == 404, (method, path)
    assert [w["name"] for w in _ok(hosted, "GET", f"/workspaces{ALT}")["workspaces"]] == ["main", "alt"]
    assert _sql(hosted, "SELECT 1 FROM version") == []


def test_feature_mate_and_canvas_dialogs_work_in_alt(hosted):
    branch = _branch(hosted)
    got = _ok(hosted, "POST", f"/tabs/T1/features/F2/dialog{ALT}", {}, expect=201)
    base = f"/tabs/T1/dialog/{got['dialog']}"
    assert not _ok(hosted, "POST", f"{base}/update{ALT}", {"values": {"depth": 21}})["errors"]
    _ok(hosted, "POST", f"{base}/accept{ALT}", {})
    assert _head(hosted) == branch and _row(hosted, _head(hosted, "alt"))[0] == [branch]

    key = _ok_bytes(hosted, f"/tabs/T1/images{ALT}&name=a.png", png(4, 4))["blob"]
    made = _ok(hosted, "POST", f"/tabs/T1/features/dialog{ALT}", {"type": "canvas", "params": {"blob": key, "filename": "a.png"}},
               expect=201)
    _ok(hosted, "POST", f"/tabs/T1/dialog/{made['dialog']}/cancel{ALT}", {})

    tab = _ok(hosted, "POST", f"/tabs{ALT}", {"kind": "assembly"}, expect=201)["tab"]["id"]
    for _ in range(2):
        _ok(hosted, "POST", f"/tabs/{tab}/edit{ALT}", {"op": "insert", "tab": "T1"})
    did = _ok(hosted, "POST", f"/tabs/{tab}/mates/dialog{ALT}", {"type": "fastened"}, expect=201)["dialog"]
    _ok(hosted, "POST", f"/tabs/{tab}/mates/dialog/{did}/update{ALT}", {})
    _ok(hosted, "POST", f"/tabs/{tab}/mates/dialog/{did}/cancel{ALT}", {})
    assert _call(hosted, "GET", f"/tabs/{tab}/outputs")[0] == 404          # alt's new tab is not main's


def _ok_bytes(h, path, data):
    """POST `data` as application/octet-stream; the parsed reply."""
    import http.client
    c = http.client.HTTPConnection("127.0.0.1", h.port, timeout=60)
    try:
        c.request("POST", f"/documents/{h.document}{path}", data,
                  {"Content-Type": "application/octet-stream", "X-Client-Id": CLIENT})
        r = c.getresponse()
        raw = r.read()
    finally:
        c.close()
    assert r.status in (200, 201), raw
    return json.loads(raw)


def test_undo_takes_back_the_first_edit_made_in_alt_and_nothing_before_the_branch(hosted):
    hosted.start()
    _ok(hosted, "POST", "/open", {})
    _edit(hosted, 13, "")
    before = _parts(hosted)
    _ok(hosted, "POST", "/workspaces", {"name": "alt"}, expect=201)
    _ok(hosted, "POST", f"/open{ALT}", {})
    assert _call(hosted, "POST", f"/tabs/T1/edit{ALT}", {"op": "undo"})[0] == 400     # main's edit is not alt's
    _edit(hosted, 25)
    assert _parts(hosted, ALT) != before
    out = _ok(hosted, "POST", f"/tabs/T1/edit{ALT}", {"op": "undo"})
    assert out["type"] == "undone" and out["applied"] and not out["skipped"], out
    assert _parts(hosted, ALT) == before == _parts(hosted)


def test_a_renamed_document_has_its_new_name_in_every_workspace(hosted):
    _branch(hosted)
    _ok(hosted, "POST", "/rename", {"name": "Gadget"})
    assert _ok(hosted, "POST", f"/open{ALT}", {})["document"]["name"] == "Gadget"         # open through the rename
    _ok(hosted, "POST", f"/close{ALT}", {})
    assert _ok(hosted, "POST", f"/open{ALT}", {})["document"]["name"] == "Gadget"         # reopened
    _ok(hosted, "POST", f"/tabs{ALT}", {"kind": "studio"}, expect=201)                   # writes alt's manifest
    assert _ok(hosted, "GET", f"/tabs{ALT}")["document"]["name"] == "Gadget"


def test_metrics_names_the_workspace_of_the_workers_outside_main(hosted):
    hosted.config.write_text(f'admins = ["{HC.DEV_EMAIL}"]\n' + hosted.config.read_text())
    _branch(hosted)
    _parts(hosted), _parts(hosted, ALT)
    status, body = hosted.request("GET", "/metrics")
    text = body.decode()
    assert status == 200, text
    series = re.findall(r"^(freeshape_worker_rss_bytes\{.*\}) \d+$", text, re.M)
    assert len(series) == len(set(series)) == 2, text
    assert sum('workspace="alt"' in s for s in series) == 1, text


@pytest.mark.parametrize("fate", ["kept", "deleted"])
def test_an_import_job_lands_in_the_workspace_it_was_started_in(hosted, step_bytes, fate):
    main = _branch(hosted)
    doc = str(hosted.document)
    blob = _upload(hosted, doc, step_bytes)
    job = _ok(hosted, "POST", f"/tabs/T1/import-jobs{ALT}", {"blob": blob, "name": "repeated.step"})
    if fate == "deleted":
        _ok(hosted, "POST", f"/close{ALT}", {})
        wid = _sql(hosted, "SELECT id::text FROM workspace WHERE name = 'alt'")[0][0]
        _ok(hosted, "DELETE", f"/workspaces/{wid}")
    done = _wait(hosted, doc, [job["id"]], ("done", "failed"))[0][job["id"]]
    assert _head(hosted) == main
    if fate == "kept":
        assert done["state"] == "done", done
        head = _head(hosted, "alt")
        assert head != main and [o["op"] for o in _row(hosted, head)[2]] == ["set_stored_build", "add_feature"]
    else:
        assert done["state"] == "failed" and "Workspace" in done["reason"], done


def test_routes_that_refuse_unknown_query_keys_accept_workspace(hosted):
    _branch(hosted)
    assert _ok(hosted, "GET", f"/tabs/T1/features/types{ALT}")["types"]
    assert _ok(hosted, "GET", f"/tabs/T1/export{ALT}&format=step").startswith(b"ISO-10303-21")
    _, out = _call(hosted, "POST", f"/tabs/T1/sketch/import{ALT}&name=a.dxf", headers={"Content-Type": "application/octet-stream"})
    assert "query" not in out.get("error", "")             # refused for want of an open sketch, not for ?workspace=
    assert _call(hosted, "GET", f"/tabs/T1/features/types{ALT}&other=1")[0] == 400
