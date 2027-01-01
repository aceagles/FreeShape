"""A Document at one Microversion, read-only: what `open?at=` names and the store its session reads.

An at-session is a session of the hosted server like a Workspace's, named `@<microversion id>` where a Workspace name
goes. serve.py refuses every change to it; AtStore refuses every write as well, so nothing that reaches the store can
alter a past state or the Workspace it was made on.
"""
from __future__ import annotations

import uuid

from .. import kernel as K
from . import versions
from .access import NotFound
from .store_pg import PostgresStore


def resolve_at(connect, document, text):
    """The id (canonical text) of the Microversion of Document `document` that the `at` value `text` names, or None.
    `text` is a Microversion id, or `v:<version id>` for the one a Version points at. None: not an id, no such
    Microversion or Version, or one of another Document."""
    if isinstance(text, str) and text.startswith("v:"):
        try:
            return versions.microversion_of(connect, document, text[2:])
        except NotFound:
            return None
    try:
        doc, mv = uuid.UUID(str(document)), uuid.UUID(text)
    except (ValueError, TypeError, AttributeError):
        return None
    if str(mv) != text.lower():                  # the hyphenated form only: no braces, urn: or bare hex
        return None
    with connect() as conn:
        found = conn.execute("SELECT 1 FROM microversion WHERE id = %s AND document = %s", (mv, doc)).fetchone()
    return None if found is None else str(mv)


class AtStore(PostgresStore):
    """The manifest and tab data of one Microversion, from its tab hash map; blobs from the object store. The base
    never moves, every write raises, and there is no side data."""

    def __init__(self, connect, blobs, document_id, microversion):
        super().__init__(connect, blobs, document_id, f"@{microversion}")
        self.microversion = uuid.UUID(microversion)

    def refresh(self):
        row = self.conn.execute("SELECT tabs, manifest_hash FROM microversion WHERE id = %s AND document = %s",
                                (self.microversion, self.document_id)).fetchone()
        if row is None:
            raise K.KernelError(f"{self.describe()}: no such Microversion")
        self.head, self._base_tabs, self._base_manifest, self._loaded = self.microversion, dict(row[0]), row[1], True

    def read_side(self, key, where=None):
        raise K.KernelError(f"side key {key!r}: nothing is kept under it in {self.describe()}")

    def _refuse(self, *args, **kwargs):
        raise K.KernelError(f"{self.describe()} is read-only")

    write_manifest = write_tab = delete_tab = commit = _refuse
    write_blob = ref_blob = write_side = delete_side = side_blobs = _refuse
