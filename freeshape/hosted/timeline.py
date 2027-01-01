"""The history of a Workspace, and restore (GET /documents/<id>/history, POST /documents/<id>/restore).

The history is the chain of first parents from the Workspace's head, newest first, so it runs on past the branch point
into the Workspace it came from. An imported Microversion has no summary of its own; the first read that lists it works
one out from the Document at it and at its first parent (history.store_snapshot) and stores it.

A restore is one Microversion of kind restore on the head that holds the tabs and manifest of an earlier Microversion of
the Document. The Document keeps its present name. It has no inverse, so per-person undo reports it and steps past it.
"""
from __future__ import annotations

import json
import uuid
from dataclasses import dataclass
from datetime import timezone

from .. import history as H
from .. import kernel as K
from .importer import IMPORT_SUMMARY
from .store_pg import PostgresStore

DEFAULT_LIMIT, MAX_LIMIT = 50, 200
MAX_SUMMARY = 300

_CHAIN = """
WITH RECURSIVE chain (id, parents, n) AS (
    SELECT id, parents, 1 FROM microversion WHERE id = %(start)s AND document = %(document)s
  UNION ALL
    SELECT m.id, m.parents, c.n + 1 FROM chain c
      JOIN microversion m ON m.id = c.parents[1] AND m.document = %(document)s
     WHERE c.n < %(count)s
)
SELECT m.id, m.parents, m.person, p.name, m.created, m.kind, m.summary, w.name
  FROM chain c
  JOIN microversion m ON m.id = c.id
  LEFT JOIN person p ON p.id = m.person
  LEFT JOIN microversion s ON m.kind = 'merge' AND s.id = m.parents[2]
  LEFT JOIN workspace w ON w.id = s.workspace
 ORDER BY c.n
"""


class NotFound(Exception):
    """No such Workspace, or no such Microversion of this Document."""


class Invalid(Exception):
    """A query value that cannot be used; the text says why."""


def _utc(when):
    return when.astimezone(timezone.utc)


def _row_of(conn, document, microversion, columns):
    """`columns` of Microversion `microversion` (text) of the Document, or NotFound."""
    try:
        mv = uuid.UUID(str(microversion))
    except ValueError:
        raise NotFound("no such Microversion") from None
    row = conn.execute(f"SELECT {columns} FROM microversion WHERE id = %s AND document = %s",
                       (mv, document)).fetchone()
    if row is None:
        raise NotFound("no such Microversion")
    return row


def history(connect, blobs, document, workspace, before=None, limit=None):
    """{"items": [{id, parents, person, created, kind, summary}], "next"} of a Workspace, newest first: up to `limit`
    (text, at most MAX_LIMIT) items, those older than Microversion `before` when given. `next` is the `before` of the
    next page, None on the last. A merge item also has "merged", the name of the Workspace merged in."""
    try:
        limit = DEFAULT_LIMIT if limit is None else int(limit)
    except ValueError:
        raise Invalid("limit: a whole number") from None
    if limit < 1:
        raise Invalid("limit: at least 1")
    limit = min(limit, MAX_LIMIT)
    store = PostgresStore(connect, blobs, document, workspace)
    try:
        found = store.conn.execute("SELECT head FROM workspace WHERE document = %s AND name = %s AND deleted IS NULL",
                                   (store.document_id, workspace)).fetchone()
        if found is None:
            raise NotFound("no such Workspace")
        start = found[0]
        if before is not None:
            parents = _row_of(store.conn, store.document_id, before, "parents")[0]
            start = parents[0] if parents else None
        rows = [] if start is None else store.conn.execute(
            _CHAIN, {"start": start, "document": store.document_id, "count": limit + 1}).fetchall()
        items, cache = [], {}
        for mv, parents, person, name, created, kind, summary, merged in rows[:limit]:
            if not summary or (kind == "import" and summary == IMPORT_SUMMARY):
                summary = _work_out(store, mv, parents, cache) or summary
            item = {"id": str(mv), "parents": [str(p) for p in parents],
                    "person": "import" if person is None and kind == "import" else name,
                    "created": _utc(created).strftime("%Y-%m-%dT%H:%M:%SZ"), "kind": kind, "summary": summary}
            if merged is not None:
                item["merged"] = merged
            items.append(item)
        return {"items": items, "next": items[-1]["id"] if len(rows) > limit else None}
    finally:
        store.close()


def _state(store, mv, cache):
    """(tab id -> hash, Document snapshot) at Microversion `mv` (None: nothing)."""
    if mv is None:
        return {}, {"tabs": []}
    if mv not in cache:
        tabs, manifest = _row_of(store.conn, store.document_id, mv, "tabs, manifest_hash")
        view = store.at_tabs(tabs, manifest)
        try:
            cache[mv] = tabs, H.store_snapshot(view)
        finally:
            view.close()
    return cache[mv]


def _work_out(store, mv, parents, cache):
    """The summary of Microversion `mv` from what differs from its first parent, stored; None when either cannot be
    read (it is tried again next time)."""
    try:
        old_tabs, old = _state(store, parents[0] if parents else None, cache)
        new_tabs, new = _state(store, mv, cache)
        summary = summarise(old_tabs, old, new_tabs, new)
    except (K.KernelError, ValueError, OSError):
        return None
    store.set_summary(mv, summary)
    return summary


def summarise(old_tabs, old, new_tabs, new):
    """One line of what differs between two Document snapshots, `old_tabs` and `new_tabs` their tab hash maps."""
    had = {t["id"] for t in old["tabs"]}
    parts = []
    for row in H.compare_documents(old, new)["tabs"]:
        tid, name = row["id"], row["name"]
        if tid not in had:
            parts.append(f"added tab {name}")
        elif row["status"] == "removed":
            parts.append(f"removed tab {name}")
        else:
            said = [f"{kind} " + ", ".join(f["name"] for f in row["features"] if f["kind"] == kind)
                    for kind in ("added", "changed", "removed") if any(f["kind"] == kind for f in row["features"])]
            said += row["other"]
            said += [line for line in row["lines"] if line.startswith("Renamed")]
            if not said and old_tabs.get(tid) != new_tabs.get(tid):
                said = ["changed"]
            if said:
                parts.append(f"{name}: {'; '.join(said)}")
    text = "; ".join(parts) or "no feature changes"
    return text if len(text) <= MAX_SUMMARY else text[:MAX_SUMMARY - 1] + "…"


# --------------------------------------------------------------------------- restore

@dataclass
class Restore:
    """What restoring writes (`write_whole`'s arguments) and which tabs it touches."""
    tabs: dict          # tab id -> data, or None to remove it
    manifest: bytes
    affected: set       # the tabs whose data or manifest entry changes
    ops: list
    summary: str


def plan_restore(store, microversion):
    """The Restore that takes `store`'s head back to `microversion`, or None when nothing differs. Raises NotFound."""
    tabs, manifest_hash, created = _row_of(store.conn, store.document_id, microversion,
                                           "tabs, manifest_hash, created")
    now = json.loads(bytes(store.read_manifest()))
    view = store.at_tabs(tabs, manifest_hash)
    try:
        then_bytes = bytes(view.read_manifest())
        then = json.loads(then_bytes)
        if then.get("name") != now.get("name"):             # a rename of the Document is not undone
            then["name"] = now.get("name")
            then_bytes = json.dumps(then, indent=1).encode("utf-8")
        head = store.at_tabs(store.tab_hashes())
        try:
            changed = {}
            for tid in set(tabs) | set(head.list_tabs()):
                data = bytes(view.read_tab(tid)) if tid in tabs else None
                if data is None or not head.has_tab(tid) or bytes(head.read_tab(tid)) != data:
                    changed[tid] = data
        finally:
            head.close()
    finally:
        view.close()
    if not changed and then == now:
        return None
    entries = [{e["id"]: e for e in m.get("tabs", [])} for m in (now, then)]
    affected = set(changed) | {t for t in set(entries[0]) | set(entries[1]) if entries[0].get(t) != entries[1].get(t)}
    version = store.conn.execute("SELECT name FROM version WHERE document = %s AND microversion = %s "
                                 "ORDER BY created LIMIT 1", (store.document_id, str(microversion))).fetchone()
    target = version[0] if version else _utc(created).strftime("%Y-%m-%d %H:%M:%S UTC")
    return Restore(changed, then_bytes, affected, [{"op": "restore", "to": str(microversion)}],
                   f"Restore to {target}")
