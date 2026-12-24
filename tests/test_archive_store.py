"""I6.6: `doc_archive.pack_store` reads a Document through any DocumentStore. `pack(folder)` is
`pack_store(FolderStore(folder))` with the bytes it made before; a hosted Document made from the bracket packs to an
archive whose tab files are the bracket's."""
import functools
import hashlib
import io
import json
import os
import zipfile

import pytest

from freeshape import doc_archive as A
from freeshape import docstore as DS
from freeshape.hosted import db
from freeshape.hosted.store_pg import PostgresStore
from test_hosted_store_pg import new_document, object_blobs
from test_serve_hosted import hosted  # noqa: F401  (the fixture)
from test_serve_hosted_workspaces import add_workspace

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BRACKET = os.path.join(ROOT, "examples", "documents", "bracket")
# sha256 of pack(BRACKET) taken before pack_store existed (same on OCP 7.9 and 8.0)
BRACKET_ARCHIVE_SHA256 = "050ab068e092f33250802eb77c59d41a80ff0229c95ded5af4a932782f654035"


def _read(path):
    with open(path, "rb") as fh:
        return fh.read()


def _files(data):
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        return {n: z.read(n) for n in z.namelist()}


def test_pack_of_the_bracket_is_the_archive_made_before_pack_store():
    data = A.pack(BRACKET)
    assert hashlib.sha256(data).hexdigest() == BRACKET_ARCHIVE_SHA256


def test_pack_store_over_a_folder_store_equals_pack():
    assert A.pack_store(DS.FolderStore(BRACKET)) == A.pack(BRACKET)


def test_pack_store_over_a_memory_store_carries_manifest_and_tabs():
    store = DS.MemoryStore()
    store.write_manifest(_read(os.path.join(BRACKET, "document.json")))
    (tab,) = json.loads(store.read_manifest())["tabs"]
    store.write_tab(tab["id"], _read(os.path.join(BRACKET, tab["file"])))
    files = _files(A.pack_store(store))
    assert files["document.json"] == _read(os.path.join(BRACKET, "document.json"))
    assert files[tab["file"]] == _read(os.path.join(BRACKET, tab["file"]))
    assert ".gitattributes" not in files


def test_a_hosted_document_made_from_the_bracket_downloads_with_the_brackets_tab_files(pg_dsn, s3_endpoint):
    document, person = new_document(pg_dsn)
    store = PostgresStore(functools.partial(db.connect, pg_dsn), object_blobs(s3_endpoint), document, "main")
    try:
        manifest = _read(os.path.join(BRACKET, "document.json"))
        store.write_manifest(manifest)
        tabs = json.loads(manifest)["tabs"]
        assert tabs
        for t in tabs:
            store.place_tab(t["id"], t["file"])
            store.write_tab(t["id"], _read(os.path.join(BRACKET, t["file"])))
        store.commit([{"op": "import"}], person, "import the bracket", 1)
        hosted = _files(A.pack_store(store))
    finally:
        store.close()
    folder = _files(A.pack(BRACKET))
    assert hosted["document.json"] == folder["document.json"]
    for t in tabs:
        assert hosted[t["file"]] == folder[t["file"]] == _read(os.path.join(BRACKET, t["file"]))
    # the only entry a hosted Document lacks is the folder's .gitattributes
    assert set(folder) - set(hosted) == {".gitattributes"}
    assert set(hosted) - set(folder) == set()


def test_get_archive_of_a_hosted_document_has_the_brackets_tab_files(hosted):  # noqa: F811
    hosted.start()
    status, data = hosted.request("GET", f"/documents/{hosted.document}/archive")
    assert status == 200
    got, folder = _files(data), _files(A.pack(BRACKET))
    for t in json.loads(_read(os.path.join(BRACKET, "document.json")))["tabs"]:
        assert got[t["file"]] == folder[t["file"]] == _read(os.path.join(BRACKET, t["file"]))
    assert A.MARKER_NAME in got


def test_hosted_archive_needs_view_honours_workspace_and_has_no_save(hosted):  # noqa: F811
    hosted.start()
    path = f"/documents/{hosted.document}/archive"
    stranger = {"X-Dev-Person": "nobody@freeshape.invalid"}
    assert hosted.request("GET", path, stranger)[0] == 404
    hosted.grant("viewer@freeshape.invalid", "view")
    status, data = hosted.request("GET", path, {"X-Dev-Person": "viewer@freeshape.invalid"})
    assert status == 200 and A.MARKER_NAME in _files(data)
    assert hosted.request("GET", path + "?save=1", {"X-Dev-Person": "viewer@freeshape.invalid"})[0] == 403
    assert hosted.request("GET", path + "?save=1")[0] == 404          # the owner: there is no save in hosted mode
    assert hosted.request("GET", path + "?workspace=nope")[0] == 404
    add_workspace(hosted, "draft")
    assert hosted.request("GET", path + "?workspace=draft")[1] == hosted.request("GET", path)[1]
