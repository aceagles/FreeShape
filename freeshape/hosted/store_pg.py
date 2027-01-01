"""PostgresStore: a DocumentStore over the head Microversion of one (Document, Workspace) in the hosted database.

Reads come from a base head: the Workspace's head Microversion, loaded on first use. Its `manifest_hash` and its
`tabs` map (tab id -> hash) name rows of `tab_content`, which holds the bytes as text. The base moves only when
this store commits, or when `refresh()` reloads it; a second store on the same Workspace keeps its own base.

Writes to the manifest and to tab data are staged in the store object. The store reads back its own staged
writes; nothing else sees them until `commit(...)`. One transaction then inserts the new `tab_content` rows and
one `microversion` row whose parents name the base head, and moves `workspace.head` with a compare-and-set on the
base head. When another commit moved the head first, `HeadMoved` is raised and the transaction writes nothing;
the staged writes are kept.

Blobs go to an `ObjectBlobStore` (content-addressed, shared by every Document), with a `blob_ref` row per
(Document, tab, key): a blob belongs to a tab when its row exists. Document-level blobs (no tab) use the tab
name "". Side data (autosaves) goes to `side_file` for the Workspace; the blobs side data names are recorded
there too, under their own area. Blob refs and side data are written at once, not staged: neither is part of a
Microversion.

A content hash is the sha256 hex of the bytes. Tab data and the manifest must be UTF-8 text with no NUL, since
`tab_content.data` is text; anything else is refused when it is written.
"""
from __future__ import annotations

import copy
import hashlib
import uuid

from psycopg.types.json import Jsonb

from .. import blobstore
from .. import kernel as K
from ..docstore import MANIFEST_NAME, DocumentStore, check_file_name, named_blobs

SIDE_AREA = "side"              # side_file.area of side data
SIDE_BLOB_AREA = "side-blob"    # side_file.area of a side blob's ref (key = blob key, data empty)
DOCUMENT_TAB = ""               # blob_ref.tab of a Document-level blob
_DELETED = object()             # a staged delete in the tab overlay


class HeadMoved(K.KernelError):
    """The Workspace head is no longer the head this store's writes were made on: another commit came first."""

    def __init__(self, expected, found):
        super().__init__(f"the Workspace head moved from {expected} to {found}; refresh and try again")
        self.expected = expected
        self.found = found


def content_hash(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _as_text(data, label) -> tuple[bytes, str]:
    """`data` as bytes and as the text `tab_content` keeps. Raises UnicodeDecodeError (as a FolderStore does)
    for bytes that are not UTF-8, and K.KernelError for a NUL, which a Postgres text column cannot hold."""
    data = bytes(data)
    text = data.decode("utf-8")
    if "\x00" in text:
        raise K.KernelError(f"{label}: a NUL character cannot be stored")
    return data, text


class PostgresStore(DocumentStore):
    """The head of one (Document, Workspace). `connect` is a callable returning a new psycopg connection (such as
    `functools.partial(db.connect, dsn)`); `blobs` an `ObjectBlobStore`."""

    def __init__(self, connect, blobs, document_id, workspace="main"):
        self._connect = connect
        self._conn = None
        self._blobstore = blobs
        self.document_id = uuid.UUID(str(document_id))
        self.workspace = workspace
        self._workspace_id = None
        self._loaded = False
        self.head = None                # the base head Microversion id (None: the Workspace has none yet)
        self._base_tabs = {}            # tab id -> content hash, at the base head
        self._base_manifest = None      # manifest content hash at the base head
        self._manifest = None           # staged manifest bytes
        self._staged = {}               # tab id -> staged bytes, or _DELETED
        self._files = {}
        self._content = {}              # content hash -> bytes read (rows never change)

    def describe(self):
        return f"the hosted Document {self.document_id} (Workspace {self.workspace!r})"

    # -- the connection and the base head ------------------------------------------------------------------
    @property
    def conn(self):
        if self._conn is None or self._conn.closed:
            self._conn = self._connect()
            self._conn.autocommit = True        # one statement each; commit() opens its own transaction
        return self._conn

    def close(self):
        if self._conn is not None:
            self._conn.close()
            self._conn = None

    def _load(self):
        if not self._loaded:
            self.refresh()

    def refresh(self):
        """Reload the base from the Workspace's current head. Staged writes are kept, on top of the new base."""
        row = self.conn.execute("SELECT id, head FROM workspace WHERE document = %s AND name = %s AND deleted IS NULL",
                                (self.document_id, self.workspace)).fetchone()
        if row is None:
            raise K.KernelError(f"{self.describe()}: no such Workspace")
        self._workspace_id, head = row
        tabs, manifest = {}, None
        if head is not None:
            mv = self.conn.execute("SELECT tabs, manifest_hash FROM microversion WHERE id = %s", (head,)).fetchone()
            if mv is None:
                raise K.KernelError(f"{self.describe()}: its head Microversion {head} is missing")
            tabs, manifest = dict(mv[0]), mv[1]
        self.head, self._base_tabs, self._base_manifest, self._loaded = head, tabs, manifest, True

    def at_tabs(self, tabs, manifest_hash=None):
        """A read-only view of this Document with `tabs` (tab id -> content hash) as its tab data and the manifest
        whose content hash is `manifest_hash` (a Microversion's `tabs` and `manifest_hash`). Without
        `manifest_hash` it keeps this store's base manifest. Staged writes are not in the view; it shares the
        content cache."""
        self._load()
        view = copy.copy(self)
        view._conn = None
        view._base_tabs = dict(tabs)
        if manifest_hash is not None:
            view._base_manifest = manifest_hash
        view._manifest, view._staged, view._files = None, {}, {}
        return view

    def tab_hashes(self):
        """{tab id: content hash} at the base head."""
        self._load()
        return dict(self._base_tabs)

    def _read_content(self, h, label) -> bytes:
        data = self._content.get(h)
        if data is None:
            row = self.conn.execute("SELECT data FROM tab_content WHERE hash = %s", (h,)).fetchone()
            if row is None:
                raise K.KernelError(f"{label}: its content {h} is missing from {self.describe()}")
            data = self._content[h] = row[0].encode("utf-8")
        return data

    # -- the manifest --------------------------------------------------------------------------------------
    def read_manifest(self, max_bytes=None):
        self._load()
        if self._manifest is not None:
            data = self._manifest
        elif self._base_manifest is not None:
            data = self._read_content(self._base_manifest, MANIFEST_NAME)
        else:
            raise K.KernelError(f"{MANIFEST_NAME} is missing from {self.describe()}")
        if max_bytes is not None and len(data) > max_bytes:
            raise K.KernelError(f"{MANIFEST_NAME} is over {max_bytes} bytes")
        return data

    def write_manifest(self, data):
        self._manifest, _ = _as_text(data, MANIFEST_NAME)

    # -- tab data ------------------------------------------------------------------------------------------
    def place_tab(self, tab_id, file):
        check_file_name(file, f"tab {tab_id!r}")
        self._files[tab_id] = file

    def _current_ids(self):
        self._load()
        ids = dict.fromkeys(self._base_tabs)
        ids.update(dict.fromkeys(self._staged))
        return [i for i in ids if self._staged.get(i) is not _DELETED]

    def list_tabs(self, tab_ids=None):
        if tab_ids is None:
            return self._current_ids()
        held = set(self._current_ids())
        return [i for i in tab_ids if i in held]

    def has_tab(self, tab_id):
        return tab_id in set(self._current_ids())

    def read_tab(self, tab_id):
        self._load()
        staged = self._staged.get(tab_id)
        if isinstance(staged, bytes):
            return staged
        h = None if staged is _DELETED else self._base_tabs.get(tab_id)
        if h is None:
            raise K.KernelError(f"tab {tab_id!r}: its data is missing from {self.describe()}")
        return self._read_content(h, f"tab {tab_id!r}")

    def write_tab(self, tab_id, data):
        self._staged[tab_id], _ = _as_text(data, f"tab {tab_id!r}")

    def delete_tab(self, tab_id):
        self._load()
        if tab_id in self._base_tabs:
            self._staged[tab_id] = _DELETED
        else:
            self._staged.pop(tab_id, None)

    def file_taken(self, file):
        held = set(self._current_ids())
        return any(f == file and i in held for i, f in self._files.items())

    # -- commit --------------------------------------------------------------------------------------------
    @property
    def dirty(self) -> bool:
        """True when writes are staged that no commit has made visible yet."""
        return self._manifest is not None or bool(self._staged)

    def commit(self, ops, person, summary, op_format, inverse=None, kind="edit", extra_parents=()):
        """Make the staged writes the Workspace's new head Microversion, and return its id. `kind` is its
        microversion.kind; `extra_parents` are parents besides the base head, which stays the first (a merge's source
        head). Raises HeadMoved
        (writing nothing, keeping the staged writes) when the head is no longer this store's base head, and
        K.KernelError when there is no manifest to commit."""
        self._load()
        if self._manifest is None and self._base_manifest is None:
            raise K.KernelError(f"{self.describe()}: a Microversion needs a manifest; none is written")
        contents = {}
        tabs = dict(self._base_tabs)
        for tab_id, data in self._staged.items():
            if data is _DELETED:
                tabs.pop(tab_id, None)
            else:
                tabs[tab_id] = content_hash(data)
                contents[tabs[tab_id]] = data
        manifest = self._base_manifest
        if self._manifest is not None:
            manifest = content_hash(self._manifest)
            contents[manifest] = self._manifest
        new = uuid.uuid4()
        with self.conn.transaction():
            cur = self.conn.cursor()
            self._insert_contents(cur, contents)
            self._insert_microversion(cur, new, tabs, manifest, ops, person, summary, op_format, inverse, kind,
                                      extra_parents)
            self._move_head(cur, new)
        self._content.update(contents)
        self.head, self._base_tabs, self._base_manifest = new, tabs, manifest
        self._manifest, self._staged = None, {}
        return new

    def discard(self):
        """Drop the staged writes."""
        self._manifest, self._staged = None, {}

    def set_summary(self, microversion, summary):
        """Keep a summary worked out after the fact for a Microversion of this Document (hosted/timeline.py)."""
        self.conn.execute("UPDATE microversion SET summary = %s WHERE id = %s AND document = %s",
                          (summary, microversion, self.document_id))

    def _insert_contents(self, cur, contents):
        for h, data in contents.items():
            cur.execute("INSERT INTO tab_content (hash, data) VALUES (%s, %s) ON CONFLICT (hash) DO NOTHING",
                        (h, data.decode("utf-8")))

    def _insert_microversion(self, cur, new, tabs, manifest, ops, person, summary, op_format, inverse, kind,
                             extra_parents):
        parents = ([] if self.head is None else [self.head]) + list(extra_parents)
        cur.execute(
            "INSERT INTO microversion (id, document, workspace, parents, person, ops, inverse, summary, op_format, "
            "tabs, manifest_hash, kind) VALUES (%s, %s, %s, %s::uuid[], %s, %s, %s, %s, %s, %s, %s, %s)",
            (new, self.document_id, self._workspace_id, parents, person, Jsonb(ops),
             None if inverse is None else Jsonb(inverse), summary, op_format, Jsonb(tabs), manifest, kind))

    def _move_head(self, cur, new):
        cur.execute("UPDATE workspace SET head = %s WHERE id = %s AND head IS NOT DISTINCT FROM %s",
                    (new, self._workspace_id, self.head))
        if cur.rowcount != 1:
            found = cur.execute("SELECT head FROM workspace WHERE id = %s", (self._workspace_id,)).fetchone()
            raise HeadMoved(self.head, found[0] if found else None)   # rolls the transaction back

    # -- side data: side_file rows of this Workspace (`where` is ignored) ------------------------------------
    def _workspace(self):
        self._load()
        return self._workspace_id

    def write_side(self, key, data, where=None):
        name = self._side_name(key)
        self.conn.execute(
            "INSERT INTO side_file (document, workspace, area, key, data) VALUES (%s, %s, %s, %s, %s) "
            "ON CONFLICT (document, workspace, area, key) DO UPDATE SET data = EXCLUDED.data",
            (self.document_id, self._workspace(), SIDE_AREA, name, bytes(data)))

    def read_side(self, key, where=None):
        name = self._side_name(key)
        row = self.conn.execute(
            "SELECT data FROM side_file WHERE document = %s AND workspace = %s AND area = %s AND key = %s",
            (self.document_id, self._workspace(), SIDE_AREA, name)).fetchone()
        if row is None:
            raise K.KernelError(f"side key {key!r}: nothing is kept under it in {self.describe()}")
        return bytes(row[0])

    def delete_side(self, key, where=None):
        name = self._side_name(key)
        ws = self._workspace()
        with self.conn.transaction():
            self.conn.execute(
                "DELETE FROM side_file WHERE document = %s AND workspace = %s AND area = %s AND key = %s",
                (self.document_id, ws, SIDE_AREA, name))
            datas = [bytes(r[0]) for r in self.conn.execute(
                "SELECT data FROM side_file WHERE document = %s AND workspace = %s AND area = %s",
                (self.document_id, ws, SIDE_AREA))]
            side = self.side_blobs()
            held = [r[0] for r in self.conn.execute(
                "SELECT key FROM side_file WHERE document = %s AND workspace = %s AND area = %s",
                (self.document_id, ws, SIDE_BLOB_AREA))]
            keep = named_blobs(datas, side) if held else set()
            drop = [k for k in held if k not in keep]
            if drop:
                self.conn.execute(
                    "DELETE FROM side_file WHERE document = %s AND workspace = %s AND area = %s AND key = ANY(%s)",
                    (self.document_id, ws, SIDE_BLOB_AREA, drop))

    def side_blobs(self, where=None):
        """Blobs kept with side data: objects in the blob store, each recorded by a side_file row of its own."""
        return _SideBlobs(self)

    # -- blobs: the object store, with a blob_ref row per (Document, tab, key) -------------------------------
    def _has_ref(self, key, tab_id):
        return self.conn.execute(
            "SELECT 1 FROM blob_ref WHERE document = %s AND tab = %s AND key = %s",
            (self.document_id, DOCUMENT_TAB if tab_id is None else tab_id, key)).fetchone() is not None

    def read_blob(self, key, tab_id=None, max_bytes=blobstore.DEFAULT_MAX_BYTES):
        blobstore._check_key(key)
        if not self._has_ref(key, tab_id):
            raise blobstore.BlobError(f"no blob {key}")
        return self._blobstore.get(key, max_bytes=max_bytes)

    def write_blob(self, data, tab_id=None):
        key = self._blobstore.put(data)
        self.conn.execute(
            "INSERT INTO blob_ref (document, tab, key) VALUES (%s, %s, %s) ON CONFLICT DO NOTHING",
            (self.document_id, DOCUMENT_TAB if tab_id is None else tab_id, key))
        return key

    def has_blob(self, key, tab_id=None):
        try:
            blobstore._check_key(key)
        except blobstore.BlobError:
            return False
        return self._has_ref(key, tab_id) and self._blobstore.has(key)

    def ref_blob(self, key, tab_id=None):
        """Make the object `key`, already in the object store (an Import job's blob, I4.4), a blob of `tab_id` as well:
        one blob_ref row, no bytes copied. Raises blobstore.BlobError when the object store has no such object."""
        blobstore._check_key(key)
        if not self._blobstore.has(key):
            raise blobstore.BlobError(f"no blob {key}")
        self.conn.execute(
            "INSERT INTO blob_ref (document, tab, key) VALUES (%s, %s, %s) ON CONFLICT DO NOTHING",
            (self.document_id, DOCUMENT_TAB if tab_id is None else tab_id, key))


class _SideBlobs:
    """The side blobs of one store's Workspace, with the method names of blobstore.BlobStore."""

    def __init__(self, store):
        self.store = store

    def _has_ref(self, key):
        s = self.store
        return s.conn.execute(
            "SELECT 1 FROM side_file WHERE document = %s AND workspace = %s AND area = %s AND key = %s",
            (s.document_id, s._workspace(), SIDE_BLOB_AREA, key)).fetchone() is not None

    def get(self, key, max_bytes=blobstore.DEFAULT_MAX_BYTES):
        blobstore._check_key(key)
        if not self._has_ref(key):
            raise blobstore.BlobError(f"no blob {key}")
        return self.store._blobstore.get(key, max_bytes=max_bytes)

    def put(self, data):
        s = self.store
        key = s._blobstore.put(data)
        s.conn.execute(
            "INSERT INTO side_file (document, workspace, area, key, data) VALUES (%s, %s, %s, %s, %s) "
            "ON CONFLICT DO NOTHING", (s.document_id, s._workspace(), SIDE_BLOB_AREA, key, b""))
        return key

    def has(self, key):
        try:
            blobstore._check_key(key)
        except blobstore.BlobError:
            return False
        return self._has_ref(key) and self.store._blobstore.has(key)
