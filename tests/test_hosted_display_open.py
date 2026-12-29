"""I3.4: a hosted Document opens from its stored display data: the display route answers from the manifest stored for
the head Microversion while the tab is still loading, the meshes come from the object store, and no tessellation runs.
Run decision: the card's tests/hosted/test_display_open.py lives beside the other hosted tests. The first server (a
subprocess) imports the fixture; the second runs in this process so the test can read its tessellation counters."""
import functools
import http.client
import json
import re
import struct
import threading
import time

import pytest

from freeshape import serve as SV
from freeshape.engine import wire
from importwait import wait_done
from freeshape.hosted import config as HC
from freeshape.hosted import db
from freeshape.hosted import display as DS
from freeshape.hosted.blobs import ObjectBlobStore
from freeshape.hosted.identity import Resolver
from tests.fixtures import repeated_parts as RP
from test_serve_hosted import hosted  # noqa: F401  (a fixture)

DELAY = 5.0
SHAPES = 12


def call(port, method, path, data=None):
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=300)
    try:
        headers = {"X-Client-Id": "client-aaaa1111"}
        if method == "POST":
            headers["Content-Type"] = "application/octet-stream" if isinstance(data, bytes) else "application/json"
            if not isinstance(data, bytes):
                data = json.dumps(data or {})
        c.request(method, path, body=data, headers=headers)
        r = c.getresponse()
        return r.status, r.read()
    finally:
        c.close()


class Second:
    """An in-process `serve --hosted` over the fixture's database and bucket."""

    def __init__(self, h):
        self.backend = SV._HostedBackend(h.dsn, h.s3)
        self.server = SV.make_server(None, 0, hosted=self.backend,
                                     identity=Resolver("dev", dev_email=HC.DEV_EMAIL, dev_name="Dev"))
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        assert self.server.wait_started(30)
        self.port = self.server.port

    def get(self, path):
        return call(self.port, "GET", path)

    def opened(self):
        """The _Open of the one Document, as the server holds it."""
        (d,) = self.server.docs.values()
        return d

    def stop(self):
        SV.close_all(self.server)
        self.thread.join(30)


@pytest.fixture
def stored(hosted, tmp_path, monkeypatch):
    """The Bracket Document with the 12-shape fixture imported into T1, its display stored, the Document closed and the
    server that did it stopped. Yields (hosted, document id, the stored manifest bytes, a function that starts a
    Second server with a slow tab load)."""
    proc = hosted.start()
    doc = str(hosted.document)
    assert call(hosted.port, "POST", f"/documents/{doc}/open")[0] == 200
    with open(RP.build(tmp_path / "repeated.step"), "rb") as fh:
        status, raw = call(hosted.port, "POST", f"/documents/{doc}/tabs/T1/import?name=repeated.step", fh.read())
    assert status == 202, raw[:300]
    wait_done(lambda: json.loads(call(hosted.port, "GET", f"/documents/{doc}/import-jobs")[1])["jobs"], json.loads(raw))
    status, manifest = call(hosted.port, "GET", f"/documents/{doc}/tabs/T1/display")
    assert status == 200
    assert call(hosted.port, "POST", f"/documents/{doc}/close")[0] == 200
    proc.terminate()
    proc.wait(60)
    made = []

    def start():
        monkeypatch.setenv("FREESHAPE_TEST", "1")
        monkeypatch.setenv("FS_TAB_LOAD_DELAY", str(DELAY))
        made.append(Second(hosted))
        return made[-1]
    yield hosted, doc, manifest, start
    for s in made:
        s.stop()


def _wait_ready(s, doc, timeout=120):
    end = time.time() + timeout
    while time.time() < end:
        tabs = json.loads(s.get(f"/documents/{doc}/tabs")[1])["tabs"]
        if all(t["state"] == "ok" for t in tabs):
            return
        time.sleep(0.2)
    raise AssertionError("the tabs did not load")


def _centre(s, doc, part):
    status, raw = call(s.port, "POST", f"/documents/{doc}/tabs/T1/measure",
                       {"picks": [{"part": part, "kind": "part"}]})
    assert status == 200, raw
    rows = dict(json.loads(raw)["measure"]["rows"])
    return [float(v) for v in re.findall(r"-?\d+\.\d+|-?\d+", rows["Centre of mass"])]


def test_display_answers_from_storage_while_the_tab_loads_and_nothing_is_tessellated(stored):
    h, doc, manifest, start = stored
    s = start()
    assert call(s.port, "POST", f"/documents/{doc}/open")[0] == 200
    states = {t["id"]: t["state"] for t in json.loads(s.get(f"/documents/{doc}/tabs")[1])["tabs"]}
    assert states["T1"] == "loading"
    t0 = time.time()
    status, raw = s.get(f"/documents/{doc}/tabs/T1/display")
    took = time.time() - t0
    assert status == 200 and took < 2, took
    assert raw == manifest                                   # the stored bytes, not a rebuild
    out = wire.from_wire(raw)
    keys = sorted({p.mesh for p in out.parts})
    assert len(keys) == SHAPES + 1                           # the 12 shapes and the Bracket's own part
    states = {t["id"]: t["state"] for t in json.loads(s.get(f"/documents/{doc}/tabs")[1])["tabs"]}
    assert states["T1"] == "loading"                         # all of that while the tab was still loading
    for key in keys:
        status, block = s.get(f"/documents/{doc}/meshes/{key}")
        assert status == 200 and block[:4] == b"FSM1", key

    _wait_ready(s, doc)
    # asking again once ready: still the stored manifest, nothing built
    assert s.get(f"/documents/{doc}/tabs/T1/display")[1] == manifest
    d = s.opened()
    assert d.display_built == 0
    assert d.session._eng.meshes_built("T1") == 0
    # the cache holds every stored key as known, so a later build tessellates none of them
    assert d.display_cache.keys() >= set(keys)
    built = d.session.display("T1", d.display_cache.keys())
    assert built[1] == {} and d.session._eng.meshes_built("T1") == 0

    same = [p.id for p in out.parts if p.mesh == out.parts[1].mesh]
    a, b = (_centre(s, doc, pid) for pid in same[:2])
    assert abs(sum((x - y) ** 2 for x, y in zip(a, b)) ** 0.5 - RP.spacing()) < 0.05, (a, b)
    assert d.session._eng.meshes_built("T1") == 0            # measuring needs the BREP, not a mesh


def _older(manifest):
    """`manifest` with its wire header's version set to 0."""
    (hlen,) = struct.unpack_from("<I", manifest, 4)
    header = json.loads(manifest[8:8 + hlen])
    header["version"] = 0
    head = json.dumps(header, separators=(",", ":")).encode()
    return manifest[:4] + struct.pack("<I", len(head)) + head + manifest[8 + hlen:]


def test_a_stored_manifest_of_an_older_format_is_ignored_and_rebuilt(stored):
    h, doc, manifest, start = stored
    connect = functools.partial(db.connect, h.dsn)
    with db.connect(h.dsn) as conn:
        workspace = conn.execute("SELECT id FROM workspace WHERE document = %s", (h.document,)).fetchone()[0]
    blobs = ObjectBlobStore(h.s3.url, h.s3.bucket, h.s3.access_key, h.s3.secret_key, prefix="display/")
    ((_, key, _),) = DS.rows(connect, workspace, "T1")
    old = _older(manifest)
    assert not DS.readable(old) and DS.readable(manifest)
    with db.connect(h.dsn) as conn:                          # the row now names an object that says version 0
        conn.execute("UPDATE display_manifest SET manifest_key = %s WHERE workspace = %s AND tab = 'T1'",
                     (blobs.put(old), workspace))
        conn.commit()
    s = start()
    assert call(s.port, "POST", f"/documents/{doc}/open")[0] == 200
    t0 = time.time()
    status, raw = s.get(f"/documents/{doc}/tabs/T1/display")
    took = time.time() - t0
    assert status == 200 and took >= DELAY - 1, took         # it waited for the tab's load
    assert raw != old and wire.from_wire(raw).parts           # a rebuilt manifest of this version
    ((_, new_key, _),) = DS.rows(connect, workspace, "T1")
    assert DS.readable(blobs.get(new_key, verify=False))
    assert DS.readable(raw)
