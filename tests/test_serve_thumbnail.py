"""FS-78: the home-page picture of a Document on `freeshape serve` (freeshape/doc_thumbs.py and the routes
GET/POST /documents/<id>/thumbnail): kept in the data folder and not in the Document folder, listed by GET /documents,
still there for a new server over the same data folder, and refused for anything that is not a small PNG."""
import http.client
import json
import os
import shutil
import struct
import threading
import zlib

import pytest

from freeshape import doc_registry as R
from freeshape import doc_thumbs as T
from freeshape import serve as SV
from freeshape.engine import process as P

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BRACKET = os.path.join(ROOT, "examples", "documents", "bracket")


def png(width=2, height=2, pad=0):
    """A real grey PNG of that size, with `pad` bytes of text chunk to make it bigger."""
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
    rows = b"".join(b"\x00" + b"\x80" * width for _ in range(height))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 0, 0, 0, 0))
            + (chunk(b"tEXt", b"pad\x00" + b"x" * pad) if pad else b"")
            + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b""))


class _Server:
    def __init__(self, tmp_path, data=True):
        self.root = str(tmp_path / "Documents")
        self.data = str(tmp_path / "data")
        os.makedirs(self.root, exist_ok=True)
        self.registry = R.DocRegistry(os.path.join(self.data, R.REGISTRY_NAME))
        self.server = SV.make_server(None, 0, registry=self.registry, root=self.root,
                                     data_dir=self.data if data else None)
        self.port = self.server.port
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        assert self.server.wait_started(30)

    def bracket(self):
        path = os.path.join(self.root, "Bracket")
        shutil.copytree(BRACKET, path)
        with open(os.path.join(path, "document.json")) as fh:
            doc_id = json.load(fh)["id"]
        self.registry.register_created(doc_id, path)
        return doc_id, path

    def request(self, method, path, data=None, headers=None):
        """(status, parsed JSON or bytes, the response headers)."""
        h = {"Host": f"127.0.0.1:{self.port}"}
        if data is not None:
            h["Content-Type"] = "image/png"
            h["Content-Length"] = str(len(data))
        h.update(headers or {})
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=60)
        try:
            c.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
            for k, v in h.items():
                c.putheader(k, v)
            c.endheaders(data)
            r = c.getresponse()
            payload = r.read()
            if r.getheader("Content-Type", "").startswith("application/json"):
                payload = json.loads(payload)
            return r.status, payload, r
        finally:
            c.close()

    def row(self, doc_id):
        return next(d for d in self.request("GET", "/documents")[1]["documents"] if d["id"] == doc_id)

    def close(self):
        try:
            SV.close_all(self.server, None)
        finally:
            P.SPARES.clear()


@pytest.fixture
def serve(tmp_path):
    made = []

    def make(**kw):
        made.append(_Server(tmp_path, **kw))
        return made[-1]
    try:
        yield make
    finally:
        for s in made:
            s.close()


def _tree(path):
    return sorted(os.path.join(d, n) for d, ds, fs in os.walk(path) for n in ds + fs)


def test_a_posted_picture_is_listed_served_and_kept_outside_the_document_folder(serve):
    s = serve()
    doc_id, folder = s.bracket()
    before = _tree(folder)
    with open(os.path.join(folder, "document.json"), "rb") as fh:
        manifest = fh.read()
    assert s.row(doc_id)["thumbnail"] is None
    assert s.request("GET", f"/documents/{doc_id}/thumbnail")[0] == 404

    picture = png(320, 200)
    status, reply, _ = s.request("POST", f"/documents/{doc_id}/thumbnail", picture)      # the Document is not open
    assert status == 200 and isinstance(reply["thumbnail"], int)
    assert s.row(doc_id)["thumbnail"] == reply["thumbnail"]

    status, body, r = s.request("GET", f"/documents/{doc_id}/thumbnail?v={reply['thumbnail']}")
    assert status == 200 and body == picture
    assert r.getheader("Content-Type") == "image/png" and r.getheader("X-Content-Type-Options") == "nosniff"
    assert "immutable" in r.getheader("Cache-Control")
    assert s.request("GET", f"/documents/{doc_id}/thumbnail")[2].getheader("Cache-Control") == "no-store"

    assert _tree(folder) == before                               # nothing was put in the Document folder
    with open(os.path.join(folder, "document.json"), "rb") as fh:
        assert fh.read() == manifest
    assert os.listdir(os.path.join(s.data, T.DIR)) == [os.path.basename(T.path(s.data, doc_id))]

    newer = png(64, 40)
    assert s.request("POST", f"/documents/{doc_id}/thumbnail", newer)[0] == 200          # the next one replaces it
    assert s.request("GET", f"/documents/{doc_id}/thumbnail")[1] == newer
    assert len(os.listdir(os.path.join(s.data, T.DIR))) == 1


def test_the_picture_is_still_there_for_a_new_server_over_the_same_data_folder(serve):
    s = serve()
    doc_id, _ = s.bracket()
    picture = png()
    stamp = s.request("POST", f"/documents/{doc_id}/thumbnail", picture)[1]["thumbnail"]
    s.close()
    again = serve()
    assert again.row(doc_id)["thumbnail"] == stamp
    assert again.request("GET", f"/documents/{doc_id}/thumbnail")[1] == picture


def test_what_is_not_a_small_png_of_a_known_document_is_refused_and_nothing_is_kept(serve, tmp_path):
    s = serve()
    doc_id, _ = s.bracket()
    path = f"/documents/{doc_id}/thumbnail"
    good = png()
    assert s.request("POST", path, b"<svg xmlns='http://www.w3.org/2000/svg'/>")[0] == 415
    assert s.request("POST", path, b"\xff\xd8\xff\xe0" + b"\x00" * 64)[0] == 415           # a JPEG
    assert s.request("POST", path, good[:20])[0] == 415
    assert s.request("POST", path, png(T.MAX_SIDE + 1, 1))[0] == 415
    assert s.request("POST", path, good, {"Content-Type": "application/octet-stream"})[0] == 415
    assert s.request("POST", path, png(pad=T.MAX_BYTES))[0] == 413
    # the size is refused from the Content-Length, before a byte of the body is read
    assert s.request("POST", path, None, {"Content-Type": "image/png", "Content-Length": str(T.MAX_BYTES + 1)})[0] == 413
    assert s.request("POST", path, None, {"Content-Type": "image/png"})[0] == 411
    assert s.request("POST", path, good, {"Host": "evil.example"})[0] == 421
    assert s.request("POST", path, good, {"Origin": "https://evil.example"})[0] == 403
    assert s.request("GET", path, headers={"Host": "evil.example"})[0] == 421
    assert s.request("GET", path, headers={"Origin": "https://evil.example"})[0] == 403
    assert s.request("PUT", path, good)[0] == 405 and s.request("DELETE", path)[0] == 405
    # an id the server does not have, and ids that try to leave the folder
    for bad in ("nobody-has-this-id", "..", "%2e%2e", "..%2f..%2fdocuments", "a/../b", "a%00b"):
        assert s.request("POST", f"/documents/{bad}/thumbnail", good)[0] == 404, bad
        assert s.request("GET", f"/documents/{bad}/thumbnail")[0] == 404, bad
    assert not os.path.exists(os.path.join(s.data, T.DIR))
    assert s.row(doc_id)["thumbnail"] is None
    assert sorted(os.listdir(tmp_path)) == ["Documents", "data"]


def test_a_server_with_no_data_folder_keeps_no_pictures(serve):
    s = serve(data=False)
    doc_id, _ = s.bracket()
    assert s.request("POST", f"/documents/{doc_id}/thumbnail", png())[0] == 409
    assert s.request("GET", f"/documents/{doc_id}/thumbnail")[0] == 404
    assert s.row(doc_id)["thumbnail"] is None
