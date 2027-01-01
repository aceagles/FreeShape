"""Workspaces of a hosted Document (hosted-versions I2.1, US-11/14/15/16): list, branch, rename, delete.

A new Workspace's head is the Microversion it is made from; no Microversion is written. Delete is soft (`deleted`),
so the Versions and Microversions made in a Workspace stay. Every lookup by name elsewhere skips deleted rows, and
what is kept under a Workspace's name (person_view, the placement lease) is cleared or carried here, so it never
reaches a later Workspace of the same name.

Access is checked by serve before any of these is called (`_DOC_ACTIONS`). Refusals are access.NotFound (404),
access.Invalid (400) and access.Conflict (409). serve also refuses a rename or delete while this host has a session
open on the Workspace; `_held` refuses one another host has open.
"""
from __future__ import annotations

import contextlib
import re
import uuid

from .access import Conflict, Invalid, NotFound

MAIN = "main"
_NAME = re.compile(r"[A-Za-z0-9_.-]{1,64}")         # serve._WORKSPACE: a name must work in ?workspace=

_SELECT = ("SELECT w.id, w.name, w.head, EXTRACT(EPOCH FROM w.created), p.name, w.from_microversion "
           "FROM workspace w LEFT JOIN person p ON p.id = w.person WHERE w.document = %s AND w.deleted IS NULL")


def _key(value):
    """`value` as a UUID, or NotFound."""
    try:
        return uuid.UUID(str(value))
    except ValueError:
        raise NotFound() from None


def _row(row):
    wid, name, head, created, person, source = row
    return {"id": str(wid), "name": name, "head": None if head is None else str(head), "created": float(created),
            "person": person, "from": None if source is None else str(source)}


def _get(conn, document, workspace_id):
    row = conn.execute(_SELECT + " AND w.id = %s", (_key(document), _key(workspace_id))).fetchone()
    if row is None:
        raise NotFound()
    return _row(row)


def _name(value):
    if not isinstance(value, str) or _NAME.fullmatch(value) is None:
        raise Invalid("name: 1..64 letters, digits, '.', '_' or '-'")
    return value


def listed(connect, document):
    """The live Workspaces of the Document, oldest first."""
    with connect() as conn:
        rows = conn.execute(_SELECT + " ORDER BY w.created, w.name", (_key(document),)).fetchall()
    return [_row(r) for r in rows]


def _source(connect, document, source):
    """The Microversion id `source` names: {"version": id} or {"microversion": id}, or None for main's head."""
    if source is None:
        with connect() as conn:
            head = conn.execute("SELECT head FROM workspace WHERE document = %s AND name = %s AND deleted IS NULL",
                                (_key(document), MAIN)).fetchone()
        if head is None or head[0] is None:
            raise Conflict("main has no state to branch from yet")
        return head[0]
    if not isinstance(source, dict) or len(source) != 1 or not set(source) <= {"version", "microversion"}:
        raise Invalid('from: {"version": id} or {"microversion": id}')
    if "version" in source:
        from . import versions
        return _key(versions.microversion_of(connect, document, source["version"]))
    wanted = _key(source["microversion"])
    with connect() as conn:
        if conn.execute("SELECT 1 FROM microversion WHERE id = %s AND document = %s",
                        (wanted, _key(document))).fetchone() is None:
            raise NotFound()
    return wanted


def create(connect, person, document, body):
    """Make a Workspace by `person` (people.Person) from `body` {"name", "from"}; return it."""
    name = _name(body.get("name"))
    head = _source(connect, document, body.get("from"))
    workspace_id = uuid.uuid4()
    with connect() as conn:
        made = conn.execute(
            "INSERT INTO workspace (id, document, name, head, person, from_microversion) "
            "VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT (document, name) WHERE deleted IS NULL DO NOTHING "
            "RETURNING id", (workspace_id, _key(document), name, head, person.id, head)).fetchone()
        if made is None:
            raise Conflict("a Workspace with that name exists")
        out = _get(conn, document, workspace_id)
        conn.commit()
    return out


def changeable(connect, document, workspace_id):
    """The name of the Workspace a rename or delete is about: NotFound when it is not a live one of this Document,
    Invalid for main."""
    with connect() as conn:
        name = _get(conn, document, workspace_id)["name"]
    if name == MAIN:
        raise Invalid("main cannot be renamed or deleted")
    return name


@contextlib.contextmanager
def _held(lease, document, name):
    """Take the placement lease of (Document, Workspace `name`) for the change, so no host can open it meanwhile."""
    if lease.take(document, name) is not None:
        raise Conflict("the Workspace is open on another host")
    try:
        yield
    finally:
        lease.release(document, name)


def rename(connect, lease, document, workspace_id, body):
    """Rename to `body` {"name"}, carrying each person's view of it along; return the Workspace."""
    old, new = changeable(connect, document, workspace_id), _name(body.get("name"))
    doc = _key(document)
    with _held(lease, document, old), connect() as conn:
        if new != old:
            if conn.execute("SELECT 1 FROM workspace WHERE document = %s AND name = %s AND deleted IS NULL",
                            (doc, new)).fetchone() is not None:
                raise Conflict("a Workspace with that name exists")
            if conn.execute("UPDATE workspace SET name = %s WHERE id = %s AND name = %s AND deleted IS NULL",
                            (new, _key(workspace_id), old)).rowcount != 1:
                raise Conflict("the Workspace changed; try again")
            conn.execute("DELETE FROM person_view WHERE document = %s AND workspace = %s", (doc, new))
            conn.execute("UPDATE person_view SET workspace = %s WHERE document = %s AND workspace = %s",
                         (new, doc, old))
        out = _get(conn, document, workspace_id)
        conn.commit()
    return out


def delete(connect, lease, document, workspace_id):
    """Soft-delete the Workspace and drop what is kept under its name."""
    name = changeable(connect, document, workspace_id)
    doc = _key(document)
    with _held(lease, document, name), connect() as conn:
        if conn.execute("UPDATE workspace SET deleted = now() WHERE id = %s AND name = %s AND deleted IS NULL",
                        (_key(workspace_id), name)).rowcount != 1:
            raise Conflict("the Workspace changed; try again")
        conn.execute("DELETE FROM person_view WHERE document = %s AND workspace = %s", (doc, name))
        conn.execute("DELETE FROM document_lease WHERE document = %s AND workspace = %s", (doc, name))
        conn.commit()
