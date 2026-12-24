"""I1.4: the DocumentStore contract suite (tests/store_contract.py) over MemoryStore and FolderStore, plus a test
for each place the two stores differ today (`store_contract.DIFFERENCES`). No store behaviour is changed here.

I1.5 adds PostgresStore (one Workspace head of a Document). Its factory makes a new Document per store, in one
database and bucket per test; the checks never commit, since a store reads back its own staged writes
(committed reads are tested in tests/test_hosted_store_pg.py). `test_postgres_on_each_difference` pins which
side of each difference it takes."""
import functools

import pytest

import store_contract as C
from freeshape import blobstore
from freeshape import kernel as K
from freeshape.docstore import FolderStore, MemoryStore


class Factory:
    def __init__(self, kind, root, request=None):
        self.kind, self.root, self.n = kind, root, 0
        self.made = []
        if kind == "postgres":            # a database and a bucket per test; a Document per store
            from test_hosted_store_pg import object_blobs
            self.dsn = request.getfixturevalue("pg_dsn")
            self.blobs = object_blobs(request.getfixturevalue("s3_endpoint"))

    def __call__(self):
        if self.kind == "memory":
            return MemoryStore()
        if self.kind == "postgres":
            from freeshape.hosted import db
            from freeshape.hosted.store_pg import PostgresStore
            from test_hosted_store_pg import new_document
            document, _ = new_document(self.dsn)
            store = PostgresStore(functools.partial(db.connect, self.dsn), self.blobs, document)
            self.made.append(store)
            return store
        self.n += 1
        return FolderStore(str(self.root / f"doc{self.n}"))

    def side_where(self):
        return str(self.root / "side") if self.kind == "folder" else None


@pytest.fixture(params=["memory", "folder", "postgres"])
def factory(request, tmp_path):
    f = Factory(request.param, tmp_path, request)
    yield f
    for store in f.made:
        store.close()


@pytest.mark.parametrize("check", C.CHECKS, ids=lambda c: c.__name__)
def test_contract(check, factory):
    if not C.applies(check, factory.kind):
        pytest.skip(f"{check.__name__} is not for {factory.kind}")
    check(factory)


# -- where the stores differ today (see store_contract.DIFFERENCES) -----------------------------------------
def test_folder_refuses_tab_data_before_place_tab(tmp_path):
    with pytest.raises(K.KernelError, match="no file is known"):
        FolderStore(str(tmp_path / "d")).write_tab("t1", C.TAB)
    memory = MemoryStore()
    memory.write_tab("t1", C.TAB)
    assert memory.read_tab("t1") == C.TAB


def test_folder_lists_only_placed_tabs(tmp_path):
    folder, memory = FolderStore(str(tmp_path / "d")), MemoryStore()
    memory.write_tab("t1", C.TAB)
    assert memory.list_tabs() == ["t1"] and memory.has_tab("t1")
    assert folder.list_tabs(["t1"]) == [] and folder.has_tab("t1") is False


def test_missing_manifest_error_type(tmp_path):
    with pytest.raises(FileNotFoundError):
        FolderStore(str(tmp_path / "d")).read_manifest()
    with pytest.raises(K.KernelError):
        MemoryStore().read_manifest()


def test_folder_tab_data_must_be_utf8(tmp_path):
    folder = FolderStore(str(tmp_path / "d"))
    folder.place_tab("t1", "t1.fspart")
    with pytest.raises(UnicodeDecodeError):
        folder.write_tab("t1", b"\xff\xfe")
    memory = MemoryStore()
    memory.write_tab("t1", b"\xff\xfe")
    assert memory.read_tab("t1") == b"\xff\xfe"


def test_blobs_of_two_tabs(tmp_path):
    folder, memory = FolderStore(str(tmp_path / "d")), MemoryStore()
    for s in (folder, memory):
        s.place_tab("a", "a.fspart")
        s.place_tab("b", "b.fspart")
    for s in (folder, memory):
        key = s.write_blob(b"x", "a")
        assert s.has_blob(key, "a")
    assert folder.has_blob(key, "b") is True        # one blobs/ folder beside both tab files
    assert memory.has_blob(key, "b") is False       # a set per tab id
    with pytest.raises(blobstore.BlobError):
        memory.read_blob(key, "b")


def test_folder_blob_for_an_unplaced_tab_is_refused(tmp_path):
    with pytest.raises(K.KernelError, match="no file is known"):
        FolderStore(str(tmp_path / "d")).write_blob(b"x", "t1")
    assert MemoryStore().write_blob(b"x", "t1")


def test_folder_side_data_needs_where_and_is_shared(tmp_path):
    with pytest.raises(TypeError):
        FolderStore(str(tmp_path / "d")).write_side("k", C.TAB)
    memory = MemoryStore()
    memory.write_side("k", C.TAB)                   # `where` is ignored
    assert memory.read_side("k") == C.TAB
    where = str(tmp_path / "side")
    FolderStore(str(tmp_path / "a")).write_side("k", C.TAB, where)
    assert FolderStore(str(tmp_path / "b")).read_side("k", where) == C.TAB
    memory.write_side("k2", C.TAB)
    assert MemoryStore().__dict__.get("_side") is None      # per instance


def test_folder_does_not_create_a_tab_subfolder(tmp_path):
    folder, memory = FolderStore(str(tmp_path / "d")), MemoryStore()
    for s in (folder, memory):
        s.place_tab("t1", "sub/t1.fspart")          # the name is accepted by both
    memory.write_tab("t1", C.TAB)
    with pytest.raises(FileNotFoundError):
        folder.write_tab("t1", C.TAB)


def test_every_difference_has_a_test():
    assert len(C.DIFFERENCES) == 8


# -- PostgresStore on each difference above ----------------------------------------------------------------
def test_postgres_on_each_difference(request, tmp_path):
    """Per DIFFERENCES entry: PostgresStore keys tab data and blobs by tab id (as MemoryStore), refuses non-UTF-8
    tab data (as FolderStore), and keeps side data per Workspace, shared by every store on it and needing no
    `where`."""
    from freeshape.hosted import db
    from freeshape.hosted.store_pg import PostgresStore

    f = Factory("postgres", tmp_path, request)
    try:
        s = f()
        s.write_tab("t1", C.TAB)                                    # tab data before place_tab: kept
        assert s.read_tab("t1") == C.TAB
        assert s.list_tabs() == ["t1"] and s.has_tab("t1")          # unplaced ids are listed
        with pytest.raises(K.KernelError):                          # missing manifest: KernelError
            f().read_manifest()
        with pytest.raises(UnicodeDecodeError):                     # tab data must be UTF-8
            s.write_tab("t2", b"\xff\xfe")
        key = s.write_blob(b"x", "a")                               # blobs: a set per tab id
        assert s.has_blob(key, "a") and s.has_blob(key, "b") is False
        with pytest.raises(blobstore.BlobError):
            s.read_blob(key, "b")
        s.place_tab("t3", "sub/t3.fspart")                          # nested file name: kept
        s.write_tab("t3", C.TAB)
        assert s.read_tab("t3") == C.TAB
        s.write_side("k", C.TAB)                                    # side data needs no `where` ...
        other = PostgresStore(functools.partial(db.connect, f.dsn), f.blobs, s.document_id)
        f.made.append(other)
        assert other.read_side("k") == C.TAB                        # ... and is shared by the Workspace
    finally:
        for store in f.made:
            store.close()
