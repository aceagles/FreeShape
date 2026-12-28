"""The display manifest of a tab, stored with the Microversion it was built for (I3.3, US-03).

`keep` writes the manifest bytes to the object store (`display/` prefix, under their sha256) and upserts one
`display_manifest` row for (Workspace, tab, Microversion). In the same transaction it deletes the Workspace's other
rows for that tab, unless pinned: a moving head leaves one row per tab, plus the pinned ones. The object of a deleted
row stays in the store, since another row may name the same bytes.

`pin` and `unpin` mark every row of a Microversion. A pinned row is never deleted by a moving head. Hosted Versions
(PRD 2) pin in create-version; nothing here calls `pin` yet. Both act only on rows that exist: pin a Microversion
whose display has been built.

`manifest` and `manifests` read the bytes back (I3.4); `readable` says whether the code can still read them. A manifest
whose wire format version is not the code's is ignored (the caller rebuilds and stores a new one).

`connect` is a callable returning a psycopg connection (as for PostgresStore); `blobs` the `display/` ObjectBlobStore.
"""
from __future__ import annotations

import hashlib
import json
import struct


def keep(connect, blobs, workspace, tab, microversion, manifest: bytes) -> str:
    """Store `manifest` as `tab`'s display for `microversion` of the Workspace with id `workspace`; returns its
    object key. The object is written before the row, so a row never names a missing object."""
    key = hashlib.sha256(manifest).hexdigest()
    blobs.put(manifest, key=key)
    with connect() as conn:
        with conn.transaction():
            conn.execute(
                "INSERT INTO display_manifest (workspace, tab, microversion, manifest_key) VALUES (%s, %s, %s, %s) "
                "ON CONFLICT (workspace, tab, microversion) DO UPDATE SET manifest_key = EXCLUDED.manifest_key",
                (workspace, tab, microversion, key))
            conn.execute("DELETE FROM display_manifest WHERE workspace = %s AND tab = %s AND microversion <> %s "
                         "AND NOT pinned", (workspace, tab, microversion))
    return key


def rows(connect, workspace, tab):
    """[(microversion, manifest_key, pinned)] stored for `tab` in the Workspace, oldest first."""
    with connect() as conn:
        return conn.execute("SELECT microversion, manifest_key, pinned FROM display_manifest "
                            "WHERE workspace = %s AND tab = %s ORDER BY created, microversion",
                            (workspace, tab)).fetchall()


def _set_pinned(connect, microversion, pinned) -> int:
    with connect() as conn:
        cur = conn.execute("UPDATE display_manifest SET pinned = %s WHERE microversion = %s", (pinned, microversion))
        return cur.rowcount


def pin(connect, microversion) -> int:
    """Keep every stored display of `microversion` through later head moves; returns the rows pinned."""
    return _set_pinned(connect, microversion, True)


def unpin(connect, microversion) -> int:
    """Let a moving head delete the displays of `microversion` again; returns the rows unpinned. A row no longer
    the head's is deleted by the next `keep` for its tab, not at once."""
    return _set_pinned(connect, microversion, False)


def readable(data: bytes) -> bool:
    """True when `data` is a manifest of the wire format this code reads: the magic and a header whose version is
    `wire.VERSION`. An older (or newer) one is not: the display is rebuilt instead (I3.4)."""
    from ..engine import wire
    try:
        if bytes(data[:4]) != wire.MAGIC:
            return False
        (hlen,) = struct.unpack_from("<I", data, 4)
        return json.loads(bytes(data[8:8 + hlen])).get("version") == wire.VERSION
    except (ValueError, TypeError, AttributeError, struct.error):
        return False


def manifest(connect, blobs, workspace, tab, microversion):
    """The stored display of `tab` at `microversion`: its bytes, or None when there is no row, the object is gone or
    the manifest is not of a format this code reads."""
    with connect() as conn:
        row = conn.execute("SELECT manifest_key FROM display_manifest WHERE workspace = %s AND tab = %s "
                           "AND microversion = %s", (workspace, tab, microversion)).fetchone()
    return None if row is None else _read(blobs, row[0])


def manifests(connect, blobs, workspace, tab):
    """Every readable stored display of `tab` in the Workspace (any Microversion), oldest first."""
    found = (_read(blobs, key) for _, key, _ in rows(connect, workspace, tab))
    return [m for m in found if m is not None]


def _read(blobs, key):
    from .. import blobstore
    try:
        data = blobs.get(key, verify=False)
    except blobstore.BlobError:
        return None
    return data if readable(data) else None
