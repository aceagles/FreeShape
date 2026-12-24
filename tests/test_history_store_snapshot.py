"""history.store_snapshot (freeshape/history.py, I5.1): the snapshot of any DocumentStore, and of a hosted
Microversion's tab map, as document_snapshot reads an open folder."""
import functools
import json
import os
import shutil
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from freeshape import history as H  # noqa: E402
from freeshape.doc_folder import FolderDocument  # noqa: E402
from freeshape.docstore import FolderStore  # noqa: E402
from freeshape.hosted import db  # noqa: E402
from freeshape.hosted.store_pg import PostgresStore  # noqa: E402
from test_hosted_store_pg import new_document, object_blobs  # noqa: E402

BRACKET = os.path.join(os.path.dirname(__file__), "..", "examples", "documents", "bracket")


def _copy_bracket(tmp_path):
    folder = str(tmp_path / "bracket")
    shutil.copytree(BRACKET, folder, ignore=shutil.ignore_patterns(".git"))
    return folder


def head_row(pg_dsn, document):
    """(tabs, manifest_hash) of the Workspace head Microversion."""
    with db.connect(pg_dsn) as conn:
        tabs, manifest = conn.execute("SELECT m.tabs, m.manifest_hash FROM workspace w JOIN microversion m "
                                      "ON m.id = w.head WHERE w.document = %s", (document,)).fetchone()
    return dict(tabs), manifest


def _first_extrude_with_depth(snap):
    for t in snap["tabs"]:
        for f in (t["snap"] or {"features": []})["features"]:
            if isinstance(f.get("params", {}).get("depth"), (int, float)):
                return t["id"], f
    raise AssertionError("no feature with a numeric depth")


def test_store_snapshot_of_a_folder_equals_document_snapshot(tmp_path):
    folder = _copy_bracket(tmp_path)
    doc = FolderDocument.open(folder)
    assert H.store_snapshot(FolderStore(folder)) == H.document_snapshot(doc)
    assert H.document_snapshot(doc)["tabs"]


def test_hosted_microversions_compare_a_depth_edit(tmp_path, pg_dsn, s3_endpoint):
    folder = _copy_bracket(tmp_path)
    src = FolderStore(folder)
    document, person = new_document(pg_dsn)
    store = PostgresStore(functools.partial(db.connect, pg_dsn), object_blobs(s3_endpoint), document)
    try:
        doc = FolderDocument.open(folder)
        store.write_manifest(src.read_manifest())
        for t in doc.tabs:
            src.place_tab(t.id, t.file)
            store.place_tab(t.id, t.file)
            store.write_tab(t.id, src.read_tab(t.id))
        store.commit([{"op": "import"}], person, "import", 1)

        def tab_map():
            return head_row(pg_dsn, document)[0]
        before_tabs = tab_map()

        tab_id, feat = _first_extrude_with_depth(H.document_snapshot(doc))
        old_depth = feat["params"]["depth"]
        data = json.loads(src.read_tab(tab_id))
        for f in data["features"]:
            if f["id"] == feat["id"]:
                f["params"]["depth"] = old_depth + 5
        store.write_tab(tab_id, json.dumps(data).encode())
        store.commit([{"op": "depth"}], person, "depth", 1)
        after_tabs = tab_map()
        assert before_tabs[tab_id] != after_tabs[tab_id]

        res = H.compare_documents(H.store_snapshot(store, before_tabs), H.store_snapshot(store, after_tabs))
        row = next(r for r in res["tabs"] if r["id"] == tab_id)
        assert row["status"] == "changed"
        lines = [ln for c in row["features"] for ln in c["lines"]]
        assert any(ln.startswith("Depth:") for ln in lines), lines
        assert H.store_snapshot(store) == H.store_snapshot(store, after_tabs)
    finally:
        store.close()


def test_hosted_microversions_compare_an_added_tab(tmp_path, pg_dsn, s3_endpoint):
    folder = _copy_bracket(tmp_path)
    src = FolderStore(folder)
    document, person = new_document(pg_dsn)
    store = PostgresStore(functools.partial(db.connect, pg_dsn), object_blobs(s3_endpoint), document)
    try:
        manifest = json.loads(src.read_manifest())
        extra = manifest["tabs"].pop()                      # the first Microversion lacks this tab
        store.write_manifest(json.dumps(manifest).encode())
        for entry in manifest["tabs"]:
            src.place_tab(entry["id"], entry["file"])
            store.place_tab(entry["id"], entry["file"])
            store.write_tab(entry["id"], src.read_tab(entry["id"]))
        store.commit([{"op": "import"}], person, "import", 1)
        first = head_row(pg_dsn, document)

        src.place_tab(extra["id"], extra["file"])
        store.place_tab(extra["id"], extra["file"])
        store.write_tab(extra["id"], src.read_tab(extra["id"]))
        store.write_manifest(src.read_manifest())
        store.commit([{"op": "add tab"}], person, "add tab", 1)
        second = head_row(pg_dsn, document)
        assert first[1] != second[1] and extra["id"] in second[0] and extra["id"] not in first[0]

        res = H.compare_documents(H.store_snapshot(store, *first), H.store_snapshot(store, *second))
        assert {r["id"]: r["status"] for r in res["tabs"]}[extra["id"]] == "added"
        assert extra["id"] not in [t["id"] for t in H.store_snapshot(store, *first)["tabs"]]
    finally:
        store.close()
