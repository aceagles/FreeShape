"""Store-agnostic checks for the DocumentStore interface (ADR 0009, I1.4).

Each check is a function taking a `factory`: a callable that returns a new, empty store. A factory may also
carry `side_where()`, the folder to pass as `where` to the side-data calls (a store that keeps files writes side
data there; any other store ignores it); without it `where` is None.

`CHECKS` lists every check. `STORE_SPECIFIC` names the checks that hold for some stores only, with the store
kinds they apply to; the rest run for every store. Where the stores differ today, `DIFFERENCES` records how, and
tests/test_store_contract.py pins each difference so a change to either store shows up there.

Tab data is UTF-8 text because that is what a Document tab is (a FolderStore decodes it on write).
"""
from __future__ import annotations

import hashlib

import pytest

from freeshape import blobstore
from freeshape import kernel as K

MANIFEST = b'{"format": 1, "tabs": []}'
TAB = b'{"kind": "part", "n": 1}'
BAD_FILE_NAMES = ["", "/abs/x.fspart", "../x.fspart", "a/../../x.fspart", "a\\..\\x.fspart", "C:\\x.fspart", None]
BAD_SIDE_KEYS = ["", ".", "..", "a/b", "../x", "/abs", None]

DIFFERENCES = {
    "tab data before place_tab": "FolderStore refuses it (it has no file name for the tab); MemoryStore keys by id.",
    "list_tabs / has_tab of an unplaced id": "FolderStore never lists it; MemoryStore lists any id with data.",
    "missing manifest on read": "FolderStore raises FileNotFoundError; MemoryStore raises KernelError.",
    "tab data that is not UTF-8": "FolderStore raises UnicodeDecodeError on write; MemoryStore keeps the bytes.",
    "blobs of two tabs": "FolderStore shares one blobs/ folder between tabs in one directory; MemoryStore "
                         "keeps a separate set per tab id.",
    "write_tab into a nested file name": "FolderStore does not create the sub-folder (FileNotFoundError); "
                                         "MemoryStore keeps it.",
    "side data without `where`": "FolderStore needs a folder (TypeError without one); MemoryStore ignores it.",
    "side data is shared across calls": "FolderStore keeps it as files in `where`, so a second store over the "
                                        "same folder sees it; MemoryStore keeps it per instance.",
}


def _where(factory):
    f = getattr(factory, "side_where", None)
    return f() if f else None


def _placed(factory, tab_id="t1", file="t1.fspart"):
    store = factory()
    store.place_tab(tab_id, file)
    return store


# -- manifest -----------------------------------------------------------------------------------------------
def check_manifest_round_trip(factory):
    store = factory()
    store.write_manifest(MANIFEST)
    assert store.read_manifest() == MANIFEST
    store.write_manifest(b'{"format": 2}')
    assert store.read_manifest() == b'{"format": 2}'


def check_has_manifest(factory):
    store = factory()
    assert store.has_manifest() is False
    store.write_manifest(MANIFEST)
    assert store.has_manifest() is True


def check_manifest_max_bytes(factory):
    store = factory()
    store.write_manifest(MANIFEST)
    assert store.read_manifest(max_bytes=len(MANIFEST)) == MANIFEST
    with pytest.raises(K.KernelError, match="over"):
        store.read_manifest(max_bytes=len(MANIFEST) - 1)


def check_manifest_missing_is_refused(factory):
    with pytest.raises((K.KernelError, OSError)):
        factory().read_manifest()


# -- tabs ---------------------------------------------------------------------------------------------------
def check_tab_round_trip(factory):
    store = _placed(factory)
    store.write_tab("t1", TAB)
    assert store.read_tab("t1") == TAB
    store.write_tab("t1", b'{"n": 2}')
    assert store.read_tab("t1") == b'{"n": 2}'


def check_tab_missing_names_the_tab(factory):
    store = _placed(factory, "ghost", "ghost.fspart")
    with pytest.raises(K.KernelError, match="ghost"):
        store.read_tab("ghost")


def check_has_tab(factory):
    store = _placed(factory)
    assert store.has_tab("t1") is False
    store.write_tab("t1", TAB)
    assert store.has_tab("t1") is True
    assert store.has_tab("other") is False


def check_list_tabs(factory):
    store = factory()
    for i in ("a", "b", "c"):
        store.place_tab(i, f"{i}.fspart")
    assert store.list_tabs() == []
    store.write_tab("a", TAB)
    store.write_tab("c", TAB)
    assert sorted(store.list_tabs()) == ["a", "c"]
    assert store.list_tabs(["c", "b", "a"]) == ["c", "a"]       # order of the ids given, only those held
    assert store.list_tabs(["b"]) == []
    assert store.list_tabs(["nope"]) == []


def check_delete_tab(factory):
    store = _placed(factory)
    store.write_tab("t1", TAB)
    store.delete_tab("t1")
    assert store.has_tab("t1") is False
    assert store.list_tabs() == []
    with pytest.raises(K.KernelError, match="t1"):
        store.read_tab("t1")


def check_delete_tab_without_data_is_a_no_op(factory):
    store = _placed(factory)
    store.delete_tab("t1")
    store.delete_tab("never-placed")
    assert store.list_tabs() == []


def check_tabs_are_independent(factory):
    store = factory()
    store.place_tab("a", "a.fspart")
    store.place_tab("b", "b.fspart")
    store.write_tab("a", b'{"v": "a"}')
    store.write_tab("b", b'{"v": "b"}')
    store.delete_tab("a")
    assert store.read_tab("b") == b'{"v": "b"}'


def check_tab_data_is_bytes(factory):
    store = _placed(factory)
    store.write_tab("t1", bytearray(TAB))
    out = store.read_tab("t1")
    assert isinstance(out, bytes) and out == TAB


def check_place_tab_refuses_a_bad_file_name(factory):
    for bad in BAD_FILE_NAMES:
        with pytest.raises(K.KernelError):
            factory().place_tab("t1", bad)


def check_place_tab_accepts_a_nested_relative_name(factory):
    store = factory()
    store.place_tab("t1", "sub/dir/t1.fspart")
    store.write_tab("t1", TAB)
    assert store.read_tab("t1") == TAB


# -- side data ----------------------------------------------------------------------------------------------
def check_side_round_trip(factory):
    store, where = factory(), _where(factory)
    store.write_side("auto-1", TAB, where)
    assert store.read_side("auto-1", where) == TAB
    store.write_side("auto-1", b'{"n": 2}', where)
    assert store.read_side("auto-1", where) == b'{"n": 2}'


def check_side_missing_is_refused(factory):
    with pytest.raises(K.KernelError, match="auto-1"):
        factory().read_side("auto-1", _where(factory))


def check_side_delete(factory):
    store, where = factory(), _where(factory)
    store.write_side("auto-1", TAB, where)
    store.write_side("auto-2", TAB, where)
    store.delete_side("auto-1", where)
    with pytest.raises(K.KernelError):
        store.read_side("auto-1", where)
    assert store.read_side("auto-2", where) == TAB


def check_side_delete_missing_is_a_no_op(factory):
    factory().delete_side("auto-1", _where(factory))


def check_side_refuses_bad_keys(factory):
    store, where = factory(), _where(factory)
    for bad in BAD_SIDE_KEYS:
        with pytest.raises(K.KernelError):
            store.write_side(bad, TAB, where)
        with pytest.raises(K.KernelError):
            store.read_side(bad, where)
        with pytest.raises(K.KernelError):
            store.delete_side(bad, where)


def check_side_is_not_tab_data(factory):
    store, where = _placed(factory), _where(factory)
    store.write_side("t1", TAB, where)
    assert store.has_tab("t1") is False
    assert store.list_tabs() == []


def check_side_delete_drops_unnamed_side_blobs(factory):
    store, where = factory(), _where(factory)
    blobs = store.side_blobs(where)
    kept, dropped = blobs.put(b"kept"), blobs.put(b"dropped")
    store.write_side("a", b'{"blob": "%s"}' % kept.encode(), where)
    store.write_side("b", b'{"blob": "%s"}' % dropped.encode(), where)
    store.delete_side("b", where)
    blobs = store.side_blobs(where)
    assert blobs.has(kept) and not blobs.has(dropped)
    store.delete_side("a", where)
    assert not store.side_blobs(where).has(kept)


# -- blobs --------------------------------------------------------------------------------------------------
def check_blob_round_trip(factory):
    store = _placed(factory)
    key = store.write_blob(b"payload", "t1")
    assert key == hashlib.sha256(b"payload").hexdigest()
    assert store.read_blob(key, "t1") == b"payload"
    assert store.has_blob(key, "t1") is True


def check_blob_write_is_idempotent(factory):
    store = _placed(factory)
    assert store.write_blob(b"same", "t1") == store.write_blob(b"same", "t1")
    assert store.read_blob(hashlib.sha256(b"same").hexdigest(), "t1") == b"same"


def check_blob_missing(factory):
    store = _placed(factory)
    key = hashlib.sha256(b"absent").hexdigest()
    assert store.has_blob(key, "t1") is False
    with pytest.raises(blobstore.BlobError):
        store.read_blob(key, "t1")


def check_blob_bad_key(factory):
    store = _placed(factory)
    for bad in ("", "abc", "G" * 64, "A" * 64, None, 5):
        assert store.has_blob(bad, "t1") is False
        with pytest.raises(blobstore.BlobError):
            store.read_blob(bad, "t1")


def check_blob_over_max_bytes(factory):
    store = _placed(factory)
    key = store.write_blob(b"0123456789", "t1")
    assert store.read_blob(key, "t1", max_bytes=10) == b"0123456789"
    with pytest.raises(blobstore.BlobError, match="limit"):
        store.read_blob(key, "t1", max_bytes=9)


def check_document_blobs_without_a_tab(factory):
    store = factory()
    key = store.write_blob(b"doc-level")
    assert store.has_blob(key) is True
    assert store.read_blob(key) == b"doc-level"


def check_blob_view(factory):
    store = _placed(factory)
    view = store.blobs("t1")
    key = view.put(b"via view")
    assert view.has(key) and view.get(key) == b"via view"
    assert store.read_blob(key, "t1") == b"via view"


# Checks that hold for some stores only: name -> the store kinds they run for. Every other check runs for all.
# The other differences in DIFFERENCES are pinned by their own tests; the contract checks avoid them.
STORE_SPECIFIC: dict = {"check_place_tab_accepts_a_nested_relative_name": ("memory", "postgres")}

CHECKS = [v for k, v in sorted(globals().items()) if k.startswith("check_") and callable(v)]


def applies(check, kind):
    return kind in STORE_SPECIFIC.get(check.__name__, (kind,))
