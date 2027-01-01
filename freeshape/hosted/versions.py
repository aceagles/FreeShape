"""Named Versions of a hosted Document (hosted-versions I1.2, US-01/02/03): a name for one Microversion.

A Version points at the head its Workspace had when it was made. Names are unique per Document, and a Version is
never renamed or deleted, so a name is never reused. Imported Versions have no person row: they list as `import`.

Access is checked by serve before any of these is called (`_DOC_ACTIONS`). Refusals are access.NotFound (404),
access.Invalid (400) and access.Conflict (409).
"""
from __future__ import annotations

import uuid

from . import display
from .access import Conflict, Invalid, NotFound

MAX_NAME = 100
IMPORT_PERSON = "import"

_SELECT = ("SELECT v.id, v.name, v.note, p.name, EXTRACT(EPOCH FROM v.created), v.microversion, w.name "
           "FROM version v JOIN workspace w ON w.id = v.workspace LEFT JOIN person p ON p.id = v.person "
           "WHERE v.document = %s")


def _key(value):
    """`value` as a UUID, or NotFound."""
    try:
        return uuid.UUID(str(value))
    except ValueError:
        raise NotFound() from None


def _row(row):
    vid, name, note, person, created, microversion, workspace = row
    return {"id": str(vid), "name": name, "note": note, "person": IMPORT_PERSON if person is None else person,
            "created": float(created), "microversion": str(microversion), "workspace": workspace}


def listed(connect, document):
    """Every Version of the Document, oldest first."""
    with connect() as conn:
        rows = conn.execute(_SELECT + " ORDER BY v.created, v.name", (_key(document),)).fetchall()
    return [_row(r) for r in rows]


def _get(conn, document, version_id):
    row = conn.execute(_SELECT + " AND v.id = %s", (_key(document), _key(version_id))).fetchone()
    if row is None:
        raise NotFound()
    return _row(row)


def get(connect, document, version_id):
    """One Version; NotFound for an id that is not a Version of this Document."""
    with connect() as conn:
        return _get(conn, document, version_id)


def microversion_of(connect, document, version_id):
    """The Microversion id (text) of Version `version_id` of the Document: what `open?at=v:<id>` opens. NotFound for
    an id that is not a Version of this Document."""
    return get(connect, document, version_id)["microversion"]


def _text(value, what):
    """`value` if it is a string Postgres can store, else Invalid."""
    if not isinstance(value, str) or "\0" in value:
        raise Invalid(f"{what}: text")
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        raise Invalid(f"{what}: text") from None
    return value


def create(connect, person, document, body):
    """Make a Version by `person` (people.Person) from `body` {"name", "note", "workspace"}: note defaults to empty,
    workspace to main. It points at that Workspace's head, whose stored displays are pinned. Returns the Version."""
    name = _text(body.get("name"), "name").strip()
    if not name or len(name) > MAX_NAME or any(ord(c) < 32 or ord(c) == 127 for c in name):
        raise Invalid(f"name: 1..{MAX_NAME} characters")
    note = _text(body.get("note", ""), "note")
    workspace = _text(body.get("workspace", "main"), "workspace")
    document = _key(document)
    version_id = uuid.uuid4()
    with connect() as conn:
        row = conn.execute("SELECT id, head FROM workspace WHERE document = %s AND name = %s AND deleted IS NULL",
                           (document, workspace)).fetchone()
        if row is None:
            raise NotFound()
        workspace_id, head = row
        if head is None:
            raise Conflict("the Workspace has no state to name yet")
        made = conn.execute(
            "INSERT INTO version (id, document, workspace, name, note, microversion, person) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s) ON CONFLICT (document, name) DO NOTHING RETURNING id",
            (version_id, document, workspace_id, name, note, head, person.id)).fetchone()
        if made is None:
            raise Conflict("a Version with that name exists")
        out = _get(conn, document, version_id)
        conn.commit()
    display.pin(connect, head)          # a named state keeps its display when the head moves on
    return out
