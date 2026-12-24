"""Sharing and teams (I2.4): GET and PUT /documents/<id>/shares, and the admin team routes of `serve --hosted`. Runs
serve in dev identity mode on the Hosted fixture of test_serve_hosted: its Bracket is owned by the dev person, who makes
the requests that carry no X-Dev-Person."""
import asyncio
import http.client
import json
import uuid

import aiohttp

from freeshape.hosted import db
from test_serve_hosted import CLIENT, _next, hosted  # noqa: F401  (hosted is a fixture)

BOB, CAROL, ADMIN, NEW = "bob@example.test", "carol@example.test", "ops@example.test", "new@example.test"
AS = lambda email: {"X-Dev-Person": email}        # noqa: E731


def call(h, method, path, who=None, body=None):
    """(status, parsed JSON) of a request with a JSON body, any method."""
    c = http.client.HTTPConnection("127.0.0.1", h.port, timeout=60)
    try:
        headers = dict(AS(who) if who else {})
        data = None
        if body is not None:
            headers["Content-Type"] = "application/json"
            data = json.dumps(body)
        c.request(method, path, body=data, headers=headers)
        r = c.getresponse()
        raw = r.read()
        return r.status, json.loads(raw) if raw else None
    finally:
        c.close()


def _shares_path(h):
    return f"/documents/{h.document}/shares"


def _put(h, grants, who=None):
    return call(h, "PUT", _shares_path(h), who, {"grants": grants})


def _view(h, who):
    """200 when `who` may view the Document, 404 when not (the shares list is a view-action route)."""
    return call(h, "GET", _shares_path(h), who)[0]


def _admin_server(h):
    h.config.write_text(f'admins = ["{ADMIN}"]\n' + h.config.read_text())
    h.start()
    call(h, "GET", "/me", BOB)                             # people exist once they have made a request
    call(h, "GET", "/me", ADMIN)


def test_owner_shares_with_bob_who_reads_the_list_but_cannot_change_it(hosted):
    hosted.start()
    status, out = call(hosted, "GET", _shares_path(hosted))
    assert status == 200 and out["grants"] == [] and out["owner"]["email"] == "dev@freeshape.invalid", out
    assert _view(hosted, BOB) == 404
    status, out = _put(hosted, [{"kind": "person", "email": BOB, "role": "view"}])
    assert status == 200, out
    assert [(g["kind"], g["email"], g["role"]) for g in out["grants"]] == [("person", BOB, "view")]
    status, seen = call(hosted, "GET", _shares_path(hosted), BOB)
    assert status == 200 and seen == out
    assert set(seen["grants"][0]) == {"kind", "id", "name", "email", "role"}
    assert _view(hosted, BOB) == 200
    assert _put(hosted, [{"kind": "person", "email": BOB, "role": "edit"}], BOB)[0] == 403
    assert call(hosted, "GET", _shares_path(hosted), BOB)[1] == seen          # nothing changed
    assert call(hosted, "GET", _shares_path(hosted), CAROL)[0] == 404          # a stranger may not even read it


def test_put_replaces_the_list_and_removes_access(hosted):
    hosted.start()
    assert _put(hosted, [{"kind": "person", "email": BOB, "role": "view"},
                         {"kind": "person", "email": CAROL, "role": "edit"}])[0] == 200
    assert _view(hosted, BOB) == 200 and _view(hosted, CAROL) == 200
    status, out = _put(hosted, [{"kind": "person", "email": BOB, "role": "edit"}])
    assert status == 200 and [(g["email"], g["role"]) for g in out["grants"]] == [(BOB, "edit")]
    assert _view(hosted, CAROL) == 404 and _view(hosted, BOB) == 200
    assert _put(hosted, [])[0] == 200 and _view(hosted, BOB) == 404


def test_an_admin_makes_a_team_adds_bob_and_the_owner_shares_with_it(hosted):
    _admin_server(hosted)
    assert call(hosted, "POST", "/teams", BOB, {"name": "Makers"})[0] == 403        # not an admin
    assert call(hosted, "GET", "/teams", BOB)[0] == 403
    assert call(hosted, "POST", "/teams", None, {"name": "Makers"})[0] == 403       # the dev owner is no admin either
    status, team = call(hosted, "POST", "/teams", ADMIN, {"name": "Makers"})
    assert status == 201 and team["name"] == "Makers" and team["members"] == [], team
    assert call(hosted, "POST", "/teams", ADMIN, {"name": "makers"})[0] == 409
    status, team = call(hosted, "PUT", f"/teams/{team['id']}/members", ADMIN, {"emails": [BOB.upper(), CAROL]})
    assert status == 200 and [m["email"] for m in team["members"]] == [BOB, CAROL], team   # BOB matched, not duplicated
    assert call(hosted, "PUT", f"/teams/{team['id']}/members", BOB, {"emails": [BOB]})[0] == 403
    status, listed = call(hosted, "GET", "/teams", ADMIN)
    assert status == 200 and [t["id"] for t in listed["teams"]] == [team["id"]]
    assert _view(hosted, BOB) == 404
    status, out = _put(hosted, [{"kind": "team", "id": team["id"], "role": "view"}])
    assert status == 200 and out["grants"][0]["name"] == "Makers" and out["grants"][0]["email"] is None, out
    assert _view(hosted, BOB) == 200 and _view(hosted, CAROL) == 200
    call(hosted, "PUT", f"/teams/{team['id']}/members", ADMIN, {"emails": [CAROL]})
    assert _view(hosted, BOB) == 404 and _view(hosted, CAROL) == 200
    assert call(hosted, "DELETE", f"/teams/{team['id']}", BOB)[0] == 403
    assert call(hosted, "DELETE", f"/teams/{team['id']}", ADMIN) == (200, {"deleted": team["id"]})
    assert call(hosted, "DELETE", f"/teams/{team['id']}", ADMIN)[0] == 404
    assert _view(hosted, CAROL) == 404
    assert call(hosted, "GET", _shares_path(hosted))[1]["grants"] == []         # the grant went with the team
    assert call(hosted, "PUT", "/teams/not-a-uuid/members", ADMIN, {"emails": []})[0] == 404


def test_sharing_with_an_email_before_that_person_exists_holds_at_their_first_request(hosted):
    hosted.start()
    with db.connect(hosted.dsn) as conn:
        assert conn.execute("SELECT count(*) FROM person WHERE email = %s", (NEW,)).fetchone()[0] == 0
    status, out = _put(hosted, [{"kind": "person", "email": "New@Example.test", "role": "view"}])
    assert status == 200 and out["grants"][0]["email"] == NEW, out
    with db.connect(hosted.dsn) as conn:
        assert conn.execute("SELECT count(*) FROM person WHERE email = %s", (NEW,)).fetchone()[0] == 1
    assert _view(hosted, NEW) == 200                                           # their first request
    with db.connect(hosted.dsn) as conn:
        assert conn.execute("SELECT count(*) FROM person WHERE lower(email) = %s", (NEW,)).fetchone()[0] == 1


def test_bad_bodies_are_400_and_change_nothing(hosted):
    _admin_server(hosted)
    _, team = call(hosted, "POST", "/teams", ADMIN, {"name": "T"})
    good = {"kind": "person", "email": BOB, "role": "view"}
    assert _put(hosted, [good])[0] == 200
    owner = "dev@freeshape.invalid"
    for bad in ([{"kind": "group", "email": BOB, "role": "view"}],
                [{"kind": "person", "email": BOB, "role": "owner"}],
                [{"kind": "person", "email": BOB, "role": "admin"}],
                [{"kind": "person", "email": "not-an-email", "role": "view"}],
                [{"kind": "person", "id": team["id"], "role": "view"}],
                [{"kind": "team", "email": BOB, "role": "view"}],
                [{"kind": "team", "id": "nope", "role": "view"}],
                [{"kind": "team", "id": str(uuid.uuid4()), "role": "view"}],
                [{"kind": "person", "email": BOB, "role": "view", "extra": 1}],
                [{"kind": "person", "email": BOB}],
                [good, {**good, "role": "edit"}],
                [good, {"kind": "person", "email": CAROL, "role": "view"}, {"kind": "person", "email": owner,
                                                                           "role": "view"}],
                ["bob"], [1]):
        assert _put(hosted, bad)[0] == 400, bad
    for body in ({}, {"grants": "x"}, {"grants": [], "more": 1}, []):
        assert call(hosted, "PUT", _shares_path(hosted), None, body)[0] == 400, body
    assert call(hosted, "POST", "/teams", ADMIN, {"name": ""})[0] == 400
    assert call(hosted, "POST", "/teams", ADMIN, {"name": 5})[0] == 400
    assert call(hosted, "PUT", f"/teams/{team['id']}/members", ADMIN, {"emails": ["x"]})[0] == 400
    assert call(hosted, "PUT", f"/teams/{team['id']}/members", ADMIN, {"emails": "x"})[0] == 400
    out = call(hosted, "GET", _shares_path(hosted))[1]
    assert [(g["email"], g["role"]) for g in out["grants"]] == [(BOB, "view")]      # every refusal left it as it was
    with db.connect(hosted.dsn) as conn:
        assert conn.execute("SELECT count(*) FROM person WHERE email = %s", ("not-an-email",)).fetchone()[0] == 0
    assert call(hosted, "GET", f"/documents/{uuid.uuid4()}/shares")[0] == 404


def test_a_socket_that_loses_view_gets_closed_and_no_more_pushes(hosted):
    hosted.start()
    doc = str(hosted.document)
    assert hosted.request("POST", f"/documents/{doc}/open")[0] == 200
    assert _put(hosted, [{"kind": "person", "email": BOB, "role": "view"}])[0] == 200

    async def go():
        async with aiohttp.ClientSession() as s, \
                s.ws_connect(f"http://127.0.0.1:{hosted.port}/ws?client={CLIENT}&document={doc}", headers=AS(BOB)) as ws:
            assert (await _next(ws, "hello"))["document"]["id"] == doc
            assert await asyncio.get_running_loop().run_in_executor(None, lambda: _put(hosted, [])[0]) == 200
            closed = await _next(ws, "closed")
            assert closed["document"] == doc and closed["reason"] == "access removed"
            edit = {"op": "set_param", "feature": "F2", "key": "depth", "value": 14}
            assert hosted.request("POST", f"/documents/{doc}/tabs/T1/edit", None, edit)[0] == 200
            try:
                msg = await asyncio.wait_for(ws.receive(), 2)
                assert msg.type != aiohttp.WSMsgType.TEXT or json.loads(msg.data)["type"] != "changed", msg.data
            except asyncio.TimeoutError:
                pass                                                          # nothing was pushed
    asyncio.run(asyncio.wait_for(go(), 120))


def test_first_request_in_another_case_finds_the_person_made_by_sharing(hosted):
    hosted.start()
    assert _put(hosted, [{"kind": "person", "email": NEW, "role": "view"}])[0] == 200
    assert _view(hosted, "New@Example.TEST") == 200
    with db.connect(hosted.dsn) as conn:
        assert conn.execute("SELECT count(*) FROM person WHERE lower(email) = %s", (NEW,)).fetchone()[0] == 1


def test_list_names_the_owner_and_open_says_the_role(hosted):
    """I2.5: GET /documents has each Document's owner ({name, email}); the open reply has the person's role."""
    hosted.start()
    assert _put(hosted, [{"kind": "person", "email": BOB, "role": "view"}])[0] == 200
    for who, role in ((None, "owner"), (BOB, "view")):
        status, out = call(hosted, "GET", "/documents", who)
        assert status == 200, out
        row = next(d for d in out["documents"] if d["id"] == str(hosted.document))
        assert status == 200 and row["role"] == role and row["owner"]["email"] == "dev@freeshape.invalid", row
        assert set(row["owner"]) == {"name", "email"}
        status, opened = call(hosted, "POST", f"/documents/{hosted.document}/open", who, {})
        assert status == 200 and opened["role"] == role, opened
