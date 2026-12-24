"""PostgresStore (freeshape/hosted/store_pg.py, I1.5): staged writes, commit, Workspace heads, and the
compare-and-set on the head, against a throwaway Postgres and SeaweedFS (tests/hosted_fixtures.py)."""
import functools
import threading
import uuid

import pytest

from freeshape import kernel as K
from freeshape.hosted import db
from freeshape.hosted.blobs import ObjectBlobStore
from freeshape.hosted.store_pg import HeadMoved, PostgresStore, content_hash

MANIFEST = b'{"format": 1, "tabs": [{"id": "t1", "file": "t1.fspart"}]}'
TAB = b'{"kind": "part", "n": 1}'


def new_document(dsn, workspaces=("main",)):
    """A person, a Document and its Workspaces (no head yet) in a migrated database; returns (document, person)."""
    with db.connect(dsn) as conn:
        db.migrate(conn)
        person, document = uuid.uuid4(), uuid.uuid4()
        conn.execute("INSERT INTO person (id, email, name) VALUES (%s, %s, %s)",
                     (person, f"{person}@example.test", "Tester"))
        conn.execute("INSERT INTO document (id, name, owner) VALUES (%s, %s, %s)", (document, "Doc", person))
        for name in workspaces:
            conn.execute("INSERT INTO workspace (id, document, name) VALUES (%s, %s, %s)",
                         (uuid.uuid4(), document, name))
        conn.commit()
    return document, person


def object_blobs(s3_endpoint):
    e = s3_endpoint
    return ObjectBlobStore(e.url, e.bucket, e.access_key, e.secret_key)


@pytest.fixture
def env(pg_dsn, s3_endpoint):
    """make(workspace="main") -> a PostgresStore on one Document; plus the DSN, the person and a SQL helper."""
    document, person = new_document(pg_dsn, ("main", "b"))
    blobs = object_blobs(s3_endpoint)
    stores = []

    class Env:
        dsn = pg_dsn

        def make(self, workspace="main"):
            s = PostgresStore(functools.partial(db.connect, pg_dsn), blobs, document, workspace)
            stores.append(s)
            return s

        def sql(self, query, args=()):
            with db.connect(pg_dsn) as conn:
                return conn.execute(query, args).fetchall()

        def head(self, workspace="main"):
            return self.sql("SELECT head FROM workspace WHERE document = %s AND name = %s",
                            (document, workspace))[0][0]

    e = Env()
    e.document, e.person = document, person
    yield e
    for s in stores:
        s.close()


def _commit(store, person, summary="edit"):
    return store.commit([{"op": "test"}], person, summary, 1)


def test_uncommitted_write_is_invisible_to_a_second_store(env):
    a, b = env.make(), env.make()
    a.write_manifest(MANIFEST)
    a.place_tab("t1", "t1.fspart")
    a.write_tab("t1", TAB)
    assert a.read_tab("t1") == TAB and a.dirty
    assert b.has_manifest() is False and b.has_tab("t1") is False
    assert env.sql("SELECT count(*) FROM microversion")[0][0] == 0

    first = _commit(a, env.person, "first")
    assert not a.dirty and a.head == first == env.head()
    c = env.make()
    assert c.read_manifest() == MANIFEST and c.read_tab("t1") == TAB
    assert b.has_tab("t1") is False                 # b keeps its base until it refreshes
    b.refresh()
    assert b.read_tab("t1") == TAB

    a.write_tab("t1", b'{"n": 2}')
    a.delete_tab("gone")
    second = _commit(a, env.person, "second")
    parents, summary, tabs, manifest = env.sql(
        "SELECT parents, summary, tabs, manifest_hash FROM microversion WHERE id = %s", (second,))[0]
    assert parents == [first] and summary == "second"
    assert tabs == {"t1": content_hash(b'{"n": 2}')} and manifest == content_hash(MANIFEST)
    assert env.sql("SELECT parents FROM microversion WHERE id = %s", (first,))[0][0] == []
    assert env.make().read_tab("t1") == b'{"n": 2}'


def test_commit_records_ops_inverse_and_person(env):
    s = env.make()
    s.write_manifest(MANIFEST)
    mv = s.commit([{"op": "add"}], env.person, "added", 3, inverse=[{"op": "remove"}])
    row = env.sql("SELECT ops, inverse, person, op_format, document FROM microversion WHERE id = %s", (mv,))[0]
    assert row == ([{"op": "add"}], [{"op": "remove"}], env.person, 3, env.document)


def test_committed_delete_drops_the_tab(env):
    s = env.make()
    s.write_manifest(MANIFEST)
    s.write_tab("t1", TAB)
    s.write_tab("t2", TAB)
    _commit(s, env.person)
    s.delete_tab("t1")
    assert s.list_tabs() == ["t2"]
    assert env.make().list_tabs() == ["t1", "t2"]   # staged only
    _commit(s, env.person)
    fresh = env.make()
    assert fresh.list_tabs() == ["t2"] and fresh.has_tab("t1") is False
    with pytest.raises(K.KernelError, match="t1"):
        fresh.read_tab("t1")


def test_commit_needs_a_manifest(env):
    s = env.make()
    s.write_tab("t1", TAB)
    with pytest.raises(K.KernelError, match="manifest"):
        _commit(s, env.person)
    assert env.head() is None


def test_workspaces_see_their_own_heads(env):
    main, b = env.make("main"), env.make("b")
    main.write_manifest(MANIFEST)
    main.write_tab("t1", b'{"ws": "main"}')
    _commit(main, env.person)
    b.write_manifest(b'{"format": 1, "ws": "b"}')
    b.write_tab("t1", b'{"ws": "b"}')
    _commit(b, env.person)
    assert env.head("main") != env.head("b")
    assert env.make("main").read_tab("t1") == b'{"ws": "main"}'
    assert env.make("b").read_tab("t1") == b'{"ws": "b"}'
    assert env.make("b").read_manifest() == b'{"format": 1, "ws": "b"}'
    side_main, side_b = env.make("main"), env.make("b")
    side_main.write_side("auto", b"m")
    with pytest.raises(K.KernelError):
        side_b.read_side("auto")


def test_unknown_workspace_is_refused(env):
    with pytest.raises(K.KernelError, match="no such Workspace"):
        env.make("nope").read_manifest()


def test_failure_after_tab_content_insert_writes_nothing(env, monkeypatch):
    s = env.make()
    s.write_manifest(MANIFEST)
    first = _commit(s, env.person)
    s.write_tab("t1", TAB)
    contents_before = env.sql("SELECT count(*) FROM tab_content")[0][0]
    seen = {}

    def boom(self, cur, *args):
        seen["rows"] = cur.execute("SELECT count(*) FROM tab_content").fetchone()[0]   # the insert happened
        raise RuntimeError("injected")

    monkeypatch.setattr(PostgresStore, "_insert_microversion", boom)
    with pytest.raises(RuntimeError, match="injected"):
        _commit(s, env.person)
    assert seen["rows"] == contents_before + 1
    assert env.head() == first
    assert env.sql("SELECT id FROM microversion") == [(first,)]
    assert env.sql("SELECT count(*) FROM tab_content")[0][0] == contents_before
    assert s.dirty and s.read_tab("t1") == TAB and s.head == first   # staged writes kept


def test_commit_on_a_moved_head_raises_head_moved(env):
    a, b = env.make(), env.make()
    a.write_manifest(MANIFEST)
    first = _commit(a, env.person)
    b.refresh()
    a.write_tab("t1", b'{"by": "a"}')
    b.write_tab("t1", b'{"by": "b"}')
    second = _commit(a, env.person)
    with pytest.raises(HeadMoved) as err:
        _commit(b, env.person)
    assert err.value.expected == first and err.value.found == second
    assert env.head() == second
    assert {r[0] for r in env.sql("SELECT id FROM microversion")} == {first, second}
    assert env.sql("SELECT count(*) FROM tab_content WHERE hash = %s", (content_hash(b'{"by": "b"}'),))[0][0] == 0
    b.refresh()                                     # staged writes survive, on the new base
    third = _commit(b, env.person)
    assert env.sql("SELECT parents FROM microversion WHERE id = %s", (third,))[0][0] == [second]
    assert env.make().read_tab("t1") == b'{"by": "b"}'


def test_racing_commits_move_the_head_once(env):
    seed = env.make()
    seed.write_manifest(MANIFEST)
    base = _commit(seed, env.person)
    stores = [env.make() for _ in range(4)]
    for i, s in enumerate(stores):
        s.refresh()
        s.write_tab("t1", b'{"n": %d}' % i)
    gate, results = threading.Barrier(len(stores)), []

    def run(s):
        gate.wait()
        try:
            results.append(_commit(s, env.person))
        except HeadMoved:
            results.append("moved")

    threads = [threading.Thread(target=run, args=(s,)) for s in stores]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    won = [r for r in results if r != "moved"]
    assert len(won) == 1 and results.count("moved") == 3
    assert env.head() == won[0]
    assert env.sql("SELECT count(*) FROM microversion")[0][0] == 2
    assert env.sql("SELECT parents FROM microversion WHERE id = %s", (won[0],))[0][0] == [base]


def test_tab_data_lives_in_tab_content_by_hash(env):
    s = env.make()
    s.write_manifest(MANIFEST)
    s.write_tab("a", TAB)
    s.write_tab("b", TAB)                           # same bytes, one row
    _commit(s, env.person)
    assert env.sql("SELECT data FROM tab_content WHERE hash = %s", (content_hash(TAB),)) == [(TAB.decode(),)]
    assert env.sql("SELECT count(*) FROM tab_content")[0][0] == 2


def test_blobs_record_a_blob_ref_per_tab(env, s3_endpoint):
    s = env.make()
    key = s.write_blob(b"payload", "t1")
    doc_key = s.write_blob(b"doc")
    assert sorted(env.sql("SELECT tab, key FROM blob_ref WHERE document = %s", (env.document,))) == \
        sorted([("t1", key), ("", doc_key)])
    objects = [o["Key"] for o in s3_endpoint.client().list_objects_v2(Bucket=s3_endpoint.bucket)["Contents"]]
    assert sorted(objects) == sorted(["blobs/" + key, "blobs/" + doc_key])
    assert env.make().read_blob(key, "t1") == b"payload"      # not staged: refs are written at once
    assert s.has_blob(key, "t2") is False


def test_side_data_goes_to_side_file_and_is_shared_by_the_workspace(env):
    a = env.make()
    a.write_side("auto-1", b'{"n": 1}')
    assert env.sql("SELECT area, key, data FROM side_file") == [("side", "auto-1", b'{"n": 1}')]
    assert env.make().read_side("auto-1") == b'{"n": 1}'
    assert a.side_path("auto-1") is None and a.tab_path("t1") is None
    with pytest.raises(K.KernelError, match="keeps no files"):
        a.checked_tab_path("t1")


def test_tab_data_must_be_text(env):
    s = env.make()
    with pytest.raises(UnicodeDecodeError):
        s.write_tab("t1", b"\xff\xfe")
    with pytest.raises(K.KernelError, match="NUL"):
        s.write_tab("t1", b'{"a": "\x00"}')
    assert s.has_tab("t1") is False
