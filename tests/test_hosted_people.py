"""People (I2.2): the person row of each request, GET /me, the socket hello and the Microversion's person. Runs
`serve --hosted` in dev identity mode (X-Dev-Person names the person) on the fixtures of test_serve_hosted."""
import asyncio
import json
import uuid

import aiohttp

from freeshape.hosted import db
from freeshape.hosted.people import upsert
from test_serve_hosted import CLIENT, EDIT, _next, hosted  # noqa: F401  (hosted is a fixture)

ALICE, BOB = "alice@example.test", "bob@example.test"


def _people(h, email):
    with db.connect(h.dsn) as conn:
        return conn.execute("SELECT id, name FROM person WHERE email = %s", (email,)).fetchall()


def _me(h, email):
    status, body = h.request("GET", "/me", {"X-Dev-Person": email})
    assert status == 200, body
    return json.loads(body)


def test_the_first_request_by_an_email_makes_one_person_and_a_second_makes_none(hosted):
    hosted.start()
    assert _people(hosted, ALICE) == []
    assert hosted.request("GET", "/documents", {"X-Dev-Person": ALICE})[0] == 200
    (row,) = _people(hosted, ALICE)
    assert hosted.request("GET", "/documents", {"X-Dev-Person": ALICE})[0] == 200
    assert _me(hosted, ALICE)["id"] == str(row[0])
    assert _people(hosted, ALICE) == [row]
    with db.connect(hosted.dsn) as conn:
        assert conn.execute("SELECT count(*) FROM person WHERE email = %s", (ALICE,)).fetchone()[0] == 1


def test_me_returns_the_person_and_whether_they_are_an_admin(hosted):
    hosted.config.write_text(f'admins = ["{BOB}"]\n' + hosted.config.read_text())
    hosted.start()
    me = _me(hosted, ALICE)
    assert me == {"id": str(_people(hosted, ALICE)[0][0]), "email": ALICE, "name": "alice", "admin": False}
    assert _me(hosted, BOB)["admin"] is True
    assert hosted.request("GET", "/me")[0] == 200                      # the dev config's fixed person
    assert hosted.request("POST", "/me", {"X-Dev-Person": ALICE})[0] == 405


def test_the_hello_on_the_socket_names_the_person(hosted):
    hosted.start()
    doc = str(hosted.document)
    hosted.grant(ALICE, "view")                                        # I2.3: the Bracket is the dev person's
    assert hosted.request("POST", f"/documents/{doc}/open", {"X-Dev-Person": ALICE})[0] == 200
    me = _me(hosted, ALICE)

    async def go():
        async with aiohttp.ClientSession() as s, \
                s.ws_connect(f"http://127.0.0.1:{hosted.port}/ws?client={CLIENT}&document={doc}",
                             headers={"X-Dev-Person": ALICE}) as ws:
            hello = await _next(ws, "hello")
            assert hello["person"] == {"id": me["id"], "name": "alice", "email": ALICE}
            await ws.send_json({"type": "hello"})                   # a hello asked for again names them too
            assert (await _next(ws, "hello"))["person"]["id"] == me["id"]
    asyncio.run(asyncio.wait_for(go(), 120))


def test_an_edit_over_the_socket_records_a_microversion_with_that_persons_id(hosted):
    hosted.start()
    doc = str(hosted.document)
    hosted.grant(ALICE, "edit")                                        # I2.3: the Bracket is the dev person's
    hosted.grant(BOB, "edit")
    assert hosted.request("POST", f"/documents/{doc}/open", {"X-Dev-Person": ALICE})[0] == 200
    ids = {e: _me(hosted, e)["id"] for e in (ALICE, BOB)}

    async def edit(email, n):
        async with aiohttp.ClientSession() as s, \
                s.ws_connect(f"http://127.0.0.1:{hosted.port}/ws?client={CLIENT}&document={doc}",
                             headers={"X-Dev-Person": email}) as ws:
            await _next(ws, "hello")
            await ws.send_json({"type": "edit", "id": n, "document": doc, "tab": "T1",
                                "edit": {**EDIT, "value": 10 + n}})
            assert (await _next(ws, "edited"))["id"] == n
    asyncio.run(asyncio.wait_for(edit(ALICE, 1), 120))
    asyncio.run(asyncio.wait_for(edit(BOB, 2), 120))
    with db.connect(hosted.dsn) as conn:
        who = [str(r[0]) for r in conn.execute(
            "SELECT person FROM microversion WHERE document = %s AND summary LIKE 'set_param%%' ORDER BY created",
            (hosted.document,)).fetchall()]
    assert who == [ids[ALICE], ids[BOB]]


def test_a_new_document_is_owned_by_its_creator_and_its_first_microversion_names_them(hosted):
    hosted.start()
    status, body = hosted.request("POST", "/documents", {"X-Dev-Person": ALICE}, {"name": "Widget"})
    assert status == 201, body
    doc, me = json.loads(body)["id"], _me(hosted, ALICE)["id"]
    hosted.grant(BOB, "edit", doc)                                     # I2.3: Bob may rename it once Alice shares it
    assert hosted.request("POST", f"/documents/{doc}/rename", {"X-Dev-Person": BOB}, {"name": "Gadget"})[0] == 200
    with db.connect(hosted.dsn) as conn:
        owner = conn.execute("SELECT owner FROM document WHERE id = %s", (uuid.UUID(doc),)).fetchone()[0]
        who = [str(r[0]) for r in conn.execute("SELECT person FROM microversion WHERE document = %s ORDER BY created",
                                               (uuid.UUID(doc),)).fetchall()]
        assert conn.execute("SELECT count(*) FROM person WHERE email LIKE '%%invalid' AND id <> %s",   # but the fixture's
                            (hosted.person,)).fetchone()[0] == 0
    assert str(owner) == me and who == [me, _me(hosted, BOB)["id"]]


def test_a_changed_display_name_is_written_to_the_same_row(pg_dsn):
    import functools
    with db.connect(pg_dsn) as conn:
        db.migrate(conn)
    connect = functools.partial(db.connect, pg_dsn)
    first = upsert(connect, "carol@example.test", "Carol")
    again = upsert(connect, "carol@example.test", "Carol")
    renamed = upsert(connect, "carol@example.test", "Carol Jones")
    assert first.id == again.id == renamed.id and renamed.name == "Carol Jones"
    with db.connect(pg_dsn) as conn:
        assert conn.execute("SELECT count(*), max(name) FROM person WHERE email = 'carol@example.test'").fetchone() \
            == (1, "Carol Jones")
