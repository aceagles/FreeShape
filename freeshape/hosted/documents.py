"""Hosted Documents as database rows (I1.9): list, create, rename, soft-delete.

`connect` is a callable returning a new psycopg connection (`functools.partial(db.connect, dsn)`) and `blobs` an
`ObjectBlobStore`, as for `PostgresStore`. Names are checked as a tab name is (`check_tab_name`, a SessionError).

A new Document is one `document` row, its `main` Workspace and a first Microversion: an empty manifest (no tabs),
the summary "created", `op_format` OP_FORMAT_VERSION. Its workers mint ids with the "hosted" policy once it is
opened (`HostedSession`), so no tab or feature id is made here. A rename is a Microversion too: the manifest with
the new name, summary "rename to <name>". Delete only sets `document.deleted`: nothing is removed, and a deleted
Document is neither listed nor found.

The requesting person (people.Person) owns a new Document and authors its first Microversion and any rename (I2.2).
"""
from __future__ import annotations

import json
import uuid

from ..doc_folder import FORMAT, FORMAT_VERSION
from ..session import check_tab_name
from .microversions import OP_FORMAT_VERSION
from .store_pg import PostgresStore


def list_documents(connect):
    """[{"id", "name", "modified"}] of the Documents not deleted, by name; `modified` in epoch seconds."""
    with connect() as conn:
        rows = conn.execute("SELECT id, name, EXTRACT(EPOCH FROM modified) FROM document WHERE deleted IS NULL "
                            "ORDER BY name, id").fetchall()
    return [{"id": str(i), "name": n, "modified": float(m)} for i, n, m in rows]


def exists(connect, doc_id):
    """True when `doc_id` (text) names a Document that is not deleted."""
    try:
        key = uuid.UUID(doc_id)
    except (ValueError, AttributeError, TypeError):
        return False
    with connect() as conn:
        return conn.execute("SELECT 1 FROM document WHERE id = %s AND deleted IS NULL", (key,)).fetchone() is not None


def create_document(connect, blobs, name, person):
    """Make a Document called `name` owned by `person` with its main Workspace and first Microversion; return (id text, stored name).
    Raises SessionError for a bad name."""
    name = check_tab_name(name)
    doc_id = uuid.uuid4()
    with connect() as conn:
        conn.execute("INSERT INTO document (id, name, owner) VALUES (%s, %s, %s)", (doc_id, name, person.id))
        conn.execute("INSERT INTO workspace (id, document, name) VALUES (%s, %s, %s)", (uuid.uuid4(), doc_id, "main"))
        conn.commit()
    store = PostgresStore(connect, blobs, doc_id)
    try:
        manifest = {"format": FORMAT, "version": FORMAT_VERSION, "id": str(doc_id), "name": name, "tabs": []}
        store.write_manifest(json.dumps(manifest, indent=1).encode("utf-8"))
        store.commit([{"op": "create"}], person.id, "created", OP_FORMAT_VERSION)
    except BaseException:
        with connect() as conn:                              # no half-made Document stays listed
            conn.execute("DELETE FROM workspace WHERE document = %s", (doc_id,))
            conn.execute("DELETE FROM document WHERE id = %s", (doc_id,))
            conn.commit()
        raise
    finally:
        store.close()
    return str(doc_id), name


def rename_document(connect, store, doc_id, name, person):
    """Rename Document `doc_id` as one Microversion on `store` (a PostgresStore of its main Workspace, made by the
    caller; the open session's own store when it is open), authored by `person`, and update the row; return the stored name. Raises
    SessionError for a bad name, HeadMoved when another commit won the head."""
    name = check_tab_name(name)
    manifest = json.loads(bytes(store.read_manifest()).decode("utf-8"))
    manifest["name"] = name
    store.write_manifest(json.dumps(manifest, indent=1).encode("utf-8"))
    store.commit([{"op": "rename", "name": name}], person.id, f"rename to {name}", OP_FORMAT_VERSION)
    with connect() as conn:
        conn.execute("UPDATE document SET name = %s, modified = now() WHERE id = %s", (name, uuid.UUID(doc_id)))
        conn.commit()
    return name


def delete_document(connect, doc_id):
    """Soft-delete: set `deleted`. True when a live Document was marked, False when there was none."""
    try:
        key = uuid.UUID(doc_id)
    except ValueError:
        return False
    with connect() as conn:
        done = conn.execute("UPDATE document SET deleted = now() WHERE id = %s AND deleted IS NULL",
                            (key,)).rowcount == 1
        conn.commit()
    return done
