"""I3.3: a tab's display manifest is stored with each Microversion it was built for (hosted/display.py).
Run decision: the card's tests/hosted/test_display_store.py lives beside the other hosted tests."""
import functools
import http.client
import json
import uuid

import pytest

from freeshape.hosted import db
from freeshape.hosted import display as DS
from freeshape.hosted.blobs import ObjectBlobStore
from test_serve_hosted import EDIT, hosted  # noqa: F401  (a fixture)


def call(h, method, path, data=None):
    c = http.client.HTTPConnection("127.0.0.1", h.port, timeout=300)
    try:
        headers = {"X-Client-Id": "client-aaaa1111"}
        if method == "POST":
            headers["Content-Type"] = "application/json"
            data = json.dumps(data or {})
        c.request(method, path, body=data, headers=headers)
        r = c.getresponse()
        return r.status, r.read()
    finally:
        c.close()


def _edit_and_show(h, doc, depth):
    """One edit of the Bracket, then the display route; returns the display reply."""
    assert call(h, "POST", f"/documents/{doc}/tabs/T1/edit", {**EDIT, "value": depth})[0] == 200
    status, raw = call(h, "GET", f"/documents/{doc}/tabs/T1/display")
    assert status == 200
    return raw


def _head(h):
    with db.connect(h.dsn) as conn:
        return conn.execute("SELECT id, head FROM workspace WHERE document = %s", (h.document,)).fetchone()


def _stored(h, workspace):
    return DS.rows(functools.partial(db.connect, h.dsn), workspace, "T1")


def _blobs(h):
    return ObjectBlobStore(h.s3.url, h.s3.bucket, h.s3.access_key, h.s3.secret_key, prefix="display/")


def _open(h):
    h.start()
    doc = str(h.document)
    assert call(h, "POST", f"/documents/{doc}/open")[0] == 200
    return doc


def test_three_edits_leave_one_row_for_the_head_and_it_reads_back_the_display_reply(hosted):
    doc = _open(hosted)
    replies = [_edit_and_show(hosted, doc, d) for d in (11, 12, 13)]
    workspace, head = _head(hosted)
    (row,) = _stored(hosted, workspace)
    assert row[0] == head and row[2] is False
    assert _blobs(hosted).get(row[1], verify=False) == replies[-1]
    assert replies[0] != replies[-1]                         # the edits changed what the display says


def test_a_display_built_after_several_edits_leaves_one_row(hosted):
    doc = _open(hosted)
    for d in (11, 12):
        assert call(hosted, "POST", f"/documents/{doc}/tabs/T1/edit", {**EDIT, "value": d})[0] == 200
    raw = call(hosted, "GET", f"/documents/{doc}/tabs/T1/display")[1]
    workspace, head = _head(hosted)
    (row,) = _stored(hosted, workspace)
    assert row[0] == head and _blobs(hosted).get(row[1], verify=False) == raw


def test_a_pinned_microversion_keeps_its_row_when_the_head_moves(hosted):
    doc = _open(hosted)
    _edit_and_show(hosted, doc, 11)
    second_reply = _edit_and_show(hosted, doc, 12)
    workspace, second = _head(hosted)
    connect = functools.partial(db.connect, hosted.dsn)
    assert DS.pin(connect, second) == 1
    third_reply = _edit_and_show(hosted, doc, 13)
    _, third = _head(hosted)
    rows = _stored(hosted, workspace)
    assert {r[0] for r in rows} == {second, third} and {r[0]: r[2] for r in rows} == {second: True, third: False}
    held = {r[0]: _blobs(hosted).get(r[1], verify=False) for r in rows}
    assert held == {second: second_reply, third: third_reply}
    assert DS.unpin(connect, second) == 1
    _edit_and_show(hosted, doc, 14)
    assert len(_stored(hosted, workspace)) == 1              # unpinned, the next head move deletes it


def _ids(conn):
    person, doc, ws, mv = (uuid.uuid4() for _ in range(4))
    conn.execute("INSERT INTO person (id, email, name) VALUES (%s, 'a@b.c', 'A')", (person,))
    conn.execute("INSERT INTO document (id, name, owner) VALUES (%s, 'd', %s)", (doc, person))
    conn.execute("INSERT INTO workspace (id, document, name) VALUES (%s, %s, 'main')", (ws, doc))
    conn.execute("INSERT INTO microversion (id, document, workspace, parents, ops, summary, op_format, tabs, manifest_hash) "
                 "VALUES (%s, %s, %s, '{}', '[]', 's', 1, '{}', 'h')", (mv, doc, ws))
    conn.commit()
    return doc, ws, mv


def test_the_migration_applies_to_a_database_made_by_the_previous_one_with_data_in_it(pg_dsn):
    previous = [(n, p) for n, p in db._migrations() if n < 5]
    with db.connect(pg_dsn) as conn:
        for n, path in previous:
            conn.execute("CREATE TABLE IF NOT EXISTS schema_version "
                         "(version integer PRIMARY KEY, applied_at timestamptz NOT NULL DEFAULT now())")
            conn.execute(path.read_text(encoding="utf-8"))
            conn.execute("INSERT INTO schema_version (version) VALUES (%s)", (n,))
        conn.commit()
        assert db.schema_version(conn) == 4
        doc, ws, mv = _ids(conn)
        assert db.migrate(conn) == max(n for n, _ in db._migrations()) >= 5
        assert conn.execute("SELECT count(*) FROM microversion WHERE id = %s", (mv,)).fetchone()[0] == 1
        conn.execute("INSERT INTO display_manifest (workspace, tab, microversion, manifest_key) "
                     "VALUES (%s, 'T1', %s, 'k')", (ws, mv))
        row = conn.execute("SELECT pinned FROM display_manifest").fetchone()
        assert row == (False,)
        with pytest.raises(Exception):                       # the primary key: one row per (workspace, tab, microversion)
            conn.execute("INSERT INTO display_manifest (workspace, tab, microversion, manifest_key) "
                         "VALUES (%s, 'T1', %s, 'k2')", (ws, mv))
