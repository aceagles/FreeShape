"""Hosted schema and migrations (I1.2)."""
import json
import uuid

import pytest

from freeshape.hosted import db

TABLES = {"person", "document", "workspace", "microversion", "tab_content", "version", "sketch_draft",
          "side_file", "blob_ref", "schema_version", "team", "team_member", "grant"}
NEWEST = max(n for n, _ in db._migrations())                 # 2 since I2.3 (grants)


@pytest.fixture
def conn(pg_dsn):
    c = db.connect(pg_dsn)
    yield c
    c.close()


def _tables(conn):
    rows = conn.execute("SELECT table_name FROM information_schema.tables WHERE table_schema = 'public'").fetchall()
    conn.rollback()
    return {r[0] for r in rows}


def test_migrate_empty_database(conn):
    assert db.schema_version(conn) == 0
    assert NEWEST >= 2
    assert db.migrate(conn) == NEWEST
    assert TABLES <= _tables(conn)
    assert db.schema_version(conn) == NEWEST


def test_second_migrate_changes_nothing(conn):
    db.migrate(conn)
    before = conn.execute("SELECT version, applied_at FROM schema_version").fetchall()
    db.migrate(conn)
    after = conn.execute("SELECT version, applied_at FROM schema_version").fetchall()
    assert before == after and len(after) == NEWEST


def test_schema_too_new_changes_nothing(conn):
    conn.execute("CREATE TABLE schema_version (version integer PRIMARY KEY, applied_at timestamptz DEFAULT now())")
    conn.execute("INSERT INTO schema_version (version) VALUES (99)")
    conn.commit()
    with pytest.raises(db.SchemaTooNew):
        db.migrate(conn)
    assert _tables(conn) == {"schema_version"}
    assert conn.execute("SELECT version FROM schema_version").fetchall() == [(99,)]


def test_microversion_round_trips_parents_and_tabs(conn):
    db.migrate(conn)
    person, doc, ws = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    parents = [uuid.uuid4(), uuid.uuid4()]
    tabs = {"tab-a": "h1", "tab-b": "h2"}
    conn.execute("INSERT INTO person (id, email, name) VALUES (%s, 'a@b.c', 'A')", (person,))
    conn.execute("INSERT INTO document (id, name, owner) VALUES (%s, 'd', %s)", (doc, person))
    conn.execute("INSERT INTO workspace (id, document, name) VALUES (%s, %s, 'main')", (ws, doc))
    mv = uuid.uuid4()
    conn.execute("INSERT INTO microversion (id, document, workspace, parents, ops, op_format, tabs, manifest_hash) "
                 "VALUES (%s, %s, %s, %s, '[]'::jsonb, 1, %s::jsonb, 'm')", (mv, doc, ws, parents, json.dumps(tabs)))
    conn.commit()
    got_parents, got_tabs, person_col = conn.execute(
        "SELECT parents, tabs, person FROM microversion WHERE id = %s", (mv,)).fetchone()
    assert got_parents == parents
    assert got_tabs == tabs
    assert person_col is None


def test_tab_content_keeps_exact_text(conn):
    db.migrate(conn)
    text = '{"z": 1, "a": [3,  2], "m": {"y": 1, "b": 2}}'
    conn.execute("INSERT INTO tab_content (hash, data) VALUES ('h', %s)", (text,))
    conn.commit()
    assert conn.execute("SELECT data FROM tab_content WHERE hash = 'h'").fetchone()[0] == text


def test_the_import_job_migration_applies_to_a_database_with_a_document_and_cascades_with_it(pg_dsn):
    """I4.3: schema version 6 adds `import_job`; a Document with rows in it can still be deleted."""
    previous = [(n, p) for n, p in db._migrations() if n < 6]
    with db.connect(pg_dsn) as c:
        for n, path in previous:
            c.execute("CREATE TABLE IF NOT EXISTS schema_version "
                      "(version integer PRIMARY KEY, applied_at timestamptz NOT NULL DEFAULT now())")
            c.execute(path.read_text(encoding="utf-8"))
            c.execute("INSERT INTO schema_version (version) VALUES (%s)", (n,))
        c.commit()
        person, doc = uuid.uuid4(), uuid.uuid4()
        c.execute("INSERT INTO person (id, email, name) VALUES (%s, 'a@b.c', 'A')", (person,))
        c.execute("INSERT INTO document (id, name, owner) VALUES (%s, 'd', %s)", (doc, person))
        c.commit()
        assert db.migrate(c) == NEWEST >= 6
        c.execute("INSERT INTO import_job (id, document, tab, person, name, blob) VALUES (%s, %s, 'T1', 'p', 'a.step', 'k')",
                  (uuid.uuid4(), doc))
        assert c.execute("SELECT state, stage, done, total, reason, started, result FROM import_job").fetchone() == \
            ("queued", "", 0, 0, "", None, None)
        with pytest.raises(Exception):                             # a state outside the five
            c.execute("UPDATE import_job SET state = 'paused'")
        c.rollback()
        c.execute("DELETE FROM document WHERE id = %s", (doc,))
        assert c.execute("SELECT count(*) FROM import_job").fetchone()[0] == 0
