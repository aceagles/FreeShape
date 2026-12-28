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
        assert status == 200, raw[:300]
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
    assert built == SHAPES
    r.ok("POST", f"/documents/{doc}/tabs/T1/edit", {"op": "set_part_override", "part": first.parts[0].id,
                                                    "hidden": True})
    status, raw2, h2 = _display(r, doc)
    assert status == 200 and h2["etag"] != h["etag"]
    second = wire.from_wire(raw2)
    assert {p.mesh for p in second.parts} == {p.mesh for p in first.parts}
    assert second.parts[0].hidden is True
    assert d.display_built == built
    assert _display(r, doc, {"If-None-Match": h2["etag"]})[0] == 304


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


def test_outputs_is_byte_for_byte_what_it_was_before_the_display_routes(served):
    r, doc, _ = served
    status, before, _ = r.request("GET", f"/documents/{doc}/tabs/T1/outputs")
    assert status == 200
    assert len(wire.from_wire(before).parts) == PARTS
    digest = hashlib.sha256(before).hexdigest()
    assert digest == GOLDEN_OUTPUTS.get(_ocp(), digest + _ocp() + "MISSING"), digest        # captured on the base of this card, before any display code
    _display(r, doc)
    _, after, _ = r.request("GET", f"/documents/{doc}/tabs/T1/outputs")
    assert after == before


def _ocp():
    import OCP
    return getattr(OCP, "__version__", "?")


# BREP text differs between the two OCP builds, so the golden is one digest per build
GOLDEN_OUTPUTS = {"7.9.3.1": "31dba96a359cc6b7ad952e832cd7fbe8eb5a4f3a7fd5023d46f23ef67bf4625a",
                  "8.0.1.1": "d87754c9abf8563d6150611f6bfa8dfaa0af95862b84d38c97e43e2db295f627"}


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
