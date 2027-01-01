"""Import a git-folder Document into the hosted store with its history (I6.3).

`import_folder(path, owner, db, blobs, id_map)` reads the Document folder at `path` through git only (the work
tree is never read as the source of a Microversion) and writes one `document` row with a new hosted id, owned by
`owner`:

* Workspaces: the checked-out branch (`gitstore.current_branch`; HEAD's commit on a detached HEAD) becomes `main`;
  every other branch (`list_branches`) a Workspace of the same name (a branch literally called "main" beside another
  default branch becomes "main-imported", named in the report).
* Microversions: every commit from the root to each head (and to each tag) becomes one whole-tab Microversion: the
  manifest and every tab file at that commit (read with `tree_entries` and the object store), authored "import"
  (person null, kind import, ops `[{"op": "import", "commit": <sha>}]`, no inverse), the commit message as summary, the commit
  time as `created`, parents mapped from the commit's parents. A commit shared by several branches is imported once,
  on the first Workspace (main first, then by name) whose head reaches it. A commit with no `document.json` makes no
  Microversion; its children take its mapped parents.
* Versions: each tag (`list_tags`, `resolve_version`) is a Version on its commit's Microversion, with the tag's note
  and time.
* Blobs: the files of `<tab folder>/blobs/` at each commit are uploaded to `blobs` (an ObjectBlobStore) and given a
  `blob_ref` row for each tab in that folder (the root `blobs/` also for the Document, tab ""). A file whose sha256
  is not its name is left out and listed.
* Ids: the manifest's `id` becomes the hosted id and `id_map[old id] = hosted id`. A cross-Document link source
  (`links.tab_sources`) naming a Document in `id_map` (or this Document's old id) is rewritten to the hosted id; one
  naming any other Document is left as it is and listed in the report. A tab file is re-serialised only when one of
  its sources changed, so its bytes (and content hash) are otherwise the folder's own.

Uncommitted changes in the working folder (`git status`) are left out and listed. Every row is written in one
transaction: on any failure nothing stays in the database (uploaded blobs stay; they are content-addressed and
unreferenced). `db` is a callable returning a new psycopg connection, as for `PostgresStore`.
"""
from __future__ import annotations

import json
import posixpath
import re
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone

from psycopg.types.json import Jsonb

from .. import gitstore as G
from .. import kernel as K
from ..docstore import MANIFEST_NAME, check_file_name
from ..links import tab_sources
from .microversions import OP_FORMAT_VERSION
from .store_pg import DOCUMENT_TAB, _as_text, content_hash

MAIN = "main"
IMPORT_SUMMARY = "import"           # the summary of a commit whose message is empty
_BLOB_NAME = re.compile(r"^[0-9a-f]{64}$")
_REGULAR = ("100644", "100755")


@dataclass
class ImportReport:
    document_id: str                                    # the new hosted id
    name: str
    old_id: str                                         # the folder manifest's id
    workspaces: dict = field(default_factory=dict)      # Workspace name -> head Microversion id (text)
    branches: dict = field(default_factory=dict)        # Workspace name -> the git branch it came from
    versions: list = field(default_factory=list)        # Version names, oldest first
    microversions: dict = field(default_factory=dict)   # commit sha -> Microversion id (text)
    uncommitted: list = field(default_factory=list)     # paths with uncommitted changes, left out
    missing_links: list = field(default_factory=list)   # [{"document", "tab", "version"}] targets not in id_map
    skipped_commits: list = field(default_factory=list) # commits with no manifest: no Microversion
    bad_blobs: list = field(default_factory=list)       # blob files whose content is not their name
    renamed_branches: list = field(default_factory=list)  # a branch "main" beside another default branch


def _owner_id(owner):
    return uuid.UUID(str(getattr(owner, "id", owner)))


def _commits(path, heads):
    """[(sha, [parent shas], unix time, message)] of every commit reachable from `heads`, parents first."""
    out = G.run(["log", "--topo-order", "--reverse", "--format=%H%x1f%P%x1f%ct%x1f%B%x1e", *heads, "--"], path).stdout
    commits = []
    for rec in out.split("\x1e"):
        rec = rec.strip("\n")
        if not rec:
            continue
        sha, parents, when, message = rec.split("\x1f", 3)
        commits.append((sha, parents.split(), int(when or 0), message.strip()))
    return commits


def _reachable(path, head):
    return set(G.run(["rev-list", head, "--"], path).stdout.split())


def _uncommitted(path):
    out = G.run(["status", "--porcelain", "-z", "--untracked-files=all"], path).stdout
    paths, parts, i = [], out.split("\0"), 0
    while i < len(parts):
        entry = parts[i]
        i += 1
        if len(entry) < 4:
            continue
        paths.append(entry[3:])
        if entry[0] in "RC":                            # a rename's source path follows
            i += 1
    return sorted(set(paths))


class _Importer:
    def __init__(self, path, owner, connect, blobs, id_map, may_link=None):
        self.path, self.connect, self.blobs, self.id_map = path, connect, blobs, id_map
        self.may_link = may_link
        self.owner = _owner_id(owner)
        self.bytes = {}             # git blob sha -> bytes
        self.uploaded = {}          # git blob sha -> blob key (None: content is not its name)
        self.rewritten = {}         # (git blob sha, kind) -> tab bytes after link rewrite
        self.missing = {}           # (document, tab, version) -> entry
        self.blob_refs = set()      # (tab, key)
        self.contents = {}          # content hash -> bytes
        self.bad = []               # blob file paths whose content is not their name

    def read(self, sha):
        data = self.bytes.get(sha)
        if data is None:
            data = self.bytes[sha] = G.read_blob(self.path, sha)
        return data

    # -- one commit ---------------------------------------------------------------------------------------
    def snapshot(self, commit):
        """(manifest bytes, {tab id: tab bytes}, {tab id: folder}) at `commit`, ids and links rewritten; None when
        the commit has no manifest."""
        entries = G.tree_entries(self.path, commit)
        if MANIFEST_NAME not in entries:
            return None
        from ..doc_folder import FolderDocument
        manifest = FolderDocument._read_manifest(G.read_file_at(self.path, commit, MANIFEST_NAME))
        manifest["id"] = self.new_id
        tabs, folders = {}, {}
        for entry in manifest.get("tabs", []):
            tab_id, kind, file = entry.get("id"), entry.get("kind"), entry.get("file")
            check_file_name(file, f"tab {tab_id!r}")
            rel = posixpath.normpath(file.replace("\\", "/"))
            found = entries.get(rel)
            if found is None or found[0] not in _REGULAR:
                continue                                # as in a folder: the tab is listed, its data missing
            tabs[tab_id] = self.tab_bytes(found[1], kind, tab_id)
            folders[tab_id] = posixpath.dirname(rel)
        data, _ = _as_text(json.dumps(manifest, indent=1).encode("utf-8"), MANIFEST_NAME)
        self.blobs_of(entries, folders)
        return data, tabs

    def tab_bytes(self, sha, kind, tab_id):
        key = (sha, kind, tab_id)
        if key not in self.rewritten:
            raw = self.read(sha)
            out = raw
            try:
                data = json.loads(raw)
            except ValueError:
                data = None                             # a damaged tab is kept as it is; opening it reports it
            if isinstance(data, dict) and self.rewrite_links(kind, data, tab_id):
                out = json.dumps(data, indent=1).encode("utf-8")
            self.rewritten[key], _ = _as_text(out, f"tab {tab_id!r}")
        return self.rewritten[key]

    def rewrite_links(self, kind, data, tab_id):
        changed = False
        for src in tab_sources(kind, data):
            doc = src.get("document")
            if not isinstance(doc, str) or not doc:
                continue
            if doc == self.old_id:
                new = self.new_id
            else:
                new = self.id_map.get(doc)
            if new is None:
                if self.may_link is not None and not self.may_link(doc):
                    raise K.KernelError(f"tab {tab_id!r} links to a Document you may not view")
                key = (doc, tab_id, src.get("version"))
                self.missing.setdefault(key, {"document": doc, "tab": tab_id, "version": src.get("version")})
            elif new != doc:
                src["document"] = new
                changed = True
        return changed

    def blobs_of(self, entries, folders):
        """Upload the blobs beside each tab's file (and the Document's, beside the manifest) and note their refs."""
        owners = {}
        for tab_id, folder in folders.items():
            owners.setdefault(folder, []).append(tab_id)
        owners.setdefault("", []).append(DOCUMENT_TAB)
        for folder, tab_ids in owners.items():
            prefix = f"{folder}/blobs/" if folder else "blobs/"
            for rel, (mode, sha) in entries.items():
                name = rel[len(prefix):]
                if not rel.startswith(prefix) or mode not in _REGULAR or not _BLOB_NAME.match(name):
                    continue
                if sha not in self.uploaded:
                    key = self.blobs.put(self.read(sha))
                    self.uploaded[sha] = key if key == name else None
                    if key != name:
                        self.bad.append(rel)
                    self.bytes.pop(sha, None)           # a blob is read once; do not hold it
                if self.uploaded[sha] is not None:
                    self.blob_refs.update((t, name) for t in tab_ids)

    # -- the whole Document -------------------------------------------------------------------------------
    def run(self):
        path = self.path
        if not G.is_repo(path) or G.head(path) is None:
            raise K.KernelError(f"{path} is not a git-folder Document with commits")
        default = G.current_branch(path)
        branches = G.list_branches(path)
        heads = {MAIN: G.resolve_branch(path, default) if default else G.head(path)}
        origin = {MAIN: default or "HEAD"}
        renamed = []
        for b in sorted(branches):
            if b == default:
                continue
            name = b if b != MAIN else "main-imported"
            if name != b:
                renamed.append(b)
            heads[name] = G.resolve_branch(path, b)
            origin[name] = b
        tags = [dict(t, commit=G.resolve_version(path, t["name"])) for t in G.list_tags(path)]

        main_head = heads[MAIN]
        if MANIFEST_NAME not in G.tree_entries(path, main_head):
            raise K.KernelError(f"{path}: its {origin[MAIN]} head has no {MANIFEST_NAME}; not a FreeShape Document")
        from ..doc_folder import FolderDocument
        top = FolderDocument._read_manifest(G.read_file_at(path, main_head, MANIFEST_NAME))
        self.old_id = str(top.get("id") or "")
        if not self.old_id:
            raise K.KernelError(f"{path}: its {MANIFEST_NAME} has no id")
        if self.old_id in self.id_map:
            raise K.KernelError(f"Document {self.old_id} was imported already (as {self.id_map[self.old_id]})")
        doc_uuid = uuid.uuid4()
        self.new_id = str(doc_uuid)
        name = top.get("name") or "Imported"

        order = list(heads)                             # main first, then the branches by name
        reach = {w: _reachable(path, heads[w]) for w in order}
        ws_ids = {w: uuid.uuid4() for w in order}
        commits = _commits(path, [*heads.values(), *(t["commit"] for t in tags)])

        mapped, rows, report = {}, [], ImportReport(self.new_id, name, self.old_id)
        for sha, parents, when, message in commits:
            parent_mvs = list(dict.fromkeys(mv for p in parents for mv in mapped.get(p, [])))
            snap = self.snapshot(sha)
            if snap is None:
                mapped[sha] = parent_mvs
                report.skipped_commits.append(sha)
                continue
            manifest, tabs = snap
            tab_hashes = {}
            for tab_id, data in tabs.items():
                tab_hashes[tab_id] = content_hash(data)
                self.contents[tab_hashes[tab_id]] = data
            manifest_hash = content_hash(manifest)
            self.contents[manifest_hash] = manifest
            workspace = next((w for w in order if sha in reach[w]), MAIN)
            mv = uuid.uuid4()
            mapped[sha] = [mv]
            report.microversions[sha] = str(mv)
            rows.append((mv, ws_ids[workspace], parent_mvs, datetime.fromtimestamp(when, timezone.utc),
                         [{"op": "import", "commit": sha}], message or IMPORT_SUMMARY, tab_hashes, manifest_hash))

        def head_mv(sha):
            mvs = mapped.get(sha) or []
            return mvs[0] if mvs else None

        self.id_map[self.old_id] = self.new_id
        try:
            with self.connect() as conn:
                with conn.transaction():
                    self.write(conn, doc_uuid, name, ws_ids, heads, head_mv, rows, tags)
        except BaseException:
            self.id_map.pop(self.old_id, None)
            raise

        report.workspaces = {w: str(head_mv(heads[w])) if head_mv(heads[w]) else None for w in order}
        report.branches = origin
        report.versions = [t["name"] for t in tags if head_mv(t["commit"])]
        report.uncommitted = _uncommitted(path)
        report.missing_links = list(self.missing.values())
        report.bad_blobs = self.bad
        report.renamed_branches = renamed
        return report

    def write(self, conn, doc_uuid, name, ws_ids, heads, head_mv, rows, tags):
        cur = conn.cursor()
        cur.execute("INSERT INTO document (id, name, owner) VALUES (%s, %s, %s)", (doc_uuid, name, self.owner))
        for w, wid in ws_ids.items():
            cur.execute("INSERT INTO workspace (id, document, name) VALUES (%s, %s, %s)", (wid, doc_uuid, w))
        for h, data in self.contents.items():
            cur.execute("INSERT INTO tab_content (hash, data) VALUES (%s, %s) ON CONFLICT (hash) DO NOTHING",
                        (h, data.decode("utf-8")))
        for mv, wid, parents, created, ops, summary, tabs, manifest_hash in rows:
            cur.execute(
                "INSERT INTO microversion (id, document, workspace, parents, person, created, ops, inverse, summary, "
                "op_format, tabs, manifest_hash, kind) VALUES (%s, %s, %s, %s::uuid[], NULL, %s, %s, NULL, %s, %s, %s, %s, "
                "'import')",
                (mv, doc_uuid, wid, parents, created, Jsonb(ops), summary, OP_FORMAT_VERSION, Jsonb(tabs),
                 manifest_hash))
        for w, wid in ws_ids.items():
            cur.execute("UPDATE workspace SET head = %s WHERE id = %s", (head_mv(heads[w]), wid))
        for t in tags:
            mv = head_mv(t["commit"])
            if mv is None:
                continue
            wid = next(r[1] for r in rows if r[0] == mv)
            cur.execute("INSERT INTO version (id, document, workspace, name, note, microversion, person, created) "
                        "VALUES (%s, %s, %s, %s, %s, %s, NULL, %s)",
                        (uuid.uuid4(), doc_uuid, wid, t["name"], t["note"], mv,
                         datetime.fromtimestamp(t["time"], timezone.utc)))
        for tab, key in sorted(self.blob_refs):
            cur.execute("INSERT INTO blob_ref (document, tab, key) VALUES (%s, %s, %s) ON CONFLICT DO NOTHING",
                        (doc_uuid, tab, key))


def import_folder(path, owner, db, blobs, id_map, may_link=None) -> ImportReport:
    """Import the git-folder Document at `path` as a new hosted Document owned by `owner` (a people.Person or a
    person id); `db` returns a new psycopg connection, `blobs` is the ObjectBlobStore. `id_map` ({old Document id:
    hosted id}) gains this Document's entry and rewrites links to Documents already in it. Raises K.KernelError
    for a folder that is not a Document with commits, or whose id is already in `id_map`, and for a link, at any
    commit, to another Document that `may_link(document id)` refuses (None: links are not checked)."""
    return _Importer(path, owner, db, blobs, id_map, may_link).run()


def import_archive(data, name, owner, db, blobs, id_map, data_dir=None, may_link=None) -> ImportReport:
    """Import the `.fsdoc` archive `data` (bytes) as a new hosted Document owned by `owner` (I6.5): unpack it with
    `doc_archive.unpack` into a fresh temporary folder under `data_dir` (the system's temp folder when None), with a
    registry of its own so the app's registry is not touched, then `import_folder` it. The temporary folder is
    deleted in every case. Raises doc_archive.ArchiveError for an archive that is refused, and whatever
    `import_folder` raises for a Document it cannot import (a K.KernelError)."""
    import os
    import shutil
    import tempfile
    from .. import doc_archive as DA
    from .. import doc_registry as R
    if data_dir is not None:
        os.makedirs(data_dir, exist_ok=True)
    tmp = tempfile.mkdtemp(prefix="fsdoc-upload-", dir=data_dir)
    try:
        folder = DA.unpack(data, tmp, name, registry=R.DocRegistry(os.path.join(tmp, "registry.json")))
        return import_folder(folder, owner, db, blobs, id_map, may_link)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
