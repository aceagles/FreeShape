"""Grants and the one access check (I2.3, freeshape/hosted/access.py): every Document route and every socket
subscribe, edit and sketch message of `serve --hosted` asks access.check first. Without view the answer is 404, with
view but not the action 403. Runs serve in dev identity mode (X-Dev-Person names the person) on the Hosted fixture of
test_serve_hosted: its Bracket is owned by the dev person, who makes the requests that carry no X-Dev-Person."""
import asyncio
import functools
import json
import re
import types
import uuid

import aiohttp
import pytest

from freeshape import serve as SV
from freeshape.engine import wire
from freeshape.hosted import db
from freeshape.hosted.access import Access, Forbidden, NotFound
from freeshape.hosted.people import Person
from test_serve_hosted import CLIENT, EDIT, _next, hosted  # noqa: F401  (hosted is a fixture)

BOB, ADMIN = "bob@example.test", "ops@example.test"
AS_BOB = {"X-Dev-Person": BOB}
DIALOG = "0123456789abcdef"
IMAGE = "ab" * 32
UPLOAD = "cd" * 16
WORKSPACE = "00000000-0000-0000-0000-000000000000"


def _open(h):
    doc = str(h.document)
    status, body = h.request("POST", f"/documents/{doc}/open")
    assert status == 200, body
    return doc


def _edit(h, doc, headers=None, value=13):
    return h.request("POST", f"/documents/{doc}/tabs/T1/edit", headers, {**EDIT, "value": value})


def _listed(h, headers=None):
    status, body = h.request("GET", "/documents", headers)
    assert status == 200, body
    return {d["id"]: d.get("role") for d in json.loads(body)["documents"]}


def _team(h, *emails):
    """A team holding the people with `emails` (made when new); its id."""
    team = uuid.uuid4()
    with db.connect(h.dsn) as conn:
        conn.execute("INSERT INTO team (id, name) VALUES (%s, %s)", (team, "Makers"))
        for email in emails:
            who = conn.execute("INSERT INTO person (id, email, name) VALUES (%s, %s, %s) ON CONFLICT (email) "
                               "DO UPDATE SET email = EXCLUDED.email RETURNING id",
                               (uuid.uuid4(), email, email.split("@")[0])).fetchone()[0]
            conn.execute("INSERT INTO team_member (team, person) VALUES (%s, %s)", (team, who))
        conn.commit()
    return team


def _grant_team(h, team, role):
    with db.connect(h.dsn) as conn:
        conn.execute('INSERT INTO "grant" (document, principal_kind, principal, role, granted_by) '
                     "VALUES (%s, 'team', %s, %s, %s) ON CONFLICT (document, principal_kind, principal) "
                     "DO UPDATE SET role = EXCLUDED.role", (h.document, team, role, h.person))
        conn.commit()


# --------------------------------------------------------------------------- person and team grants over HTTP


def test_a_stranger_gets_404_then_a_view_grant_allows_reads_and_an_edit_grant_allows_edits(hosted):
    hosted.start()
    doc = _open(hosted)
    assert _listed(hosted) == {doc: "owner"}
    unknown = hosted.request("GET", f"/documents/{uuid.uuid4()}/tabs", AS_BOB)
    assert unknown[0] == 404
    assert hosted.request("GET", f"/documents/{doc}/tabs", AS_BOB) == unknown     # the same answer: nothing revealed
    assert hosted.request("GET", f"/documents/{doc}/tabs?workspace=other", AS_BOB)[0] == 404
    assert _edit(hosted, doc, AS_BOB)[0] == 404
    assert hosted.request("DELETE", f"/documents/{doc}", AS_BOB)[0] == 404
    assert _listed(hosted, AS_BOB) == {}
    before = hosted.microversions()

    hosted.grant(BOB, "view")
    status, body = hosted.request("GET", f"/documents/{doc}/tabs", AS_BOB)
    assert status == 200 and json.loads(body)["document"]["id"] == doc
    assert hosted.request("GET", f"/documents/{doc}/tabs/T1/outputs", AS_BOB)[0] == 200
    assert _listed(hosted, AS_BOB) == {doc: "view"}
    status, body = _edit(hosted, doc, AS_BOB)
    assert status == 403 and b"edit" in body, body
    assert hosted.request("POST", f"/documents/{doc}/rename", AS_BOB, {"name": "Mine"})[0] == 403
    assert hosted.microversions() == before                                       # nothing was written

    hosted.grant(BOB, "edit")
    status, body = _edit(hosted, doc, AS_BOB)
    assert status == 200, body
    assert hosted.microversions() == before + 1
    assert _listed(hosted, AS_BOB) == {doc: "edit"}
    assert hosted.request("DELETE", f"/documents/{doc}", AS_BOB)[0] == 403         # delete is the owner's
    assert hosted.request("DELETE", f"/documents/{doc}")[0] == 200


def test_a_team_grant_gives_its_members_the_same_rights(hosted):
    hosted.start()
    doc = _open(hosted)
    team = _team(hosted, BOB)
    assert hosted.request("GET", f"/documents/{doc}/tabs", AS_BOB)[0] == 404
    _grant_team(hosted, team, "view")
    assert hosted.request("GET", f"/documents/{doc}/tabs", AS_BOB)[0] == 200
    assert _listed(hosted, AS_BOB) == {doc: "view"}
    assert _edit(hosted, doc, AS_BOB)[0] == 403
    _grant_team(hosted, team, "edit")
    assert _edit(hosted, doc, AS_BOB)[0] == 200
    assert _listed(hosted, AS_BOB) == {doc: "edit"}
    assert hosted.request("GET", f"/documents/{doc}/tabs", {"X-Dev-Person": "carol@example.test"})[0] == 404


def test_an_admin_named_in_the_config_can_view_any_document(hosted):
    hosted.config.write_text(f'admins = ["{ADMIN}"]\n' + hosted.config.read_text())
    hosted.start()
    doc = _open(hosted)
    status, body = hosted.request("GET", f"/documents/{doc}/tabs", {"X-Dev-Person": ADMIN})
    assert status == 200, body
    assert _listed(hosted, {"X-Dev-Person": ADMIN}) == {doc: "admin"}
    assert hosted.request("GET", f"/documents/{doc}/tabs", AS_BOB)[0] == 404       # no other person


# --------------------------------------------------------------------------- the socket


def test_a_socket_without_view_is_refused_subscribe_edit_sketch_open_and_dialog_open(hosted):
    hosted.start()
    doc = _open(hosted)
    before = hosted.microversions()
    sketch = {"type": "sketch.open", "id": 7, "document": doc, "tab": "T1", "plane": {"kind": "std", "name": "Top"}}

    async def stranger():
        async with aiohttp.ClientSession() as s, \
                s.ws_connect(f"http://127.0.0.1:{hosted.port}/ws?client={CLIENT}&document={doc}",
                             headers=AS_BOB) as ws:
            first = await _next(ws, "error")                    # the subscribe the URL asked for
            assert first["document"] == doc and first["message"] == "the Document is not open"
            await ws.send_json({"type": "subscribe", "document": doc})
            assert (await _next(ws, "error"))["message"] == "the Document is not open"
            await ws.send_json({"type": "edit", "id": 1, "document": doc, "tab": "T1", "edit": EDIT})
            refused = await _next(ws, "error")
            assert refused["id"] == 1 and refused["message"] == "the message must name an open Document"
            await ws.send_json(sketch)
            refused = await _next(ws, "error")
            assert refused["id"] == 7 and refused["for"] == "sketch.open" and "open Document" in refused["message"]
    asyncio.run(asyncio.wait_for(stranger(), 120))
    dialog = f"/documents/{doc}/tabs/T1/features/F2/dialog"
    assert hosted.request("POST", dialog, {**AS_BOB, "X-Client-Id": CLIENT})[0] == 404

    hosted.grant(BOB, "view")

    async def viewer():
        async with aiohttp.ClientSession() as s, \
                s.ws_connect(f"http://127.0.0.1:{hosted.port}/ws?client={CLIENT}&document={doc}",
                             headers=AS_BOB) as ws:
            assert (await _next(ws, "hello"))["document"]["id"] == doc
            await ws.send_json({"type": "edit", "id": 2, "document": doc, "tab": "T1", "edit": EDIT})
            refused = await _next(ws, "error")
            assert refused["id"] == 2 and "may not edit" in refused["message"]
            await ws.send_json(sketch)
            refused = await _next(ws, "error")
            assert refused["id"] == 7 and "may not edit" in refused["message"]
    asyncio.run(asyncio.wait_for(viewer(), 120))
    assert hosted.request("POST", dialog, {**AS_BOB, "X-Client-Id": CLIENT})[0] == 403
    assert hosted.microversions() == before


# --------------------------------------------------------------------------- server-wide routes (ADR 0020)


def test_the_file_routes_and_the_export_to_root_post_are_404_in_hosted_mode(hosted):
    hosted.start()
    doc = _open(hosted)
    for method, path, body in [("GET", "/files", None), ("GET", "/files/parts", None),
                               ("POST", "/files/parts/rescan", {}),
                               ("POST", f"/documents/{doc}/tabs/T1/export", {"root": "out", "name": "x"})]:
        status, reply = hosted.request(method, path, None, body)
        assert status == 404 and json.loads(reply)["error"] == "not available in hosted mode", (path, reply)
    assert hosted.request("GET", f"/documents/{doc}/tabs/T1/export")[0] != 404     # a download is still a view


# --------------------------------------------------------------------------- every Document route is checked

def _verbs(pattern):
    """The words of the last alternation group of a route pattern, e.g. (update|accept|cancel)."""
    return re.findall(r"\(([a-z]+(?:\|[a-z]+)+)\)", pattern.pattern)[-1].split("|")


# One entry per pattern of Document paths in serve (a module-level re.Pattern that starts "^/documents/("): paths that
# between them reach every route `_match` resolves from that pattern. `d` is "/documents/<id>", `t` its tab T1. A new
# pattern in serve gets a line here and its routes an action in serve._DOC_ACTIONS; the tests below then cover it.
_DOC_PATTERN_PATHS = {
    "_HOSTED_DOC_PATH": lambda d, t: [d],
    "_VERSION_PATH": lambda d, t: [f"{d}/versions/{UPLOAD}", f"{d}/versions/{UPLOAD}/studios"],
    "_DOC_PATH": lambda d, t: [t] + [f"{d}/{v}" for v in SV._DOC_VERBS] + [f"{t}/{e}" for e in SV._EDGE_METHODS],
    "_IMPORT_PATH": lambda d, t: [f"{t}/import"],
    "_IMAGE_PATH": lambda d, t: [f"{t}/images", f"{t}/images/{IMAGE}"],
    "_EXPORT_PATH": lambda d, t: [f"{t}/export"],
    "_DRAWING_EXPORT_PATH": lambda d, t: [f"{t}/drawing.{v}" for v in _verbs(SV._DRAWING_EXPORT_PATH)],
    "_DIALOG_PATH": lambda d, t: [f"{t}/features/F2/dialog", f"{t}/features/dialog", f"{t}/features/types"]
    + [f"{t}/dialog/{DIALOG}/{v}" for v in _verbs(SV._DIALOG_PATH)],
    "_MATE_PATH": lambda d, t: [f"{t}/mates/dialog"] + [f"{t}/mates/dialog/{DIALOG}/{v}" for v in _verbs(SV._MATE_PATH)],
    "_RELATION_PATH": lambda d, t: ([f"{t}/relations/dialog"]
                                    + [f"{t}/relations/dialog/{DIALOG}/{v}" for v in _verbs(SV._RELATION_PATH)]),
    "_THUMB_PATH": lambda d, t: [f"{d}/thumbnail"],
    "_UPLOAD_PATH": lambda d, t: [f"{d}/uploads", f"{d}/uploads/{UPLOAD}", f"{d}/uploads/{UPLOAD}/complete",
                                  f"{d}/uploads/{UPLOAD}/0"],
    "_IMPORT_JOB_PATH": lambda d, t: [f"{t}/import-jobs", f"{d}/import-jobs"]
    + [f"{d}/import-jobs/{UPLOAD}/{v}" for v in _verbs(SV._IMPORT_JOB_PATH)],
    "_MESH_PATH": lambda d, t: [f"{d}/meshes/{'a' * 64}"],
    "_WORKSPACES_PATH": lambda d, t: [f"{d}/workspaces", f"{d}/workspaces/{WORKSPACE}"],
}
# `_respond` turns another method on these routes into a route of its own: route -> (that route, its method).
_METHOD_ROUTES = {"tabs": ("tabs.add", "POST"), "export": ("export.save", "POST"), "shares": ("shares.put", "PUT"),
                  "versions": ("versions.add", "POST"),
                  "thumbnail": ("thumbnail.put", "POST"), "uploads.status": ("uploads.drop", "DELETE"),
                  "workspaces.list": ("workspaces.create", "POST"),
                  "workspaces.rename": ("workspaces.delete", "DELETE"),
                  "link-updates": ("link-updates.apply", "POST")}


def _document_routes(doc="d0c"):
    """[(route, method, path)] for every route serve's route table resolves with a Document id under --hosted."""
    d = f"/documents/{doc}"
    fake = types.SimpleNamespace(hosted=object(), _single=None)
    found = []
    for name, paths in _DOC_PATTERN_PATHS.items():
        for path in paths(d, f"{d}/tabs/T1"):
            assert getattr(SV, name).match(path), (name, path)
            route, doc_id, _, want = SV._Server._match(fake, path)
            assert doc_id == doc, path
            found.append((route, want, path))
            if route in _METHOD_ROUTES:
                found.append((*_METHOD_ROUTES[route], path))
    return found


def test_every_document_route_pattern_is_known_to_this_test():
    """A new pattern of Document paths must be added to `_DOC_PATTERN_PATHS`, so its routes get an access action."""
    patterns = {name for name, value in vars(SV).items()
                if isinstance(value, re.Pattern) and value.pattern.startswith("^/documents/(")}
    assert patterns == set(_DOC_PATTERN_PATHS)


def test_every_document_route_has_an_access_action():
    routes = {route for route, _, _ in _document_routes()}
    missing = sorted(r for r in routes if SV._Server._doc_action(r) is None)
    assert missing == [], f"Document routes with no access action in serve._DOC_ACTIONS: {missing}"
    assert routes == set(SV._DOC_ACTIONS)                     # and the table names no route that does not exist
    assert SV._Server._doc_action("a.route.nobody.listed") is None    # which `_refused` turns into a 404


def test_a_stranger_gets_404_and_a_viewer_403_on_every_route_that_needs_more(hosted):
    hosted.start()
    doc = _open(hosted)
    viewer = "viewer@example.test"
    hosted.grant(viewer, "view")
    before = hosted.microversions()
    for route, method, path in _document_routes(doc):
        body = {} if method == "POST" else None
        status, reply = hosted.request(method, path, AS_BOB, body)
        assert status == 404, (route, path, status, reply)
        status, reply = hosted.request(method, path, {"X-Dev-Person": viewer}, body)
        if route in SV._HOSTED_UNAVAILABLE:
            assert status == 404, (route, status, reply)
        elif SV._DOC_ACTIONS[route] == "view":
            assert status != 403, (route, path, status, reply)
        else:
            assert status == 403, (route, path, status, reply)
    assert hosted.microversions() == before
    _open(hosted)                                              # the viewer may have closed it: close is a view
    assert hosted.request("GET", f"/documents/{doc}/tabs")[0] == 200            # the owner is untouched


def test_a_viewer_downloads_a_drawing_sheet_and_a_stranger_gets_404(hosted):
    """I4.10, I4.11 under --hosted: the drawing downloads read the open session and write nothing, so they are views."""
    hosted.start()
    doc = _open(hosted)
    part = wire.from_wire(hosted.request("GET", f"/documents/{doc}/tabs/T1/outputs")[1]).parts[0].id
    status, body = hosted.request("POST", f"/documents/{doc}/tabs", None, {"kind": "drawing", "name": "Sheet"})
    assert status == 201, body
    tab = json.loads(body)["tab"]["id"]
    source = {"kind": "studio", "tab": "T1", "part": part, "studio_name": "bracket"}
    for op in ({"op": "set_source", "source": source}, {"op": "auto_layout"}):
        status, body = hosted.request("POST", f"/documents/{doc}/tabs/{tab}/edit", None, op)
        assert status == 200, body
    viewer = {"X-Dev-Person": "viewer@example.test"}
    hosted.grant("viewer@example.test", "view")
    before = hosted.microversions()
    for ext, starts in (("svg", b"<"), ("dxf", b""), ("pdf", b"%PDF")):
        path = f"/documents/{doc}/tabs/{tab}/drawing.{ext}"
        assert hosted.request("GET", path, AS_BOB)[0] == 404
        status, body = hosted.request("GET", path, viewer)
        assert status == 200 and len(body) > 100 and body.lstrip().startswith(starts), (ext, status, body[:200])
    assert hosted.request("GET", f"/documents/{doc}/tabs/T1/drawing.svg", viewer)[0] == 400    # not a Drawing tab
    assert hosted.microversions() == before


# --------------------------------------------------------------------------- access.check itself


def test_check_answers_by_role_and_treats_deleted_or_bad_ids_as_not_found(pg_dsn):
    connect = functools.partial(db.connect, pg_dsn)
    with connect() as conn:
        db.migrate(conn)
    people = {k: Person(uuid.uuid4(), f"{k}@example.test", k) for k in ("owner", "editor", "viewer", "nobody", "ops")}
    doc = uuid.uuid4()
    with connect() as conn:
        for p in people.values():
            conn.execute("INSERT INTO person (id, email, name) VALUES (%s, %s, %s)", (p.id, p.email, p.name))
        conn.execute("INSERT INTO document (id, name, owner) VALUES (%s, 'd', %s)", (doc, people["owner"].id))
        for who, role in (("editor", "edit"), ("viewer", "view")):
            conn.execute('INSERT INTO "grant" (document, principal_kind, principal, role, granted_by) '
                         "VALUES (%s, 'person', %s, %s, %s)", (doc, people[who].id, role, people["owner"].id))
        conn.commit()
    access = Access(connect, ["ops@example.test"])
    d = str(doc)
    want = {"owner": {"view", "edit", "share", "delete"}, "ops": {"view", "edit", "share", "delete"},
            "editor": {"view", "edit"}, "viewer": {"view"}, "nobody": set()}
    for who, allowed in want.items():
        for action in ("view", "edit", "share", "delete"):
            if action in allowed:
                access.check(people[who], action, d)
            elif "view" in allowed:
                with pytest.raises(Forbidden):
                    access.check(people[who], action, d)
            else:
                with pytest.raises(NotFound):
                    access.check(people[who], action, d)
    for bad in ("not-a-uuid", str(uuid.uuid4()), None):
        with pytest.raises(NotFound):
            access.check(people["owner"], "view", bad)
    with pytest.raises(NotFound):
        access.check(None, "view", d)
    with pytest.raises(ValueError):
        access.check(people["owner"], "own", d)
    with connect() as conn:
        conn.execute("UPDATE document SET deleted = now() WHERE id = %s", (doc,))
        conn.commit()
    with pytest.raises(NotFound):
        access.check(people["ops"], "view", d)
    assert access.list_documents(people["ops"]) == []
