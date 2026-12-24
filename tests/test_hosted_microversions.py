"""HostedSession (freeshape/hosted/microversions.py, I1.7): one Microversion per edit on a PostgresStore, against a
throwaway Postgres and SeaweedFS (tests/hosted_fixtures.py). The Bracket example is committed as the Workspace's
first head; each test then edits it through a HostedSession. Every worker is closed when its test ends."""
import functools
import http.client
import json
import os
import threading
import uuid

import pytest

from freeshape import serve as SV
from freeshape.engine import process as P
from freeshape.hosted import db
from freeshape.hosted.blobs import ObjectBlobStore
from freeshape.hosted.microversions import OP_FORMAT_VERSION, HostedSession
from freeshape.hosted.store_pg import PostgresStore
from freeshape.session import DocumentSession, SessionError

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BRACKET = os.path.join(ROOT, "examples", "documents", "bracket")
TAB = "T1"              # the Bracket's one studio tab
EXTRUDE = "F2"          # "Extrude 1"
CLIENT = "client-aaaa1111"


def _depth(value):
    return {"op": "set_param", "feature": EXTRUDE, "key": "depth", "value": value}


@pytest.fixture
def env(pg_dsn, s3_endpoint):
    """A migrated database holding the Bracket as one Document whose "main" head is the imported Bracket.
    `store()` makes a PostgresStore on it; `session(cls=HostedSession)` opens a session on a new store."""
    with db.connect(pg_dsn) as conn:
        db.migrate(conn)
        person, document = uuid.uuid4(), uuid.uuid4()
        conn.execute("INSERT INTO person (id, email, name) VALUES (%s, %s, %s)",
                     (person, f"{person}@example.test", "Tester"))
        conn.execute("INSERT INTO document (id, name, owner) VALUES (%s, %s, %s)", (document, "Bracket", person))
        conn.execute("INSERT INTO workspace (id, document, name) VALUES (%s, %s, %s)",
                     (uuid.uuid4(), document, "main"))
        conn.commit()
    e = s3_endpoint
    blobs = ObjectBlobStore(e.url, e.bucket, e.access_key, e.secret_key)
    stores, sessions = [], []

    class Env:
        def store(self):
            s = PostgresStore(functools.partial(db.connect, pg_dsn), blobs, document)
            stores.append(s)
            return s

        def session(self, cls=HostedSession, **kw):
            s = cls(self.store(), spares=0, **kw)
            sessions.append(s)
            return s

        def sql(self, query, args=()):
            with db.connect(pg_dsn) as conn:
                return conn.execute(query, args).fetchall()

        def rows(self):
            return self.sql("SELECT count(*) FROM microversion WHERE document = %s", (document,))[0][0]

        def head(self):
            return self.sql("SELECT head FROM workspace WHERE document = %s", (document,))[0][0]

    env = Env()
    env.person, env.document = person, document
    seed = env.store()
    with open(os.path.join(BRACKET, "document.json"), "rb") as fh:
        manifest = fh.read()
    seed.write_manifest(manifest)
    for t in json.loads(manifest)["tabs"]:
        seed.place_tab(t["id"], t["file"])
        with open(os.path.join(BRACKET, t["file"]), "rb") as fh:
            seed.write_tab(t["id"], fh.read())
    env.seed = seed.commit([{"op": "import"}], person, "import the Bracket", OP_FORMAT_VERSION)
    P.SPARES.clear()
    yield env
    for s in sessions:
        s.close()
    P.SPARES.clear()
    for s in stores:
        s.close()


def _part_hashes(session):
    return {p.id: p.hash for p in session.outputs(TAB).parts}


def test_each_edit_is_one_microversion_on_the_one_before(env):
    s = env.session()
    for depth in (11, 12, 13, 14, 15):
        assert s.submit_edit(TAB, _depth(depth))[0] == TAB
    # walk the chain back from the head: five edit rows, then the import
    chain, mv = [], env.head()
    while mv != env.seed:
        parents, ops, op_format, tabs, summary, person = env.sql(
            "SELECT parents, ops, op_format, tabs, summary, person FROM microversion WHERE id = %s", (mv,))[0]
        chain.append((ops, op_format, tabs, summary, person))
        assert len(parents) == 1
        mv = parents[0]
    assert env.rows() == 1 + 5
    chain.reverse()
    assert [c[0] for c in chain] == [[_depth(d)] for d in (11, 12, 13, 14, 15)]
    for ops, op_format, tabs, summary, person in chain:
        assert op_format == OP_FORMAT_VERSION
        assert set(tabs) == {TAB}                   # every tab of the Document
        assert summary == "set_param Extrude 1 depth"
        assert person is None                       # a placeholder until sign-in (I2.2)
    assert len({json.dumps(c[2], sort_keys=True) for c in chain}) == 5      # each edit changed the tab's data
    saved = json.loads(env.store().read_tab(TAB))
    assert next(f for f in saved["features"] if f["id"] == EXTRUDE)["params"]["depth"] == 15
    assert not s.has_unsaved()


def test_a_refused_edit_adds_no_row(env):
    s = env.session()
    before, hashes = env.head(), _part_hashes(s)
    with pytest.raises(SessionError):
        s.submit_edit(TAB, {"op": "set_param", "feature": "F99", "key": "depth", "value": 3})
    assert env.rows() == 1 and env.head() == before
    assert _part_hashes(s) == hashes and not s.store.dirty


def test_a_batch_is_one_microversion_and_a_failed_batch_none(env):
    s = env.session()
    hashes = _part_hashes(s)
    with pytest.raises(SessionError):           # the first edit applies, the second is refused: neither stays
        s.submit_edits(TAB, [_depth(20), {"op": "set_param", "feature": "F99", "key": "depth", "value": 3}])
    assert env.rows() == 1 and not s.store.dirty
    assert _part_hashes(s) == hashes
    s.submit_edits(TAB, [_depth(21), _depth(22)], env.person)
    ops, person, summary = env.sql("SELECT ops, person, summary FROM microversion WHERE id = %s", (env.head(),))[0]
    assert ops == [_depth(21), _depth(22)] and person == env.person
    assert summary == "set_param Extrude 1 depth; set_param Extrude 1 depth"
    assert env.rows() == 2


def test_a_new_session_on_the_store_builds_the_same_parts(env):
    s = env.session()
    for depth in (11, 12, 13):
        s.submit_edit(TAB, _depth(depth))
    edited = _part_hashes(s)
    fresh = env.session(cls=DocumentSession)
    assert _part_hashes(fresh) == edited and edited


def test_hosted_save_writes_nothing_and_skips_open_sketches(env, monkeypatch):
    s = env.session()
    s.submit_edit(TAB, _depth(12))
    rows, head = env.rows(), env.head()
    assert s.save() == [] and env.rows() == rows

    async def refuse(self, d, client):
        raise AssertionError("_save_open_sketches was called for a hosted session")
    monkeypatch.setattr(SV._Server, "_save_open_sketches", refuse)
    server = SV.make_server(s, 0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        assert server.wait_started(30)
        c = http.client.HTTPConnection("127.0.0.1", server.port, timeout=90)
        try:
            body = b"{}"
            c.putrequest("POST", "/save", skip_host=True, skip_accept_encoding=True)
            for k, v in (("Host", f"127.0.0.1:{server.port}"), ("X-Client-Id", CLIENT),
                         ("Content-Type", "application/json"), ("Content-Length", str(len(body)))):
                c.putheader(k, v)
            c.endheaders(body)
            r = c.getresponse()
            status, payload = r.status, json.loads(r.read())
        finally:
            c.close()
    finally:
        SV.close_all(server, None)
    assert (status, payload) == (200, {"saved": []})
    assert env.rows() == rows and env.head() == head
