"""I6.5: POST /documents/archive?name=<file> in hosted mode unpacks the .fsdoc into a temporary folder under the data
dir, imports it as a new Document owned by the uploader and deletes the folder; a refused archive answers 422 and
leaves no Document row and no folder. Runs `serve --hosted` on the fixtures of test_serve_hosted."""
import http.client
import io
import json
import os
import uuid
import zipfile

from freeshape.engine import wire
from freeshape.hosted import db
from test_serve_hosted import hosted  # noqa: F401  (hosted is a fixture)

B = {"X-Dev-Person": "b@example.test"}


def _upload(h, data, name="Uploaded.fsdoc", headers=None):
    c = http.client.HTTPConnection("127.0.0.1", h.port, timeout=120)
    try:
        c.request("POST", f"/documents/archive?name={name}", body=data,
                  headers={**(headers or {}), "Content-Type": "application/octet-stream"})
        r = c.getresponse()
        return r.status, r.read()
    finally:
        c.close()


def _hashes(h, doc, headers=None):
    status, body = h.request("GET", f"/documents/{doc}/tabs/T1/outputs", headers)
    assert status == 200, body
    return {p.id: p.hash for p in wire.from_wire(body).parts}


def _rows(h):
    with db.connect(h.dsn) as conn:
        return conn.execute("SELECT count(*) FROM document").fetchone()[0]


def _leftovers(h):
    return [n for n in os.listdir(h.data) if n.startswith("fsdoc-upload-")] if os.path.isdir(h.data) else []


def test_b_uploads_the_bracket_archive_and_owns_the_new_document(hosted):
    hosted.grant("b@example.test", "view")
    hosted.start()
    status, archive = hosted.request("GET", f"/documents/{hosted.document}/archive")
    assert status == 200
    status, body = _upload(hosted, archive, headers=B)
    assert status == 201, body
    made = json.loads(body)
    assert made["name"] == "Bracket" and uuid.UUID(made["id"]) != hosted.document
    assert made["report"]["document_id"] == made["id"] and made["report"]["workspaces"]
    with db.connect(hosted.dsn) as conn:
        owner = conn.execute("SELECT p.email FROM document d JOIN person p ON p.id = d.owner WHERE d.id = %s",
                             (uuid.UUID(made["id"]),)).fetchone()[0]
    assert owner == "b@example.test"
    # A (the owner of the original, no grant on the copy) cannot see it
    assert made["id"] not in {d["id"] for d in json.loads(hosted.request("GET", "/documents")[1])["documents"]}
    assert hosted.request("POST", f"/documents/{made['id']}/open")[0] == 404
    assert made["id"] in {d["id"] for d in json.loads(hosted.request("GET", "/documents", B)[1])["documents"]}
    assert hosted.request("POST", f"/documents/{made['id']}/open", B)[0] == 200
    assert hosted.request("POST", f"/documents/{hosted.document}/open")[0] == 200
    assert _hashes(hosted, made["id"], B) == _hashes(hosted, str(hosted.document))
    assert _leftovers(hosted) == []


def test_a_corrupt_archive_gets_422_and_leaves_no_folder_or_document(hosted):
    hosted.start()
    before = _rows(hosted)
    status, body = _upload(hosted, b"this is not a zip file")
    assert status == 422 and "error" in json.loads(body), body
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:                       # a zip that is not a Document archive
        z.writestr("hello.txt", "hi")
    status, body = _upload(hosted, buf.getvalue())
    assert status == 422, body
    assert _rows(hosted) == before and _leftovers(hosted) == []
