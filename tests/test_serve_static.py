"""Serve hosts the built Browser client at / (I1.4): its files come from a table, never from the request path."""
from __future__ import annotations

import gzip
import os

import pytest
from test_serve import Served

from freeshape import serve as SV
from freeshape.engine import process as P

INDEX = b"<!doctype html><title>client</title><script type=module src=/assets/app-1a2b.js></script>"
JS = b"console.log('app');"


@pytest.fixture
def client_dir(tmp_path, monkeypatch):
    """A client folder path that is not built yet; the server under test is told to use it."""
    d = tmp_path / "app"
    monkeypatch.setattr(SV, "_CLIENT_DIR", d)
    return d


def _build(d):
    (d / "assets").mkdir(parents=True)
    (d / "index.html").write_bytes(INDEX)
    (d / "assets" / "app-1a2b.js").write_bytes(JS)
    (d / "assets" / "app-1a2b.css").write_bytes(b"body{}")
    (d / "secret.bin").write_bytes(b"x")                       # an unknown type is never served


def _served(tmp_path, monkeypatch):
    monkeypatch.setenv("FREESHAPE_PLUGIN_DIR", str(tmp_path / "plugins"))
    P.SPARES.clear()
    return Served(str(tmp_path / "Doc"))


def test_root_returns_the_built_index(client_dir, tmp_path, monkeypatch):
    _build(client_dir)
    s = _served(tmp_path, monkeypatch)
    try:
        status, h, body = s.request("GET", "/")
        assert status == 200 and body == INDEX and h["Content-Type"].startswith("text/html")
        assert "script-src 'self'" in h["Content-Security-Policy"]
        status, h, body = s.request("GET", "/assets/app-1a2b.js")
        assert status == 200 and body == JS and h["Content-Type"].startswith("text/javascript")
        assert s.request("GET", "/assets/app-1a2b.css")[1]["Content-Type"].startswith("text/css")
        assert s.request("GET", "/viewer")[0] == 404            # the old viewer page is gone
    finally:
        s.close()


def test_root_says_the_client_is_not_built(client_dir, tmp_path, monkeypatch):
    s = _served(tmp_path, monkeypatch)
    try:
        status, h, body = s.request("GET", "/")
        assert status == 200 and h["Content-Type"].startswith("text/plain")
        assert b"npm --prefix web run build" in body
        client_dir.mkdir()                                      # a folder without index.html is not built either
        (client_dir / "a.js").write_bytes(JS)
        assert b"npm --prefix web run build" in s.request("GET", "/")[2]
        assert s.request("GET", "/a.js")[0] == 404
    finally:
        s.close()


def test_only_listed_files_are_served_and_no_path_reaches_the_disk(client_dir, tmp_path, monkeypatch):
    _build(client_dir)
    (tmp_path / "outside.js").write_bytes(b"outside")
    (client_dir / "linked.js").symlink_to(tmp_path / "outside.js")
    (client_dir / ".hidden.js").write_bytes(b"h")
    s = _served(tmp_path, monkeypatch)
    try:
        for path in ("/assets/", "/assets", "/assets/nope.js", "/assets/../index.html", "/assets/%2e%2e/index.html",
                     "/%2e%2e/outside.js", "/../outside.js", "/assets/app-1a2b.js/", "/assets//app-1a2b.js",
                     "/assets%2fapp-1a2b.js", "/assets/app-1a2b%2ejs", "/index.html", "/secret.bin", "/linked.js",
                     "/.hidden.js", "/assets\\app-1a2b.js", "/assets/app-1a2b.js%00", "/tabs/x/mesh.json",
                     "//assets/app-1a2b.js", "/static/viewer.html"):
            status, _h, body = s.request("GET", path)
            assert status == 404, (path, status)
            assert path.encode() not in body
        assert s.request("GET", "/assets/app-1a2b.js?v=1")[0] == 200
        assert s.request("POST", "/assets/app-1a2b.js", {})[0] == 405
        assert s.request("POST", "/", {})[0] == 405
    finally:
        s.close()


def test_the_client_listing_is_a_table_of_plain_names(client_dir):
    _build(client_dir)
    assert sorted(SV._client_files()) == ["/", "/assets/app-1a2b.css", "/assets/app-1a2b.js"]
    assert os.path.basename(str(SV._CLIENT_DIR)) == "app"


def test_manifest_and_icons_are_served_with_their_types_and_the_csp_allows_them(client_dir, tmp_path, monkeypatch):
    _build(client_dir)
    (client_dir / "manifest.webmanifest").write_bytes(b'{"name": "FreeShape"}')
    (client_dir / "icon-192.png").write_bytes(b"\x89PNG\r\n\x1a\n")
    s = _served(tmp_path, monkeypatch)
    try:
        status, h, body = s.request("GET", "/manifest.webmanifest")
        assert status == 200 and body == b'{"name": "FreeShape"}'
        assert h["Content-Type"] == "application/manifest+json"
        status, h, _body = s.request("GET", "/icon-192.png")
        assert status == 200 and h["Content-Type"] == "image/png"
        csp = s.request("GET", "/")[1]["Content-Security-Policy"]
        assert "manifest-src 'self'" in csp and "img-src 'self'" in csp
        assert "default-src 'none'" in csp and "connect-src 'self'" in csp and "frame-ancestors 'none'" in csp
        assert s.request("GET", "/manifest.json")[0] == 404         # a path not in the table is still 404
        assert s.request("GET", "/icon-512.png")[0] == 404
    finally:
        s.close()


# =========================================================================== F42: caching and compression

BIG_JS = b"export const answer = 42; // " + b"padding " * 400


def _build_hashed(d):
    (d / "assets").mkdir(parents=True)
    (d / "index.html").write_bytes(INDEX + b"<!-- " + b"x" * 2000 + b" -->")
    (d / "assets" / "index-Cf_qTITb.js").write_bytes(BIG_JS)
    (d / "assets" / "index-DjQR_lRD.css").write_bytes(b"body{}")
    (d / "assets" / "plain.js").write_bytes(BIG_JS)
    (d / "index-Cf_qTITb.js").write_bytes(BIG_JS)              # a hashed name outside assets/
    (d / "icon-192.png").write_bytes(b"\x89PNG\r\n\x1a\n" + bytes(3000))


def test_only_hashed_asset_files_may_be_kept_by_the_browser(client_dir, tmp_path, monkeypatch):
    _build_hashed(client_dir)
    s = _served(tmp_path, monkeypatch)
    try:
        for path in ("/assets/index-Cf_qTITb.js", "/assets/index-DjQR_lRD.css"):
            status, h, _body = s.request("GET", path)
            assert status == 200 and h["Cache-Control"] == "private, max-age=31536000, immutable", path
        for path in ("/", "/assets/plain.js", "/index-Cf_qTITb.js", "/icon-192.png", "/health", "/tabs"):
            status, h, _body = s.request("GET", path)
            assert status == 200 and h["Cache-Control"] == "no-store", path
    finally:
        s.close()


def test_text_files_of_the_client_are_gzipped_only_for_a_request_that_accepts_gzip(client_dir, tmp_path, monkeypatch):
    _build_hashed(client_dir)
    s = _served(tmp_path, monkeypatch)
    try:
        status, h, body = s.request("GET", "/assets/index-Cf_qTITb.js")
        assert status == 200 and body == BIG_JS and "Content-Encoding" not in h and h["Vary"] == "Accept-Encoding"
        for accept in ("gzip", "br, gzip;q=0.8, deflate", "GZIP"):
            status, h, body = s.request("GET", "/assets/index-Cf_qTITb.js", headers={"Accept-Encoding": accept})
            assert status == 200 and h["Content-Encoding"] == "gzip" and h["Vary"] == "Accept-Encoding", accept
            assert int(h["Content-Length"]) == len(body) < len(BIG_JS) and gzip.decompress(body) == BIG_JS
            assert h["Content-Type"].startswith("text/javascript") and "immutable" in h["Cache-Control"]
        for accept in ("identity", "br", "gzip;q=0", "*", ""):
            status, h, body = s.request("GET", "/assets/index-Cf_qTITb.js", headers={"Accept-Encoding": accept})
            assert status == 200 and body == BIG_JS and "Content-Encoding" not in h, accept
        status, h, body = s.request("GET", "/", headers={"Accept-Encoding": "gzip"})
        assert h["Content-Encoding"] == "gzip" and gzip.decompress(body).startswith(INDEX)
        assert h["Cache-Control"] == "no-store"
        status, h, body = s.request("GET", "/assets/index-DjQR_lRD.css", headers={"Accept-Encoding": "gzip"})
        assert body == b"body{}" and "Content-Encoding" not in h              # too small to be worth it
        status, h, body = s.request("GET", "/icon-192.png", headers={"Accept-Encoding": "gzip"})
        assert "Content-Encoding" not in h and "Vary" not in h and len(body) == 3008   # an image is sent as it is
        status, h, _body = s.request("GET", "/health", headers={"Accept-Encoding": "gzip"})
        assert status == 200 and "Content-Encoding" not in h and "Vary" not in h
    finally:
        s.close()


def test_a_rebuilt_client_file_is_compressed_again(client_dir, tmp_path, monkeypatch):
    _build_hashed(client_dir)
    s = _served(tmp_path, monkeypatch)
    try:
        accept = {"Accept-Encoding": "gzip"}
        assert gzip.decompress(s.request("GET", "/assets/plain.js", headers=accept)[2]) == BIG_JS
        assert len(s.server._gzip_cache) == 1
        newer = BIG_JS.replace(b"42", b"43")
        (client_dir / "assets" / "plain.js").write_bytes(newer)
        assert gzip.decompress(s.request("GET", "/assets/plain.js", headers=accept)[2]) == newer
        assert gzip.decompress(s.request("GET", "/assets/plain.js", headers=accept)[2]) == newer
        assert len(s.server._gzip_cache) == 1
    finally:
        s.close()


def test_outputs_are_gzipped_for_a_request_that_accepts_gzip_and_decode_to_the_same_bytes(client_dir, tmp_path,
                                                                                         monkeypatch):
    s = _served(tmp_path, monkeypatch)
    try:
        path = f"/tabs/{s.ids['a']}/outputs"
        status, h, plain = s.request("GET", path)
        assert status == 200 and "Content-Encoding" not in h and h["Vary"] == "Accept-Encoding"
        status, h, body = s.request("GET", path, headers={"Accept-Encoding": "gzip, deflate, br"})
        assert status == 200 and h["Content-Encoding"] == "gzip" and h["Content-Type"] == "application/octet-stream"
        assert h["Cache-Control"] == "no-store" and len(body) < len(plain) and gzip.decompress(body) == plain
        assert s.server._gzip_cache == {}                                      # outputs are never kept
    finally:
        s.close()


def test_accepts_gzip_reads_the_header():
    assert SV.accepts_gzip("gzip") and SV.accepts_gzip("deflate, gzip") and SV.accepts_gzip("gzip; q=0.5")
    assert SV.accepts_gzip("br;q=1.0, GZip;q=0.001")
    for value in (None, "", "identity", "br", "*", "gzip;q=0", "gzip;q=0.0", "gzip;q=x", "xgzip", "gzip2"):
        assert not SV.accepts_gzip(value), value
