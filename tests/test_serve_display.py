"""I1.3: GET /documents/<id>/tabs/<tab>/display and GET /documents/<id>/meshes/<key>, served over the I0.1 fixture
(240 placed copies of 12 shapes)."""
import gzip
import hashlib
import http.client
import json
import os
import subprocess
import threading

import pytest

from freeshape import display as D
from freeshape import doc_registry as R
from freeshape import serve as SV
from freeshape.engine import process as P
from freeshape.engine import wire
from importwait import wait_done
from tests.fixtures import repeated_parts as RP

PARTS, SHAPES = 240, 12
IMMUTABLE = "private, max-age=31536000, immutable"


class _Root:
    def __init__(self, tmp_path):
        self.root = str(tmp_path / "Documents")
        self.data = str(tmp_path / "data")
        os.makedirs(self.root)
        self.registry = R.DocRegistry(os.path.join(self.data, R.REGISTRY_NAME))
        self.server = SV.make_server(None, 0, registry=self.registry, root=self.root)
        self.port = self.server.port
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        assert self.server.wait_started(30)

    def request(self, method, path, data=None, headers=None):
        h = {"Host": f"127.0.0.1:{self.port}", "X-Client-Id": "client-aaaa1111"}
        h.update(headers or {})
        if method == "POST" and "Content-Type" not in h:
            h["Content-Type"] = "application/json"
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=300)
        try:
            c.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
            for k, v in h.items():
                c.putheader(k, v)
            if data is not None:
                c.putheader("Content-Length", str(len(data)))
            c.endheaders(data)
            r = c.getresponse()
            return r.status, r.read(), {k.lower(): v for k, v in r.getheaders()}
        finally:
            c.close()

    def ok(self, method, path, body=None, expect=200):
        data = json.dumps(body if body is not None else {}).encode() if method == "POST" else None
        status, raw, _ = self.request(method, path, data)
        assert status == expect, (method, path, status, raw[:300])
        return json.loads(raw)

    def close(self):
        try:
            SV.close_all(self.server, None)
        finally:
            P.SPARES.clear()


@pytest.fixture(scope="module")
def step(tmp_path_factory):
    return RP.build(tmp_path_factory.mktemp("repeated") / "repeated.step")


@pytest.fixture
def served(tmp_path, step):
    """(root, doc id, folder): a new Document the app made, open, its first tab holding the fixture's STEP."""
    r = _Root(tmp_path)
    try:
        made = r.ok("POST", "/documents", {"name": "Big"}, expect=201)
        doc = made["id"]
        r.ok("POST", f"/documents/{doc}/open")
        with open(step, "rb") as fh:
            status, raw, _ = r.request("POST", f"/documents/{doc}/tabs/T1/import?name=repeated.step", fh.read(),
                                       {"Content-Type": "application/octet-stream"})
        assert status == 202, raw[:300]
        wait_done(lambda: r.ok("GET", f"/documents/{doc}/import-jobs")["jobs"], json.loads(raw))
        yield r, doc, os.path.join(r.root, "Big")
    finally:
        r.close()


def _display(r, doc, headers=None):
    return r.request("GET", f"/documents/{doc}/tabs/T1/display", None, headers)


def _open_doc(r, doc):
    return next(d for d in r.server.docs.values() if d.id == doc)


def test_display_lists_240_parts_and_each_of_its_12_keys_is_an_immutable_block(served):
    r, doc, _ = served
    status, raw, h = _display(r, doc)
    assert status == 200 and h["cache-control"] == "no-cache"
    assert h["etag"] == '"' + hashlib.sha256(raw).hexdigest() + '"'
    out = wire.from_wire(raw)
    assert len(out.parts) == PARTS
    keys = sorted({p.mesh for p in out.parts})
    assert len(keys) == SHAPES
    for key in keys:
        status, block, h = r.request("GET", f"/documents/{doc}/meshes/{key}")
        assert status == 200 and h["cache-control"] == IMMUTABLE, key
        assert D.decode_mesh(block).tris.shape[0] > 0
    # the manifest carries each part's triangle count, as the held block's header gives it
    by_key = {k: D.decode_mesh(r.request("GET", f"/documents/{doc}/meshes/{k}")[1]).tris.shape[0] for k in keys}
    assert all(p.tris == by_key[p.mesh] for p in out.parts)


def test_a_matching_if_none_match_is_304_with_no_body_and_a_gzipped_manifest_is_the_same_bytes(served):
    r, doc, _ = served
    status, raw, h = _display(r, doc)
    status2, empty, h2 = _display(r, doc, {"If-None-Match": h["etag"]})
    assert status2 == 304 and empty == b"" and h2["etag"] == h["etag"] and h2["cache-control"] == "no-cache"
    status3, other, _ = _display(r, doc, {"If-None-Match": '"nope"'})
    assert status3 == 200 and other == raw
    status4, packed, h4 = _display(r, doc, {"Accept-Encoding": "gzip"})
    assert status4 == 200 and h4.get("content-encoding") == "gzip" and gzip.decompress(packed) == raw


def test_an_unknown_key_is_404_and_a_malformed_one_is_400(served):
    r, doc, _ = served
    _display(r, doc)
    assert r.request("GET", f"/documents/{doc}/meshes/{'0' * 64}")[0] == 404
    assert r.request("GET", f"/documents/{doc}/meshes/../x")[0] == 400
    assert r.request("GET", f"/documents/{doc}/meshes/ABC")[0] == 400


def test_hiding_a_part_changes_the_etag_keeps_the_12_keys_and_tessellates_nothing(served):
    r, doc, _ = served
    status, raw, h = _display(r, doc)
    first = wire.from_wire(raw)
    d = _open_doc(r, doc)
    built = d.display_built
    assert built == 0                    # I4.7: the import job made the 12 meshes, so the display tessellates none
    r.ok("POST", f"/documents/{doc}/tabs/T1/edit", {"op": "set_part_override", "part": first.parts[0].id,
                                                    "hidden": True})
    status, raw2, h2 = _display(r, doc)
    assert status == 200 and h2["etag"] != h["etag"]
    second = wire.from_wire(raw2)
    assert {p.mesh for p in second.parts} == {p.mesh for p in first.parts}
    assert second.parts[0].hidden is True
    assert d.display_built == built
    assert _display(r, doc, {"If-None-Match": h2["etag"]})[0] == 304


def _group_of_20(out):
    """The ids of one Repeated part group of the manifest: 20 copies of one mesh."""
    by = {}
    for p in out.parts:
        by.setdefault(p.mesh, []).append(p.id)
    ids = next(v for v in by.values() if len(v) == 20)
    assert len(by) == SHAPES
    return ids


def test_group_hide(served):
    """I5.2: one request hides a group of 20: 20 parts hidden, the same 12 mesh keys, no undo step, nothing meshed."""
    r, doc, _ = served
    status, raw, h = _display(r, doc)
    first = wire.from_wire(raw)
    ids = _group_of_20(first)
    d = _open_doc(r, doc)
    built = d.display_built
    r.ok("POST", f"/documents/{doc}/tabs/T1/edit", {"op": "set_part_override", "parts": ids, "hidden": True})
    status, raw2, h2 = _display(r, doc)
    second = wire.from_wire(raw2)
    assert h2["etag"] != h["etag"]
    assert {p.id for p in second.parts if p.hidden} == set(ids) and len(ids) == 20
    assert {p.mesh for p in second.parts} == {p.mesh for p in first.parts} and len(second.parts) == PARTS
    assert d.display_built == built
    assert second.can_undo == first.can_undo                       # a view setting: no undo step
    r.ok("POST", f"/documents/{doc}/tabs/T1/edit", {"op": "set_part_override", "parts": ids, "hidden": False})
    assert not any(p.hidden for p in wire.from_wire(_display(r, doc)[1]).parts)


def test_group_hide_refusals(served):
    r, doc, _ = served
    ids = _group_of_20(wire.from_wire(_display(r, doc)[1]))
    url = f"/documents/{doc}/tabs/T1/edit"
    for bad in ({"parts": [], "hidden": True}, {"parts": ids[:1], "part": ids[0], "hidden": True},
                {"parts": ["nope"], "hidden": True}, {"parts": ids[:2], "name": "x", "hidden": True}):
        status, raw, _ = r.request("POST", url, json.dumps({"op": "set_part_override", **bad}).encode())
        assert status == 400, (bad, status, raw[:200])
    assert not any(p.hidden for p in wire.from_wire(_display(r, doc)[1]).parts)


def test_group_colour(served):
    """I5.2: one colors edit recolours 20 parts in one undo step; one undo puts all 20 back."""
    r, doc, _ = served
    first = wire.from_wire(_display(r, doc)[1])
    ids = _group_of_20(first)
    was = {p.id: list(p.color) for p in first.parts}
    r.ok("POST", f"/documents/{doc}/tabs/T1/edit", {"op": "set_part_override", "colors": {i: [1, 0, 0] for i in ids}})
    now = {p.id: list(p.color) for p in wire.from_wire(_display(r, doc)[1]).parts}
    assert all(now[i] == [1, 0, 0] for i in ids)
    r.ok("POST", f"/documents/{doc}/tabs/T1/edit", {"op": "undo"})
    assert {p.id: list(p.color) for p in wire.from_wire(_display(r, doc)[1]).parts} == was


def test_git_does_not_list_the_display_cache(served):
    r, doc, folder = served
    _display(r, doc)
    assert os.path.isdir(os.path.join(folder, "display-cache"))
    assert os.path.isdir(os.path.join(folder, ".git"))
    status = subprocess.run(["git", "status", "--porcelain", "--untracked-files=all"], cwd=folder, text=True,
                            capture_output=True, check=True).stdout
    assert "display-cache" not in status


def test_ensure_ignore_is_idempotent(tmp_path):
    from freeshape import gitstore as G
    (tmp_path / ".gitignore").write_text("a")
    G.ensure_ignore(str(tmp_path))
    G.ensure_ignore(str(tmp_path))
    assert (tmp_path / ".gitignore").read_text() == "a\ndisplay-cache/\n"


def test_the_display_routes_leave_the_outputs_as_they_were(served):
    r, doc, _ = served
    status, before, _ = r.request("GET", f"/documents/{doc}/tabs/T1/outputs")
    assert status == 200
    assert len(wire.from_wire(before).parts) == PARTS
    _display(r, doc)
    _, after, _ = r.request("GET", f"/documents/{doc}/tabs/T1/outputs")
    assert after == before


def test_while_the_lock_is_held_an_edit_s_new_manifest_is_waited_for_not_the_one_from_before_it(served):
    # I2.4: an edit publishes its outputs before it tells the clients, and the browser then asks for the manifest. If
    # another call holds the lock at that moment, the manifest built before the edit must not be served (a 304 to the
    # client's If-None-Match), or the browser would keep the old one; a manifest that is current is served at once.
    r, doc, _ = served
    status, raw, h = _display(r, doc)
    first = wire.from_wire(raw)
    d = _open_doc(r, doc)
    r.ok("POST", f"/documents/{doc}/tabs/T1/edit", {"op": "set_part_override", "part": first.parts[0].id,
                                                    "hidden": True})
    got = {}
    d.lock.acquire()
    try:
        t = threading.Thread(target=lambda: got.update(zip(("status", "raw", "h"), _display(r, doc, {"If-None-Match": h["etag"]}))))
        t.start()
        t.join(1.0)
        assert t.is_alive(), "the manifest from before the edit was served while the lock was held"
    finally:
        d.lock.release()
    t.join(120)
    assert got["status"] == 200 and got["h"]["etag"] != h["etag"]
    assert wire.from_wire(got["raw"]).parts[0].hidden is True
    # current now: with the lock held it is answered at once, as before
    d.lock.acquire()
    try:
        status, _, h3 = _display(r, doc, {"If-None-Match": got["h"]["etag"]})
    finally:
        d.lock.release()
    assert status == 304 and h3["etag"] == got["h"]["etag"]
