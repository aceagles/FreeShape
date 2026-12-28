"""I4.1: chunked, resumable uploads under `serve --hosted`: chunks wait under the object store's uploads/ prefix, the
joined file becomes a blob of the Document (a Document-level blob_ref row), access is edit, and an abandoned upload
is swept. Runs serve in dev identity mode on the Hosted fixture of test_serve_hosted."""
import hashlib
import http.client
import json
import time

from freeshape import uploads as U
from freeshape.hosted import db
from freeshape.hosted.blobs import ObjectBlobStore, ObjectStaging
from test_serve_hosted import hosted  # noqa: F401  (hosted is a fixture)

OCTET = "application/octet-stream"
STEP_HEAD = b"ISO-10303-21;\nHEADER;\nENDSEC;\n"
VIEWER = "viewer@example.test"


def _file(size, seed=3):
    pad = hashlib.sha256(bytes([seed])).digest() * 2048
    return STEP_HEAD + (pad * (size // len(pad) + 1))[:size - len(STEP_HEAD)]


def _call(h, method, path, data=None, ctype=None, who=None, length=None):
    c = http.client.HTTPConnection("127.0.0.1", h.port, timeout=120)
    try:
        c.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
        c.putheader("Host", f"127.0.0.1:{h.port}")
        if who:
            c.putheader("X-Dev-Person", who)
        if ctype:
            c.putheader("Content-Type", ctype)
        if data is not None or length is not None:
            c.putheader("Content-Length", str(len(data) if length is None else length))
        c.endheaders(data if length is None else None)
        r = c.getresponse()
        raw = r.read()
        return r.status, (json.loads(raw) if raw and r.getheader("Content-Type", "").startswith("application/json")
                          else raw)
    finally:
        c.close()


def _open(h):
    doc = str(h.document)
    assert h.request("POST", f"/documents/{doc}/open")[0] == 200
    return doc


def _start(h, doc, size, who=None, expect=200, name="big.step"):
    status, out = _call(h, "POST", f"/documents/{doc}/uploads", json.dumps({"name": name, "size": size}).encode(),
                        "application/json", who)
    assert status == expect, (status, out)
    return out


def _staging(h):
    s3 = h.s3
    return ObjectStaging(s3.url, s3.bucket, s3.access_key, s3.secret_key)


def test_a_70_mb_file_goes_up_in_3_chunks_out_of_order_with_a_repeat_and_the_blob_is_the_files(hosted):
    hosted.start()
    doc = _open(hosted)
    data = _file(70 * 10 ** 6)
    out = _start(hosted, doc, len(data))
    up, cb = out["upload"], out["chunk_bytes"]
    assert cb == 32 * 2 ** 20
    chunks = [data[i:i + cb] for i in range(0, len(data), cb)]
    assert len(chunks) == 3
    path = f"/documents/{doc}/uploads/{up}"

    def put(n):
        status, body = _call(hosted, "PUT", f"{path}/{n}", chunks[n], OCTET)
        assert status == 200, (n, body)
    put(2)
    put(0)
    put(0)                                                                 # the same chunk again is accepted
    assert _call(hosted, "GET", path) == (200, {"received": [0, 2], "size": len(data), "chunk_bytes": cb})
    status, body = _call(hosted, "POST", f"{path}/complete", b"{}", "application/json")
    assert status == 409 and "chunk 1" in body["error"], body
    put(1)
    put(1)
    status, body = _call(hosted, "POST", f"{path}/complete", b"{}", "application/json")
    assert status == 200, body
    key = body["blob"]
    assert key == hashlib.sha256(data).hexdigest()
    s3 = hosted.s3
    assert ObjectBlobStore(s3.url, s3.bucket, s3.access_key, s3.secret_key).get(key, max_bytes=len(data)) == data
    with db.connect(hosted.dsn) as conn:
        refs = conn.execute("SELECT tab FROM blob_ref WHERE document = %s AND key = %s", (hosted.document, key)).fetchall()
    assert refs == [("",)]                                                 # a Document-level blob
    assert _staging(hosted).uploads() == []                                # the chunks are gone
    assert _call(hosted, "GET", path)[0] == 404


def test_a_person_with_view_right_only_is_refused_and_a_third_open_upload_is_refused(hosted):
    hosted.start()
    doc = _open(hosted)
    hosted.grant(VIEWER, "view")
    before = _staging(hosted).uploads()
    status, out = _call(hosted, "POST", f"/documents/{doc}/uploads", b'{"name": "a.step", "size": 10}',
                        "application/json", VIEWER)
    assert status == 403 and "may not edit" in out["error"], out
    up = _start(hosted, doc, 10)["upload"]
    assert _call(hosted, "GET", f"/documents/{doc}/uploads/{up}", who=VIEWER)[0] == 403
    assert _call(hosted, "PUT", f"/documents/{doc}/uploads/{up}/0", b"x" * 10, OCTET, VIEWER)[0] == 403
    assert _call(hosted, "DELETE", f"/documents/{doc}/uploads/{up}", who=VIEWER)[0] == 403
    assert _staging(hosted).uploads() == [(doc, up)] and before == []
    hosted.grant("editor@example.test", "edit")
    other = _start(hosted, doc, 10, who="editor@example.test")["upload"]    # another person's own count
    assert _call(hosted, "GET", f"/documents/{doc}/uploads/{up}", who="editor@example.test")[0] == 404   # not theirs
    _start(hosted, doc, 10)
    status, out = _call(hosted, "POST", f"/documents/{doc}/uploads", b'{"name": "c.step", "size": 10}',
                        "application/json")
    assert status == 409 and "already have 2 uploads open" in out["error"], out
    assert _call(hosted, "DELETE", f"/documents/{doc}/uploads/{up}")[0] == 200
    _start(hosted, doc, 10)
    assert other


def test_3_gib_is_refused_before_any_body_and_a_file_with_other_bytes_is_refused_at_complete(hosted):
    hosted.start()
    doc = _open(hosted)
    status, out = _call(hosted, "POST", f"/documents/{doc}/uploads",
                        json.dumps({"name": "huge.step", "size": 3 * 2 ** 30}).encode(), "application/json")
    assert status == 413 and out["error"] == "the file is 3072 MiB; the most that can be imported is 2048 MiB", out
    assert _staging(hosted).uploads() == []
    up = _start(hosted, doc, 4000)["upload"]
    status, out = _call(hosted, "PUT", f"/documents/{doc}/uploads/{up}/0", None, OCTET,
                        length=32 * 2 ** 20 + 1)                           # headers only: refused unread
    assert status == 413, out
    data = b"PK\x03\x04" + b"z" * 3996
    assert _call(hosted, "PUT", f"/documents/{doc}/uploads/{up}/0", data, OCTET)[0] == 200
    assert _staging(hosted).files(doc, up)
    status, out = _call(hosted, "POST", f"/documents/{doc}/uploads/{up}/complete", b"{}", "application/json")
    assert status == 415 and "STEP" in out["error"], out
    assert _staging(hosted).uploads() == [] and _staging(hosted).files(doc, up) == {}
    with db.connect(hosted.dsn) as conn:
        assert conn.execute("SELECT count(*) FROM blob_ref WHERE key = %s",
                            (hashlib.sha256(data).hexdigest(),)).fetchone()[0] == 0


def test_the_object_staging_sweep_removes_an_upload_untouched_for_24_hours(hosted):
    s = _staging(hosted)
    rules = U.Uploads(s)
    up = rules.start("doc1", "ann", "a.step", 10)["upload"]
    rules.put("doc1", up, "ann", 0, STEP_HEAD[:10])
    assert s.uploads() == [("doc1", up)]
    assert rules.sweep() == 0
    assert rules.sweep(now=time.time() + 23 * 3600) == 0
    assert rules.sweep(now=time.time() + 25 * 3600) == 1
    assert s.uploads() == [] and s.files("doc1", up) == {}


def test_the_display_store_never_sees_a_chunk(hosted):
    s = _staging(hosted)
    rules = U.Uploads(s)
    up = rules.start("doc1", "ann", "a.step", 10)["upload"]
    rules.put("doc1", up, "ann", 0, STEP_HEAD[:10])
    s3 = hosted.s3
    blobs = ObjectBlobStore(s3.url, s3.bucket, s3.access_key, s3.secret_key, prefix="display/")
    assert blobs.list() == []
    rules.drop("doc1", up, "ann")
