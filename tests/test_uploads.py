"""I4.1: chunked, resumable uploads (freeshape/uploads.py and the /documents/<id>/uploads routes), folder mode.

The rules (chunk lengths, who owns an upload, expiry) are tested on `Uploads` over a folder; the routes on a served
Documents root. A real 32 MiB chunk size is used by one test (a 70 MB file as 3 chunks); the others shrink it."""
import hashlib
import http.client
import json
import os
import threading
import time

import pytest

from freeshape import blobstore
from freeshape import doc_registry as R
from freeshape import serve as SV
from freeshape import uploads as U
from test_serve_import import OCTET, _open, root  # noqa: F401  (root is a fixture)

STEP_HEAD = b"ISO-10303-21;\nHEADER;\nENDSEC;\n"


def _file(size, seed=7):
    """`size` bytes of a STEP-looking file: the STEP magic, then padding that is not the same everywhere."""
    pad = hashlib.sha256(bytes([seed])).digest() * 2048                 # 64 KiB
    body = (pad * (size // len(pad) + 1))[:size - len(STEP_HEAD)]
    return STEP_HEAD + body


def _call(r, method, path, data=None, ctype=None, length=None):
    c = http.client.HTTPConnection("127.0.0.1", r.port, timeout=120)
    try:
        c.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
        c.putheader("Host", f"127.0.0.1:{r.port}")
        c.putheader("X-Client-Id", "client-aaaa1111")
        if ctype:
            c.putheader("Content-Type", ctype)
        if data is not None or length is not None:
            c.putheader("Content-Length", str(len(data) if length is None else length))
        c.endheaders(data if length is None else None)
        resp = c.getresponse()
        raw = resp.read()
        return resp.status, (json.loads(raw) if raw and resp.getheader("Content-Type", "").startswith("application/json")
                             else raw)
    finally:
        c.close()


def _start(r, doc, name="big.step", size=1000, expect=200):
    status, out = _call(r, "POST", f"/documents/{doc}/uploads", json.dumps({"name": name, "size": size}).encode(),
                        "application/json")
    assert status == expect, (status, out)
    return out


def _put(r, doc, up, n, data, expect=200):
    status, out = _call(r, "PUT", f"/documents/{doc}/uploads/{up}/{n}", data, OCTET)
    assert status == expect, (n, status, out)
    return out


def _complete(r, doc, up):
    return _call(r, "POST", f"/documents/{doc}/uploads/{up}/complete", b"{}", "application/json")


def _small(r, chunk=1000):
    r.server._uploads.chunk_bytes = chunk


def test_a_70_mb_file_goes_up_as_3_chunks_and_the_blob_hash_is_the_files(root):
    r, doc, folder = _open(root)
    data = _file(70 * 10 ** 6)
    out = _start(r, doc, size=len(data))
    assert out["chunk_bytes"] == 32 * 2 ** 20 == U.CHUNK_BYTES
    cb = out["chunk_bytes"]
    chunks = [data[i:i + cb] for i in range(0, len(data), cb)]
    assert [len(c) for c in chunks] == [cb, cb, len(data) - 2 * cb]
    for n, c in enumerate(chunks):
        _put(r, doc, out["upload"], n, c)
    status, done = _complete(r, doc, out["upload"])
    assert status == 200, done
    assert done["blob"] == hashlib.sha256(data).hexdigest()
    with open(os.path.join(folder, "blobs", done["blob"]), "rb") as fh:
        assert fh.read() == data
    assert _call(r, "GET", f"/documents/{doc}/uploads/{out['upload']}")[0] == 404      # the chunks are gone
    assert U.FolderStaging.uploads(r.server._uploads.staging) == []


def test_chunk_1_twice_and_chunks_out_of_order_end_in_the_same_blob(root):
    r, doc, _ = _open(root)
    _small(r)
    data = _file(2500)
    parts = [data[:1000], data[1000:2000], data[2000:]]
    blobs = []
    for order in ([0, 1, 2], [1, 1, 0, 2, 1], [2, 1, 0]):
        up = _start(r, doc, size=len(data))["upload"]
        for n in order:
            _put(r, doc, up, n, parts[n])
        status, done = _complete(r, doc, up)
        assert status == 200, done
        blobs.append(done["blob"])
    assert blobs == [hashlib.sha256(data).hexdigest()] * 3


def test_get_reports_the_chunks_held_and_complete_names_the_missing_one(root):
    r, doc, _ = _open(root)
    _small(r)
    data = _file(2500)
    up = _start(r, doc, size=len(data))["upload"]
    _put(r, doc, up, 0, data[:1000])
    _put(r, doc, up, 2, data[2000:])
    status, out = _call(r, "GET", f"/documents/{doc}/uploads/{up}")
    assert (status, out) == (200, {"received": [0, 2], "size": 2500, "chunk_bytes": 1000})
    status, out = _complete(r, doc, up)
    assert status == 409 and "chunk 1" in out["error"], out
    _put(r, doc, up, 1, data[1000:2000])                                  # the upload survived the refusal
    assert _complete(r, doc, up)[0] == 200


def test_a_chunk_of_the_wrong_length_or_number_is_refused(root):
    r, doc, _ = _open(root)
    _small(r)
    up = _start(r, doc, size=2500)["upload"]
    assert "must be 1000 bytes" in _call(r, "PUT", f"/documents/{doc}/uploads/{up}/0", b"x" * 999, OCTET)[1]["error"]
    assert "must be 500 bytes" in _call(r, "PUT", f"/documents/{doc}/uploads/{up}/2", b"x" * 1000, OCTET)[1]["error"]
    assert "out of range" in _call(r, "PUT", f"/documents/{doc}/uploads/{up}/3", b"x" * 500, OCTET)[1]["error"]
    assert _call(r, "PUT", f"/documents/{doc}/uploads/{up}/0", b"x" * 1000, "text/plain")[0] == 415
    assert _call(r, "PUT", f"/documents/{doc}/uploads/{'0' * 32}/0", b"x" * 1000, OCTET)[0] == 404


def test_a_chunk_over_the_chunk_size_is_refused_before_its_body_is_read(root):
    r, doc, _ = _open(root)
    up = _start(r, doc, size=100 * 2 ** 20)["upload"]
    status, out = _call(r, "PUT", f"/documents/{doc}/uploads/{up}/0", None, OCTET, length=U.CHUNK_BYTES + 1)
    assert status == 413, out                                             # no body was sent: the headers decided


def test_3_gib_is_refused_before_any_body_with_the_import_size_message(root):
    r, doc, _ = _open(root)
    status, out = _call(r, "POST", f"/documents/{doc}/uploads",
                        json.dumps({"name": "huge.step", "size": 3 * 2 ** 30}).encode(), "application/json")
    assert status == 413
    assert out["error"] == "the file is 3072 MiB; the most that can be imported is 2048 MiB", out
    assert blobstore.IMPORT_MAX_BYTES == 2 * 2 ** 30
    assert r.server._uploads.staging.uploads() == []
    for bad in ({"name": "x.step", "size": 0}, {"name": "x.step", "size": "9"}, {"name": "", "size": 5}, {"size": 5}):
        assert _call(r, "POST", f"/documents/{doc}/uploads", json.dumps(bad).encode(), "application/json")[0] == 400


def test_a_third_open_upload_is_refused_with_a_message_until_one_is_dropped(root):
    r, doc, _ = _open(root)
    first = _start(r, doc)["upload"]
    _start(r, doc)
    status, out = _call(r, "POST", f"/documents/{doc}/uploads", json.dumps({"name": "c.step", "size": 10}).encode(),
                        "application/json")
    assert status == 409 and "already have 2 uploads open" in out["error"], out
    assert _call(r, "DELETE", f"/documents/{doc}/uploads/{first}")[0] == 200
    assert _call(r, "GET", f"/documents/{doc}/uploads/{first}")[0] == 404
    _start(r, doc)


def test_a_file_that_starts_with_other_bytes_is_refused_at_complete_and_its_chunks_are_removed(root):
    r, doc, folder = _open(root)
    _small(r)
    data = b"PK\x03\x04" + b"z" * 1996
    up = _start(r, doc, size=len(data))["upload"]
    _put(r, doc, up, 0, data[:1000])
    _put(r, doc, up, 1, data[1000:])
    status, out = _complete(r, doc, up)
    assert status == 415 and "STEP" in out["error"], out
    assert _call(r, "GET", f"/documents/{doc}/uploads/{up}")[0] == 404
    assert r.server._uploads.staging.uploads() == []
    assert not os.path.exists(os.path.join(folder, "blobs", hashlib.sha256(data).hexdigest()))


def test_a_brep_file_is_accepted(root):
    r, doc, _ = _open(root)
    data = b"DBRep_DrawableShape\n" + b"0" * 100
    up = _start(r, doc, size=len(data))["upload"]
    _put(r, doc, up, 0, data)
    assert _complete(r, doc, up)[1]["blob"] == hashlib.sha256(data).hexdigest()


# --------------------------------------------------------------------------- the rules, without a server

def _rules(tmp_path, clock=time.time):
    return U.Uploads(U.FolderStaging(tmp_path / "staging"), clock=clock, chunk_bytes=10)


def test_an_upload_answers_only_to_the_person_who_started_it(tmp_path):
    u = _rules(tmp_path)
    up = u.start("doc1", "ann", "a.step", 25)["upload"]
    for call in (lambda: u.status("doc1", up, "bob"), lambda: u.put("doc1", up, "bob", 0, b"x" * 10),
                 lambda: u.join("doc1", up, "bob"), lambda: u.drop("doc1", up, "bob"),
                 lambda: u.status("doc2", up, "ann")):
        with pytest.raises(U.UploadError) as e:
            call()
        assert e.value.status == 404
    u.start("doc1", "bob", "b.step", 25)                                   # bob's two are his own, ann's one is hers
    u.start("doc1", "ann", "a2.step", 25)
    with pytest.raises(U.UploadError) as e:
        u.start("doc1", "ann", "a3.step", 25)
    assert e.value.status == 409
    u.start("doc2", "ann", "a.step", 25)                                   # the limit is per Document


def test_an_upload_untouched_for_24_hours_is_removed_by_the_next_sweep_and_a_fresh_one_stays(tmp_path):
    now = [1_000_000.0]
    u = _rules(tmp_path, clock=lambda: now[0])
    old, fresh = (u.start("d", "ann", "a.step", 25)["upload"], u.start("d", "bob", "b.step", 25)["upload"])
    u.put("d", old, "ann", 0, b"x" * 10)
    u.put("d", fresh, "bob", 0, b"x" * 10)
    t = time.time()
    for name, ts in (("old", t - 25 * 3600), ("fresh", t - 23 * 3600)):
        up = old if name == "old" else fresh
        for entry in os.scandir(tmp_path / "staging" / "d" / up):
            os.utime(entry.path, (ts, ts))
    assert u.sweep(now=t) == 1
    assert u.staging.uploads() == [("d", fresh)]
    u.put("d", fresh, "bob", 1, b"x" * 10)                                 # writing refreshes the upload
    assert u.sweep(now=t + 23 * 3600) == 0
    assert u.sweep(now=t + 49 * 3600) == 1
    assert u.staging.uploads() == []


def test_the_server_sweeps_abandoned_uploads_at_start(tmp_path):
    stale = tmp_path / "data" / "uploads" / "docx" / "deadbeef"
    stale.mkdir(parents=True)
    (stale / "meta").write_text("{}")
    old = time.time() - 30 * 3600
    os.utime(stale / "meta", (old, old))
    recent = tmp_path / "data" / "uploads" / "docx" / "cafe"
    recent.mkdir()
    (recent / "meta").write_text("{}")
    server = SV.make_server(None, 0, registry=R.DocRegistry(str(tmp_path / "data" / R.REGISTRY_NAME)),
                            root=str(tmp_path / "Documents"), data_dir=str(tmp_path / "data"))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        assert server.wait_started(30)
        deadline = time.time() + 20
        while stale.exists() and time.time() < deadline:
            time.sleep(0.1)
        assert not stale.exists() and recent.exists()
    finally:
        SV.close_all(server, None)


def test_the_test_split_cuts_an_upload_into_that_many_chunks_only_under_freeshape_test(tmp_path, monkeypatch):
    monkeypatch.setenv("FS_UPLOAD_SPLIT", "3")
    monkeypatch.delenv("FREESHAPE_TEST", raising=False)
    assert U.split_from_env() is None                       # inert in a real run
    monkeypatch.setenv("FREESHAPE_TEST", "1")
    assert U.split_from_env() == 3
    rules = U.Uploads(U.FolderStaging(str(tmp_path)), split=U.split_from_env())
    out = rules.start("d1", "p", "f.step", 1000)
    assert out["chunk_bytes"] == 334 and U.chunk_count(1000, 334) == 3
    assert rules.status("d1", out["upload"], "p")["chunk_bytes"] == 334
    monkeypatch.setenv("FS_UPLOAD_SPLIT", "x")
    assert U.split_from_env() is None
