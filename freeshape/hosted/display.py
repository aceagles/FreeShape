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

`sweep` (I3.6) lists, and with `apply` deletes, the objects under `display/` that no row names (meshes: that no kept
manifest names) and that are older than a grace period. Run it by hand: `python -m freeshape.hosted.display sweep
[--apply] [--grace-days 7] [--db DSN] [--blobs URL]` (`$FS_DB`, `$FS_BLOBS`, credentials in `FS_S3_KEY`/`FS_S3_SECRET`,
as for `hosted import`). It never lists or deletes outside `display/`.

`connect` is a callable returning a psycopg connection (as for PostgresStore); `blobs` the `display/` ObjectBlobStore.
"""
from __future__ import annotations

import argparse
import datetime
import functools
import hashlib
import os
import sys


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
    """True when `data` is a manifest of the wire format this code reads (`wire.readable`). An older (or newer) one is
    not: the display is rebuilt instead (I3.4)."""
    from ..engine import wire
    return wire.readable(data)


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


DEFAULT_GRACE_DAYS = 7
_PREFIX = "display/"


def _mesh_keys(data: bytes):
    """The mesh keys a manifest names, or None when it cannot be read."""
    from ..engine import wire
    from ..engine.contract import AssemblyDisplay, StudioDisplay
    try:
        out = wire.from_wire(data)
    except (ValueError, KeyError, TypeError, AttributeError, IndexError):
        return None
    if isinstance(out, AssemblyDisplay):
        return {p.mesh for p in out.parts.values()}
    if isinstance(out, StudioDisplay):
        return {p.mesh for p in list(out.parts) + list(out.context)}
    return set()


def sweep(connect, blobs, grace_days=DEFAULT_GRACE_DAYS, apply=False, now=None):
    """Objects under `display/` that nothing refers to and that are older than `grace_days`. A manifest object is
    unreferenced when no `display_manifest` row names it; a mesh object when no manifest named by a row does (a pinned
    row counts, as does a head's). With `apply` they are deleted. Returns {"manifests": [(key, size)], "meshes": [...],
    "deleted": bool, "skipped": reason or None}. When a referenced manifest cannot be read (an older wire format, or an
    object that is gone) its meshes are unknown, so no mesh is listed: only manifests are swept."""
    if getattr(blobs, "prefix", None) != _PREFIX:
        raise ValueError(f"sweep works only on the {_PREFIX} prefix of the object store")
    now = now or datetime.datetime.now(datetime.timezone.utc)
    cutoff = now - datetime.timedelta(days=grace_days)
    with connect() as conn:
        named = {r[0] for r in conn.execute("SELECT DISTINCT manifest_key FROM display_manifest").fetchall()}
    held, unreadable = set(), False
    for key in named:
        try:
            keys = _mesh_keys(blobs.get(key, verify=False))
        except Exception:                                        # noqa: BLE001 -- a missing object: its meshes are unknown
            keys = None
        if keys is None:
            unreadable = True
        else:
            held |= keys
    found = blobs.list()
    old = [(k, size) for k, size, when in found if when < cutoff]
    # An object named by a row is a manifest; an object no row names is a mesh unless it parses as a manifest.
    manifests = [(k, size) for k, size in old if k not in named and _is_manifest(blobs, k)]
    mfs = {k for k, _ in manifests}
    meshes = [] if unreadable else [(k, size) for k, size in old if k not in named and k not in held and k not in mfs]
    if apply:
        for k, _ in manifests + meshes:
            blobs.delete(k)
    return {"manifests": manifests, "meshes": meshes, "deleted": apply,
            "skipped": "a stored manifest could not be read; no mesh was listed" if unreadable else None}


def _is_manifest(blobs, key) -> bool:
    """A manifest's key is the sha256 of its bytes; a mesh's key is not, whatever its bytes."""
    try:
        return hashlib.sha256(blobs.get(key, verify=False)).hexdigest() == key
    except Exception:                                            # noqa: BLE001
        return False


def _total(items):
    return sum(size for _, size in items)


def main(argv=None):
    ap = argparse.ArgumentParser(prog="python -m freeshape.hosted.display")
    sub = ap.add_subparsers(dest="command", required=True)
    sw = sub.add_parser("sweep", help="list (and with --apply delete) display objects no manifest row refers to")
    sw.add_argument("--apply", action="store_true", help="delete them; without it only counts and bytes are printed")
    sw.add_argument("--grace-days", type=float, default=DEFAULT_GRACE_DAYS, metavar="N",
                    help="leave objects younger than this many days (default 7)")
    sw.add_argument("--db", default=os.environ.get("FS_DB"), metavar="DSN", help="the Postgres DSN (or $FS_DB)")
    sw.add_argument("--blobs", default=os.environ.get("FS_BLOBS"), metavar="URL",
                    help="the S3 URL with the bucket, https://host[:port]/<bucket> (or $FS_BLOBS)")
    args = ap.parse_args(argv)
    if not args.db or not args.blobs:
        print("display sweep: needs --db and --blobs.", file=sys.stderr)
        return 2
    from . import config as HC
    from . import db
    from .blobs import ObjectBlobStore
    try:
        t = HC.blob_target(args.blobs)
    except HC.ConfigError as e:
        print(f"display sweep: {e}.", file=sys.stderr)
        return 2
    blobs = ObjectBlobStore(t.url, t.bucket, t.access_key, t.secret_key, prefix=_PREFIX)
    try:
        r = sweep(functools.partial(db.connect, args.db), blobs, args.grace_days, args.apply)
    except Exception as e:                                       # noqa: BLE001 -- unreachable database or store
        print(f"display sweep: {type(e).__name__}: {e}", file=sys.stderr)
        return 1
    verb = "deleted" if args.apply else "would delete"
    print(f"{verb} {len(r['manifests'])} manifest(s), {_total(r['manifests'])} bytes")
    print(f"{verb} {len(r['meshes'])} mesh(es), {_total(r['meshes'])} bytes")
    if r["skipped"]:
        print(f"note: {r['skipped']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
