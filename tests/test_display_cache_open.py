"""I3.5: a folder Document opens from its display cache. The manifest of a tab is filed in display-cache/ under the hash
of the saved content it was built from (and the wire format version); on open the display route answers from it while
the tab is still loading, and the worker tessellates nothing. A missing, unreadable, old or out-of-date entry is
absent: the display is built, as before, and filed again. The first server makes the Document and saves it; each
later one is a restart over the same folder."""
import json
import os
import shutil
import struct
import threading
import time

import pytest

from freeshape import doc_registry as R
from freeshape import serve as SV
from freeshape.engine import process as P
from freeshape.engine import wire
from test_serve_display import _Root, step  # noqa: F401  (step is a fixture)

DELAY = 5.0
SHAPES = 12


class _Again(_Root):
    """A server over a Documents root that exists (a restart)."""

    def __init__(self, tmp_path):
        self.root = str(tmp_path / "Documents")
        self.data = str(tmp_path / "data")
        self.registry = R.DocRegistry(os.path.join(self.data, R.REGISTRY_NAME))
        self.server = SV.make_server(None, 0, registry=self.registry, root=self.root)
        self.port = self.server.port
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        assert self.server.wait_started(30)


def _open_doc(r, doc):
    return next(d for d in r.server.docs.values() if d.id == doc)


def _display(r, doc):
    return r.request("GET", f"/documents/{doc}/tabs/T1/display")


def _wait_ready(r, doc, timeout=120):
    end = time.time() + timeout
    while time.time() < end:
        if all(t["state"] == "ok" for t in r.ok("GET", f"/documents/{doc}/tabs")["tabs"]):
            return
        time.sleep(0.2)
    raise AssertionError("the tabs did not load")


@pytest.fixture
def saved(tmp_path, step, monkeypatch):  # noqa: F811
    """(doc id, folder, the manifest, start): the fixture imported into T1 of a Document and saved; a restart builds
    and files the display of the saved Document (one built in the session that imported it carries that session's
    undo history and revision, so it is not what a load gives); that server closed. `start()` is a restart with a slow tab load."""
    r = _Root(tmp_path)
    try:
        doc = r.ok("POST", "/documents", {"name": "Big"}, expect=201)["id"]
        r.ok("POST", f"/documents/{doc}/open")
        with open(step, "rb") as fh:
            status, raw, _ = r.request("POST", f"/documents/{doc}/tabs/T1/import?name=repeated.step", fh.read(),
                                       {"Content-Type": "application/octet-stream"})
        assert status == 200, raw[:300]
        r.ok("POST", f"/documents/{doc}/save")
        r.ok("POST", f"/documents/{doc}/close")
    finally:
        r.close()
    folder = os.path.join(str(tmp_path / "Documents"), "Big")
    r = _Again(tmp_path)                 # a restart: the manifest of the Document as loaded, filed (no history, rev 0)
    try:
        r.ok("POST", f"/documents/{doc}/open")
        status, manifest, _ = _display(r, doc)
        assert status == 200
        r.ok("POST", f"/documents/{doc}/close")
    finally:
        r.close()
    made = []

    def start():
        monkeypatch.setenv("FREESHAPE_TEST", "1")
        monkeypatch.setenv("FS_TAB_LOAD_DELAY", str(DELAY))
        made.append(_Again(tmp_path))
        r2 = made[-1]
        r2.ok("POST", f"/documents/{doc}/open")
        return r2
    yield doc, folder, manifest, start
    for r2 in made:
        r2.close()


def _entry(folder, manifest):
    """The path of the manifest's file in display-cache/: the one that is not a mesh block."""
    keys = {p.mesh for p in wire.from_wire(manifest).parts}
    (path,) = [os.path.join(folder, "display-cache", n) for n in os.listdir(os.path.join(folder, "display-cache"))
               if n not in keys and not n.endswith(".tmp")]
    return path


def _timed(r, doc):
    t0 = time.time()
    status, raw, _ = _display(r, doc)
    return status, raw, time.time() - t0


def test_the_display_is_stored_in_the_cache_under_the_saved_content(saved):
    doc, folder, manifest, _ = saved
    assert len(os.listdir(os.path.join(folder, "display-cache"))) == SHAPES + 1       # 12 blocks and the manifest
    with open(_entry(folder, manifest), "rb") as fh:
        assert fh.read() == manifest


def test_a_saved_document_shows_its_display_before_the_worker_is_ready_and_tessellates_nothing(saved):
    doc, folder, manifest, start = saved
    r = start()
    assert {t["state"] for t in r.ok("GET", f"/documents/{doc}/tabs")["tabs"]} == {"loading"}
    status, raw, took = _timed(r, doc)
    assert status == 200 and took < 2, took
    assert raw == manifest                                   # the stored bytes, not a rebuild
    keys = sorted({p.mesh for p in wire.from_wire(raw).parts})
    assert len(keys) == SHAPES
    for key in keys:
        status, block, _ = r.request("GET", f"/documents/{doc}/meshes/{key}")
        assert status == 200 and block[:4] == b"FSM1", key
    assert {t["state"] for t in r.ok("GET", f"/documents/{doc}/tabs")["tabs"]} == {"loading"}   # still loading

    _wait_ready(r, doc)
    assert _display(r, doc)[1] == manifest                   # ready: still the stored manifest
    d = _open_doc(r, doc)
    assert d.display_built == 0
    assert d.session._eng.meshes_built("T1") == 0
    tab = next(t for t in r.ok("GET", f"/documents/{doc}/tabs")["tabs"] if t["id"] == "T1")
    assert tab["revision"] is not None                       # the tab list has its revision without a tessellation
    built = d.session.display("T1", d.display_cache.keys())
    assert built[1] == {} and d.session._eng.meshes_built("T1") == 0   # every cached key is known to the worker


def test_a_deleted_cache_is_made_again_and_the_reply_is_the_same_manifest(saved):
    doc, folder, manifest, start = saved
    shutil.rmtree(os.path.join(folder, "display-cache"))
    r = start()
    status, raw, took = _timed(r, doc)
    assert status == 200 and took >= DELAY - 1, took         # nothing stored: it waited for the tab's load
    assert raw == manifest
    assert _open_doc(r, doc).display_built == SHAPES
    with open(_entry(folder, manifest), "rb") as fh:         # filed again
        assert fh.read() == manifest
    r.close()
    r = start()                                              # and a later restart is instant
    status, again, took = _timed(r, doc)
    assert status == 200 and took < 2 and again == manifest


@pytest.mark.parametrize("damage", ["truncated", "garbage", "empty", "older format", "missing block", "symlink"])
def test_an_unreadable_entry_is_absent_not_an_error(saved, damage):
    doc, folder, manifest, start = saved
    path = _entry(folder, manifest)
    if damage == "truncated":
        with open(path, "wb") as fh:
            fh.write(manifest[:len(manifest) // 2])
    elif damage == "garbage":
        with open(path, "wb") as fh:
            fh.write(os.urandom(4096))
    elif damage == "empty":
        open(path, "wb").close()
    elif damage == "older format":
        (hlen,) = struct.unpack_from("<I", manifest, 4)
        header = json.loads(manifest[8:8 + hlen])
        header["version"] = 0
        head = json.dumps(header, separators=(",", ":")).encode()
        with open(path, "wb") as fh:
            fh.write(manifest[:4] + struct.pack("<I", len(head)) + head + manifest[8 + hlen:])
    elif damage == "missing block":
        os.remove(os.path.join(folder, "display-cache", wire.from_wire(manifest).parts[0].mesh))
    else:
        os.remove(path)
        os.symlink("/etc/hostname", path)
    r = start()
    status, raw, took = _timed(r, doc)
    assert status == 200 and took >= DELAY - 1, (damage, took)
    # built again, with the blocks the cache still held told to the worker as known: the same bytes, since a part's
    # hash and group do not depend on whether the worker tessellated it
    assert raw == manifest
    with open(_entry(folder, manifest), "rb") as fh:
        assert fh.read() == manifest


def test_a_saved_document_shows_its_display_before_the_worker_is_ready_and_tessellates_nothing(saved):
    doc, folder, manifest, start = saved
    r = start()
    assert {t["state"] for t in r.ok("GET", f"/documents/{doc}/tabs")["tabs"]} == {"loading"}
    status, raw, took = _timed(r, doc)
    assert status == 200 and took < 2, took
    assert raw == manifest                                   # the stored bytes, not a rebuild
    keys = sorted({p.mesh for p in wire.from_wire(raw).parts})
    assert len(keys) == SHAPES
    for key in keys:
        status, block, _ = r.request("GET", f"/documents/{doc}/meshes/{key}")
        assert status == 200 and block[:4] == b"FSM1", key
    assert {t["state"] for t in r.ok("GET", f"/documents/{doc}/tabs")["tabs"]} == {"loading"}   # still loading

    _wait_ready(r, doc)
    assert _display(r, doc)[1] == manifest                   # ready: still the stored manifest
    d = _open_doc(r, doc)
    assert d.display_built == 0
    assert d.session._eng.meshes_built("T1") == 0
    tab = next(t for t in r.ok("GET", f"/documents/{doc}/tabs")["tabs"] if t["id"] == "T1")
    assert tab["revision"] is not None                       # the tab list has its revision without a tessellation
    built = d.session.display("T1", d.display_cache.keys())
    assert built[1] == {} and d.session._eng.meshes_built("T1") == 0   # every cached key is known to the worker


def test_a_deleted_cache_is_made_again_and_the_reply_is_the_same_manifest(saved):
    doc, folder, manifest, start = saved
    shutil.rmtree(os.path.join(folder, "display-cache"))
    r = start()
    status, raw, took = _timed(r, doc)
    assert status == 200 and took >= DELAY - 1, took         # nothing stored: it waited for the tab's load
    assert raw == manifest
    assert _open_doc(r, doc).display_built == SHAPES
    with open(_entry(folder, manifest), "rb") as fh:         # filed again
        assert fh.read() == manifest
    r.close()
    r = start()                                              # and a later restart is instant
    status, again, took = _timed(r, doc)
    assert status == 200 and took < 2 and again == manifest


@pytest.mark.parametrize("damage", ["truncated", "garbage", "empty", "older format", "missing block", "symlink"])
def test_an_unreadable_entry_is_absent_not_an_error(saved, damage):
    doc, folder, manifest, start = saved
    path = _entry(folder, manifest)
    if damage == "truncated":
        with open(path, "wb") as fh:
            fh.write(manifest[:len(manifest) // 2])
    elif damage == "garbage":
        with open(path, "wb") as fh:
            fh.write(os.urandom(4096))
    elif damage == "empty":
        open(path, "wb").close()
    elif damage == "older format":
        (hlen,) = struct.unpack_from("<I", manifest, 4)
        header = json.loads(manifest[8:8 + hlen])
        header["version"] = 0
        head = json.dumps(header, separators=(",", ":")).encode()
        with open(path, "wb") as fh:
            fh.write(manifest[:4] + struct.pack("<I", len(head)) + head + manifest[8 + hlen:])
    elif damage == "missing block":
        os.remove(os.path.join(folder, "display-cache", wire.from_wire(manifest).parts[0].mesh))
    else:
        os.remove(path)
        os.symlink("/etc/hostname", path)
    r = start()
    status, raw, took = _timed(r, doc)
    assert status == 200 and took >= DELAY - 1, (damage, took)
    # built again, with the blocks the cache still held told to the worker as known: the same parts and meshes (the
    # worker's per-part `hash` and `group` are not the ones it gives when it tessellates, so not the same bytes)
    mine, theirs = wire.from_wire(raw), wire.from_wire(manifest)
    assert [(p.id, p.mesh, p.tris) for p in mine.parts] == [(p.id, p.mesh, p.tris) for p in theirs.parts]
    with open(_entry(folder, manifest), "rb") as fh:         # and filed again, whole
        assert fh.read() == raw


def test_a_tab_file_edited_by_hand_has_its_manifest_built_again(saved):
    doc, folder, manifest, start = saved
    path = os.path.join(folder, "T1.json") if os.path.exists(os.path.join(folder, "T1.json")) else None
    if path is None:
        with open(os.path.join(folder, "document.json")) as fh:
            path = os.path.join(folder, json.load(fh)["tabs"][0]["file"])
    with open(path) as fh:
        data = json.load(fh)
    data["name"] = "Edited by hand"                          # a change to the file's content
    with open(path, "w") as fh:
        json.dump(data, fh, indent=1)
    r = start()
    status, raw, took = _timed(r, doc)
    assert status == 200 and took >= DELAY - 1, took         # the stored manifest was for the old content
    assert _open_doc(r, doc).display_built == 0              # the blocks are the same: nothing is tessellated
    assert len(os.listdir(os.path.join(folder, "display-cache"))) == SHAPES + 2   # the old manifest and the new one
    r.close()
    r = start()                                              # the next open is from the new entry
    status, raw, took = _timed(r, doc)
    assert status == 200 and took < 2


def test_an_edit_after_open_is_not_answered_from_the_stored_manifest(saved):
    doc, folder, manifest, start = saved
    r = start()
    assert _display(r, doc)[1] == manifest
    first = wire.from_wire(manifest).parts[0]
    r.ok("POST", f"/documents/{doc}/tabs/T1/edit", {"op": "set_part_override", "part": first.id, "hidden": True})
    status, raw, _ = _display(r, doc)
    assert status == 200 and raw != manifest
    assert next(p for p in wire.from_wire(raw).parts if p.id == first.id).hidden is True
    with open(_entry(folder, manifest), "rb") as fh:         # the saved content's entry is not touched by an edit
        assert fh.read() == manifest
