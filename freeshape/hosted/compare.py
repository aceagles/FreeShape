"""What changed between two states of a hosted Document (hosted-versions I3.4, US-30):
GET /documents/<id>/compare?old=<ref>&new=<ref>.

A ref is v:<Version id>, m:<Microversion id> or w:<Workspace name or id>, the last meaning its head now. Each side is
read from its Microversion with history.store_snapshot and the two go to history.compare_documents. Nothing opens a
session, starts a worker or builds geometry.

serve checks `view` on the Document first. Refusals are access.NotFound (404: a ref that names nothing in this
Document), access.Invalid (400: a ref left out) and access.Conflict (409: a Workspace with no state yet).
"""
from __future__ import annotations

import uuid

from .. import history
from . import versions
from .access import Conflict, Invalid, NotFound
from .store_pg import PostgresStore


def _key(value):
    """`value` as a UUID, or NotFound."""
    try:
        return uuid.UUID(str(value))
    except ValueError:
        raise NotFound() from None


def _workspace(conn, document, text):
    """(head, name) of the live Workspace `text` names: by name first, then by id."""
    query = "SELECT head, name FROM workspace WHERE document = %s AND deleted IS NULL AND "
    row = None
    if "\0" not in text:                                     # Postgres text cannot hold one
        row = conn.execute(query + "name = %s", (document, text)).fetchone()
    if row is None:
        row = conn.execute(query + "id = %s", (document, _key(text))).fetchone()
    if row is None:
        raise NotFound()
    if row[0] is None:
        raise Conflict("the Workspace has no state to compare yet")
    return row


def _resolve(connect, document, ref):
    """(Microversion id, label) of `ref`: the label is the Version's or Workspace's name, or the Microversion id."""
    kind, _, text = ref.partition(":")
    if kind == "v":
        version = versions.get(connect, document, text)
        return _key(version["microversion"]), version["name"]
    if kind == "m":
        microversion = _key(text)
        return microversion, str(microversion)
    if kind == "w":
        with connect() as conn:
            return _workspace(conn, document, text)
    raise NotFound()


def _state(connect, document, microversion):
    """(tabs, manifest_hash) of a Microversion of this Document, or NotFound."""
    with connect() as conn:
        row = conn.execute("SELECT tabs, manifest_hash FROM microversion WHERE id = %s AND document = %s",
                           (microversion, document)).fetchone()
    if row is None:
        raise NotFound()
    return row


def compare(connect, blobs, document, old, new):
    """{"tabs": [...], "old_label", "new_label"}: `history.compare_documents` of the states `old` and `new` name,
    without each row's two snapshots."""
    if not old or not new:
        raise Invalid("old and new: v:<version>, m:<microversion> or w:<workspace>")
    document = _key(document)
    sides = [_resolve(connect, document, ref) for ref in (old, new)]
    states = [_state(connect, document, microversion) for microversion, _ in sides]
    store = PostgresStore(connect, blobs, document)
    try:
        snapshots = []
        for tabs, manifest in states:
            view = store.at_tabs(tabs, manifest)
            try:
                snapshots.append(history.store_snapshot(view, build=False))
            finally:
                view.close()
    finally:
        store.close()
    result = history.compare_documents(*snapshots)
    for row in result["tabs"]:
        del row["old"], row["new"]
    return {**result, "old_label": sides[0][1], "new_label": sides[1][1]}
