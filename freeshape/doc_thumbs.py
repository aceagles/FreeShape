"""Home-page pictures of Documents for `freeshape serve` (FS-78): one small PNG per Document, sent by the browser
client, kept in `<data dir>/thumbnails-server/` beside the server's autosaves.

Nothing is written into a Document folder, so document.json and the desktop app never see these files (the desktop
keeps its own pictures in its Qt data folder, freeshape/ui/home.py). The file name is a hash of the Document id: the
id never becomes part of a path. A picture that is lost only brings the plain icon back until the next one is sent.
"""
import hashlib
import os
import struct
import tempfile

DIR = "thumbnails-server"
MAX_BYTES = 512 * 1024          # the body limit of POST /documents/<id>/thumbnail
MAX_SIDE = 1024                 # widest and tallest picture taken, in pixels
_PNG = b"\x89PNG\r\n\x1a\n"


class NotAPicture(ValueError):
    """The bytes are not a PNG this store takes; the message says why."""


def path(data_dir, doc_id):
    return os.path.join(data_dir, DIR, hashlib.sha1(f"document:{doc_id}".encode()).hexdigest() + ".png")


def check(data):
    """Raise NotAPicture unless `data` starts as a PNG (signature and IHDR) of at most MAX_SIDE pixels a side."""
    if len(data) > MAX_BYTES:
        raise NotAPicture(f"the picture is over {MAX_BYTES} bytes")
    if len(data) < 33 or data[:8] != _PNG or data[8:16] != b"\x00\x00\x00\rIHDR":
        raise NotAPicture("the picture is not a PNG")
    width, height = struct.unpack(">II", data[16:24])
    if not (1 <= width <= MAX_SIDE and 1 <= height <= MAX_SIDE):
        raise NotAPicture(f"the picture must be 1 to {MAX_SIDE} pixels a side")


def write(data_dir, doc_id, data):
    """Keep `data` (checked) as the picture of `doc_id`, replacing the last one whole; return its stamp."""
    check(data)
    target = path(data_dir, doc_id)
    os.makedirs(os.path.dirname(target), exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(target), suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        os.replace(tmp, target)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    return stamp(data_dir, doc_id)


def stamp(data_dir, doc_id):
    """When the picture of `doc_id` was written (milliseconds, a whole number: it names the version in a URL), or
    None when there is none."""
    try:
        return os.stat(path(data_dir, doc_id)).st_mtime_ns // 1_000_000
    except OSError:
        return None


def read(data_dir, doc_id):
    """The picture's bytes, or None."""
    try:
        with open(path(data_dir, doc_id), "rb") as fh:
            return fh.read(MAX_BYTES + 1)
    except OSError:
        return None
