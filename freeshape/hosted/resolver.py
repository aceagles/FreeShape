"""Where a hosted cross-Document link finds the Document it names (I6.2).

`HostedResolver` is the `sources.SourceResolver` of `serve --hosted`: Documents are rows of the database, a Version
is a row of the `version` table naming a Microversion, and `open_version` reads that Microversion's tab hash map
(`microversion.tabs`) and manifest through a `PostgresStore.at_tabs` view. It runs as the service: nothing here
checks a person. The view rule (a person who adds or changes a link needs view on the source Document) is made by
serve before the edit reaches the session; a viewer of the linking Document sees the pinned geometry without any
grant on the source.
"""
from __future__ import annotations

import uuid

from .. import kernel as K
from ..sources import SourceResolver
from .store_pg import PostgresStore


def _key(doc_id):
    """`doc_id` as a UUID, or None when it is not one (a folder-mode id, or junk)."""
    try:
        return uuid.UUID(str(doc_id)) if isinstance(doc_id, (str, uuid.UUID)) else None
    except ValueError:
        return None


class HostedResolver(SourceResolver):
    """`connect` returns a new psycopg connection; `blobs` is the ObjectBlobStore. Holds no connection between calls."""

    def __init__(self, connect, blobs):
        self._connect = connect
        self._blobs = blobs

    def document(self, doc_id):
        key = _key(doc_id)
        if key is None:
            return None
        with self._connect() as conn:
            row = conn.execute("SELECT name FROM document WHERE id = %s AND deleted IS NULL", (key,)).fetchone()
        return row[0] if row else None

    def _need(self, doc_id):
        if self.document(doc_id) is None:
            raise K.KernelError(f"Document “{doc_id}” is not in the hosted database")
        return _key(doc_id)

    def versions(self, doc_id):
        key = self._need(doc_id)
        with self._connect() as conn:
            rows = conn.execute("SELECT name, note, EXTRACT(EPOCH FROM created), microversion FROM version "
                                "WHERE document = %s ORDER BY created, name", (key,)).fetchall()
        return [{"name": n, "note": note, "time": int(t), "commit": str(mv)} for n, note, t, mv in rows]

    def open_version(self, doc_id, name):
        from ..doc_folder import FolderDocument
        key = self._need(doc_id)
        with self._connect() as conn:
            row = conn.execute(
                "SELECT v.note, EXTRACT(EPOCH FROM v.created), v.microversion, w.name, m.tabs, m.manifest_hash "
                "FROM version v JOIN workspace w ON w.id = v.workspace JOIN microversion m ON m.id = v.microversion "
                "WHERE v.document = %s AND v.name = %s", (key, name)).fetchone()
        if row is None:
            raise K.KernelError(f"Document “{doc_id}” has no Version named {name!r}")
        note, when, mv, workspace, tabs, manifest = row
        base = PostgresStore(self._connect, self._blobs, key, workspace)
        try:
            store = base.at_tabs(dict(tabs), manifest)
            try:
                view = FolderDocument.open_on(store)      # every tab is read now: the view keeps no connection open
            finally:
                store.close()
        except K.KernelError:
            raise
        except Exception as e:
            raise K.KernelError(f"Version {name!r} of Document “{doc_id}” is not readable: {e}") from e
        finally:
            base.close()
        view.read_only = True
        view.version = {"name": name, "commit": str(mv), "note": note, "time": int(when)}
        return view
