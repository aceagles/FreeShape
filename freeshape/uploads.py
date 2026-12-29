"""Chunked, resumable uploads of a file too big for one request (Large Assembly Loading, I4.1; ADR 0021).

A client starts an upload with the file's name and size, sends the file in chunks of `CHUNK_BYTES` (each chunk by its
number, in any order, any number of times), asks which chunks the server holds (to resume), and completes it: the
server checks every chunk is there, joins them, checks the file starts like a STEP or BREP file and hands the bytes
to the caller to store as a blob. This module holds the rules; `serve.py` holds the routes and stores the blob.

Chunks wait in a staging area, one folder (or, hosted, one `uploads/` key prefix) per Document and upload:

    <doc>/<upload>/meta      JSON: name, size, chunk_bytes, person, created
    <doc>/<upload>/c000000   chunk 0 (c000001, ...)

A staging area has five calls: `write`, `read`, `files`, `uploads`, `remove` (`FolderStaging` here; the hosted one,
`ObjectStaging`, is in hosted/blobs.py). An upload nobody has written to for `EXPIRY_SECONDS` is removed by `sweep`,
which the server runs at start-up and each time an upload starts. A person has at most `MAX_OPEN` open uploads on a
Document, and an upload answers only to the person who started it.

Every chunk has one length: `chunk_bytes`, except the last, which is what is left of `size`. A chunk of another
length is refused, so the joined file has exactly `size` bytes whatever order the chunks came in.
"""
from __future__ import annotations

import json
import os
import re
import secrets
import shutil
import tempfile
import threading
import time

from . import blobstore, step_import
from . import file_roots as FR

CHUNK_BYTES = 32 * 2 ** 20
MAX_OPEN = 2                              # open uploads one person may have on one Document
EXPIRY_SECONDS = 24 * 3600
MAX_NAME = 255
_ID = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_CHUNK = re.compile(r"^c([0-9]{6})$")
META = "meta"


def split_from_env():
    """Test seam (I4.8): with FREESHAPE_TEST=1 and FS_UPLOAD_SPLIT=<n> in the environment, an upload is cut into n chunks
    (the chunk size is the file's size over n, rounded up) instead of 32 MiB ones, so a small fixture goes up in several
    chunks. Inert in every real run (None)."""
    if os.environ.get("FREESHAPE_TEST") != "1":
        return None
    try:
        n = int(os.environ.get("FS_UPLOAD_SPLIT") or 0)
    except ValueError:
        return None
    return n if 1 < n <= 1000 else None


class UploadError(Exception):
    """A refusal: `status` is the HTTP status, `str(error)` the text for the person."""

    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


def chunk_name(n) -> str:
    return f"c{n:06d}"


def chunk_count(size, chunk_bytes=CHUNK_BYTES) -> int:
    return -(-size // chunk_bytes)


def chunk_length(size, n, chunk_bytes=CHUNK_BYTES) -> int:
    """The bytes chunk `n` of a file of `size` bytes holds."""
    return min(chunk_bytes, size - n * chunk_bytes)


# --------------------------------------------------------------------------- staging in a folder

class FolderStaging:
    """Staging in a folder tree. `root` None: a temporary folder, made at the first write and removed by `close`."""

    def __init__(self, root=None):
        self._given = os.fspath(root) if root is not None else None
        self._made = None
        self._lock = threading.Lock()

    def _root(self, create=False):
        with self._lock:
            if self._given is not None:
                if create:
                    os.makedirs(self._given, mode=0o700, exist_ok=True)
                return self._given
            if self._made is None and create:
                self._made = tempfile.mkdtemp(prefix="freeshape-uploads-")
            return self._made

    def _dir(self, doc, up, create=False):
        if not _ID.match(doc) or not _ID.match(up):
            raise UploadError(404, "not found")
        root = self._root(create)
        if root is None:
            return None
        path = os.path.join(root, doc, up)
        if create:
            os.makedirs(path, mode=0o700, exist_ok=True)
        return path

    def write(self, doc, up, name, data):
        path = self._dir(doc, up, create=True)
        tmp = os.path.join(path, f".tmp-{name}-{secrets.token_hex(4)}")
        with open(tmp, "wb") as fh:
            fh.write(data)
        os.replace(tmp, os.path.join(path, name))

    def read(self, doc, up, name):
        path = self._dir(doc, up)
        try:
            with open(os.path.join(path, name), "rb") as fh:
                return fh.read()
        except (FileNotFoundError, TypeError):
            return None

    def files(self, doc, up):
        """{name: (size, modification time)} of the upload's files."""
        path = self._dir(doc, up)
        out = {}
        try:
            for entry in os.scandir(path):
                if entry.is_file(follow_symlinks=False) and not entry.name.startswith("."):
                    st = entry.stat(follow_symlinks=False)
                    out[entry.name] = (st.st_size, st.st_mtime)
        except (FileNotFoundError, TypeError):
            pass
        return out

    def uploads(self, doc=None):
        """[(doc, upload)] held, for one Document or all."""
        root = self._root()
        if root is None or not os.path.isdir(root):
            return []
        docs = [doc] if doc is not None else sorted(os.listdir(root))
        found = []
        for d in docs:
            if not _ID.match(d):
                continue
            try:
                names = sorted(os.listdir(os.path.join(root, d)))
            except (FileNotFoundError, NotADirectoryError):
                continue
            found.extend((d, u) for u in names if _ID.match(u))
        return found

    def remove(self, doc, up):
        path = self._dir(doc, up)
        if path is not None:
            shutil.rmtree(path, ignore_errors=True)
            try:
                os.rmdir(os.path.dirname(path))               # the Document's folder, when this was its last upload
            except OSError:
                pass

    def close(self):
        """Remove the temporary folder, when this staging made one."""
        with self._lock:
            made, self._made = self._made, None
        if made is not None:
            shutil.rmtree(made, ignore_errors=True)


# --------------------------------------------------------------------------- the rules

class Uploads:
    """The upload rules over a staging area. `clock` is the time source (seconds), for tests."""

    def __init__(self, staging, clock=time.time, chunk_bytes=None, split=None):
        self.staging = staging
        self.clock = clock
        self.chunk_bytes = CHUNK_BYTES if chunk_bytes is None else chunk_bytes
        self.split = split                # test seam (I4.8): cut each upload into this many chunks (see `split_from_env`)
        self._lock = threading.Lock()

    # -- helpers
    def _meta(self, doc, up, person):
        """The upload's meta record. 404 when there is none or it belongs to another person."""
        raw = self.staging.read(doc, up, META)
        if raw is None:
            raise UploadError(404, "no such upload")
        try:
            meta = json.loads(raw)
        except ValueError:
            raise UploadError(404, "no such upload") from None
        if meta.get("person") != person:
            raise UploadError(404, "no such upload")
        return meta

    @staticmethod
    def _received(files):
        return sorted(int(m.group(1)) for name in files if (m := _CHUNK.match(name)))

    # -- calls
    def start(self, doc, person, name, size, max_bytes=blobstore.IMPORT_MAX_BYTES):
        """Open an upload of `size` bytes named `name`: {"upload", "chunk_bytes"}. 400 for a bad name or size, 413 over
        `max_bytes` (the text of an import over the limit), 409 when the person has `MAX_OPEN` open already."""
        if not isinstance(name, str) or not name.strip() or len(name) > MAX_NAME:
            raise UploadError(400, f"name must be a file name of 1 to {MAX_NAME} characters")
        if not isinstance(size, int) or isinstance(size, bool) or size < 1:
            raise UploadError(400, "size must be the file's size in bytes, at least 1")
        if size > max_bytes:
            raise UploadError(413, str(FR.too_big(size, max_bytes)))
        with self._lock:
            self.sweep()
            mine = 0
            for _, up in self.staging.uploads(doc):
                try:
                    self._meta(doc, up, person)
                    mine += 1
                except UploadError:
                    pass
            if mine >= MAX_OPEN:
                raise UploadError(409, f"you already have {MAX_OPEN} uploads open on this Document; finish or delete "
                                       "one before starting another")
            up = secrets.token_hex(16)
            chunk_bytes = self.chunk_bytes if not self.split else min(self.chunk_bytes, max(1, -(-size // self.split)))
            meta = {"name": step_import.clean_file_name(name), "size": size, "chunk_bytes": chunk_bytes,
                    "person": person, "created": self.clock()}
            self.staging.write(doc, up, META, json.dumps(meta).encode())
        return {"upload": up, "chunk_bytes": chunk_bytes}

    def expected(self, doc, up, person, n):
        """The meta and the byte length chunk `n` must have; 404 for an unknown upload, 400 for a chunk number the
        file does not have. Called before the body of a chunk is read."""
        meta = self._meta(doc, up, person)
        count = chunk_count(meta["size"], meta["chunk_bytes"])
        if not 0 <= n < count:
            raise UploadError(400, f"chunk {n} is out of range: this upload has chunks 0 to {count - 1}")
        return chunk_length(meta["size"], n, meta["chunk_bytes"])

    def put(self, doc, up, person, n, data):
        """Keep chunk `n`. The same chunk again replaces itself. 400 when its length is not the one `expected` gives."""
        want = self.expected(doc, up, person, n)
        if len(data) != want:
            raise UploadError(400, f"chunk {n} must be {want} bytes; it is {len(data)}")
        self.staging.write(doc, up, chunk_name(n), data)

    def status(self, doc, up, person):
        """{"received": [chunk numbers held], "size", "chunk_bytes"}, for a client to resume."""
        meta = self._meta(doc, up, person)
        return {"received": self._received(self.staging.files(doc, up)), "size": meta["size"],
                "chunk_bytes": meta["chunk_bytes"]}

    def join(self, doc, up, person):
        """The file's bytes and name, once every chunk is held and the file starts like a STEP or BREP file. 409 naming
        the first chunk that is missing (or the total that is wrong); 415 for another start, and then the upload is
        removed. The caller stores the bytes, then calls `drop`."""
        meta = self._meta(doc, up, person)
        size, cb = meta["size"], meta["chunk_bytes"]
        files = self.staging.files(doc, up)
        count = chunk_count(size, cb)
        have = set(self._received(files))
        for n in range(count):
            if n not in have:
                raise UploadError(409, f"chunk {n} has not been uploaded")
        for n in range(count):
            if files[chunk_name(n)][0] != chunk_length(size, n, cb):
                raise UploadError(409, f"chunk {n} is {files[chunk_name(n)][0]} bytes, not {chunk_length(size, n, cb)}")
        total = sum(files[chunk_name(n)][0] for n in range(count))
        if total != size:
            raise UploadError(409, f"the chunks hold {total} bytes; the upload said {size}")
        first = self.staging.read(doc, up, chunk_name(0)) or b""
        if step_import.sniff(first) is None:
            self.staging.remove(doc, up)
            raise UploadError(415, "the file is not a STEP (ISO-10303-21;) or BREP (DBRep_DrawableShape) file; "
                                   "the upload was removed")
        out = bytearray(first)
        del first
        for n in range(1, count):
            out += self.staging.read(doc, up, chunk_name(n)) or b""
        if len(out) != size:
            raise UploadError(409, f"the chunks hold {len(out)} bytes; the upload said {size}")
        return out, meta["name"]

    def drop(self, doc, up, person):
        """Remove the upload and its chunks. 404 for an unknown upload."""
        self._meta(doc, up, person)
        self.staging.remove(doc, up)

    def sweep(self, now=None):
        """Remove every upload nothing was written to in the last `EXPIRY_SECONDS`. Returns how many went."""
        now = self.clock() if now is None else now
        gone = 0
        for doc, up in self.staging.uploads():
            files = self.staging.files(doc, up)
            newest = max((t for _, t in files.values()), default=0)
            if newest < now - EXPIRY_SECONDS:
                self.staging.remove(doc, up)
                gone += 1
        return gone
