"""`python -m freeshape hosted ...` (I6.4): operator commands for the hosted store. Headless: never imports Qt.

`hosted import <folder> --owner <email>` imports one git-folder Document; `hosted import --registry <documents.json>`
imports every Document the registry lists, those that others link to first so the links map. One line per Document,
then the warnings; exit 1 when any Document failed."""
from __future__ import annotations

import argparse
import functools
import json
import os
import sys


def _parser():
    ap = argparse.ArgumentParser(prog="freeshape hosted")
    sub = ap.add_subparsers(dest="command", required=True)
    imp = sub.add_parser("import", help="import git-folder Documents into the hosted store")
    imp.add_argument("folder", nargs="?", help="the Document folder to import")
    imp.add_argument("--registry", metavar="documents.json", help="import every Document this registry lists")
    imp.add_argument("--owner", required=True, metavar="EMAIL", help="the person who owns the imported Documents")
    imp.add_argument("--db", default=os.environ.get("FS_DB"), metavar="DSN", help="the Postgres DSN (or $FS_DB)")
    imp.add_argument("--blobs", default=os.environ.get("FS_BLOBS"), metavar="URL",
                     help="the S3 URL with the bucket, https://host[:port]/<bucket> (credentials in FS_S3_KEY and "
                          "FS_S3_SECRET) (or $FS_BLOBS)")
    return ap


def _link_targets(folder):
    """Ids of the Documents the folder's tabs link to, read from its working files (best effort: [] on any fault)."""
    from ..links import tab_sources
    out = set()
    try:
        with open(os.path.join(folder, "document.json")) as fh:
            manifest = json.load(fh)
        for entry in manifest.get("tabs", []):
            with open(os.path.join(folder, entry["file"])) as fh:
                data = json.load(fh)
            for src in tab_sources(entry.get("kind"), data):
                if isinstance(src, dict) and isinstance(src.get("document"), str):
                    out.add(src["document"])
    except (OSError, ValueError, KeyError, AttributeError, TypeError):
        pass
    return out


def _sources_first(items):
    """`items` ([{id, path, ...}]) ordered so a Document comes after those it links to; a cycle keeps list order."""
    by_id = {i["id"]: i for i in items}
    deps = {i["id"]: (_link_targets(i["path"]) & by_id.keys()) - {i["id"]} for i in items}
    done, order = set(), []

    def visit(doc_id, stack):
        if doc_id in done or doc_id in stack:
            return
        for d in sorted(deps[doc_id]):
            visit(d, stack | {doc_id})
        done.add(doc_id)
        order.append(by_id[doc_id])

    for i in items:
        visit(i["id"], frozenset())
    return order


def _import_command(args, ap):
    if bool(args.folder) == bool(args.registry):
        ap.error("give one Document folder or --registry, not both or neither")
    if not args.db or not args.blobs:
        print("freeshape hosted import: needs --db and --blobs.", file=sys.stderr)
        return 2
    from . import config as HC
    from . import db, people
    from .blobs import ObjectBlobStore
    from .importer import import_folder
    try:
        t = HC.blob_target(args.blobs)
    except HC.ConfigError as e:
        print(f"freeshape hosted import: {e}.", file=sys.stderr)
        return 2
    blobs = ObjectBlobStore(t.url, t.bucket, t.access_key, t.secret_key)
    connect = functools.partial(db.connect, args.db)
    if args.registry:
        from ..doc_registry import DocRegistry
        if not os.path.isfile(args.registry):
            print(f"freeshape hosted import: no registry at {args.registry}.", file=sys.stderr)
            return 2
        items = _sources_first([d for d in DocRegistry(args.registry).list_documents() if not d["missing"]])
        absent = [d for d in DocRegistry(args.registry).list_documents() if d["missing"]]
    else:
        items, absent = [{"id": None, "name": os.path.basename(os.path.abspath(args.folder)),
                          "path": args.folder}], []
    try:
        with connect() as conn:
            db.migrate(conn)
        owner = people.upsert(connect, args.owner, args.owner.split("@")[0])
    except Exception as e:                                       # noqa: BLE001 -- unreachable database, bad DSN
        print(f"freeshape hosted import: cannot reach the hosted database: {type(e).__name__}: {e}", file=sys.stderr)
        return 1
    failed, warnings, id_map = 0, [], {}
    for d in absent:
        failed += 1
        print(f"failed {d['name']} ({d['id']}): the folder {d['path']} is missing", file=sys.stderr)
    for d in items:
        try:
            r = import_folder(d["path"], owner, connect, blobs, id_map)
        except Exception as e:                                   # noqa: BLE001 -- one bad Document must not stop the rest
            failed += 1
            print(f"failed {d['name']} ({d['path']}): {type(e).__name__}: {e}", file=sys.stderr)
            continue
        print(f"imported {r.name} id={r.document_id} versions={len(r.versions)} workspaces={len(r.workspaces)}")
        warnings += [f"{r.name}: {w}" for w in _warnings(r)]
    for w in warnings:
        print(f"warning: {w}")
    return 1 if failed else 0


def _warnings(r):
    out = [f"link to Document {m['document']} (tab {m['tab']}, version {m['version']}) is not imported; kept as it was"
           for m in r.missing_links]
    out += [f"uncommitted changes left out: {p}" for p in r.uncommitted]
    out += [f"commit {c} has no manifest; skipped" for c in r.skipped_commits]
    out += [f"blob file {b} does not match its name; not imported" for b in r.bad_blobs]
    out += [f"branch {b} renamed" for b in r.renamed_branches]
    return out


def main(argv):
    ap = _parser()
    args = ap.parse_args(argv)
    return _import_command(args, ap)
