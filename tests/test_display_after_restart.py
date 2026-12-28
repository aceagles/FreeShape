"""A page left open across a server restart (test bed, hosted): it asks again for the mesh keys of the manifest it
held. The new server has reopened the Document with its tabs loading and built no display yet, so the mesh route
names none of those keys and answers 404. Once the display route has built the tab's manifest, the old ETag still
names it (304) and the same keys answer 200. The page has nothing new to show from that 304, so it is the client
that must ask again for the keys that failed (web/src/features/studioOutputs.ts `PartsFeed.retryFailed`)."""
import http.client
import threading

import pytest

from freeshape import serve as SV
from freeshape.engine import wire
from freeshape.serve import _display_parts

from test_open_background import BRACKET, _Root


@pytest.fixture
def restartable(tmp_path):
    made = []

    def first():
        r = _Root(tmp_path)
        made.append(r)
        return r

    def restart(old):
        """Stop `old` the way a restart does and start a new server on the same root and registry."""
        old.close()
        made.remove(old)
        r = object.__new__(_Root)
        r.root, r.data, r.registry = old.root, old.data, old.registry
        r.server = SV.make_server(None, 0, registry=r.registry, root=r.root)
        r.port = r.server.port
        threading.Thread(target=r.server.serve_forever, daemon=True).start()
        assert r.server.wait_started(30)
        made.append(r)
        return r
    try:
        yield first, restart
    finally:
        for r in made:
            r.close()


def _display(r, doc, etag=None):
    c = http.client.HTTPConnection("127.0.0.1", r.port, timeout=120)
    try:
        c.putrequest("GET", f"/documents/{doc}/tabs/T1/display", skip_host=True, skip_accept_encoding=True)
        c.putheader("Host", f"127.0.0.1:{r.port}")
        if etag is not None:
            c.putheader("If-None-Match", etag)
        c.endheaders()
        resp = c.getresponse()
        return resp.status, resp.getheader("ETag"), resp.read()
    finally:
        c.close()


def test_a_known_mesh_key_is_404_after_a_restart_until_the_display_is_built_then_the_old_etag_is_304(
        restartable, monkeypatch):
    first, restart = restartable
    r = first()
    doc = r.copy(BRACKET, "Bracket")
    r.ok("POST", f"/documents/{doc}/open")
    r.wait_loaded(doc)
    status, etag, data = _display(r, doc)
    assert status == 200 and etag
    key = next(p.mesh for p in _display_parts(wire.from_wire(data)))
    assert r.request("GET", f"/documents/{doc}/meshes/{key}")[0] == 200

    monkeypatch.setenv("FREESHAPE_TEST", "1")
    monkeypatch.setenv("FS_TAB_LOAD_DELAY", "3")
    r = restart(r)
    assert r.request("GET", f"/documents/{doc}/meshes/{key}")[0] == 409      # not reopened yet
    r.ok("POST", f"/documents/{doc}/open")
    assert r.states(doc) == {"T1": "loading"}
    assert r.request("GET", f"/documents/{doc}/meshes/{key}")[0] == 404      # what the page was told

    status, again, _ = _display(r, doc, etag)                                 # the page's reconnect refetch
    assert status == 304 and again == etag                                    # nothing new to show ...
    assert r.request("GET", f"/documents/{doc}/meshes/{key}")[0] == 200      # ... but the key is served now
    assert r.request("GET", f"/documents/{doc}/meshes/{'0' * 64}")[0] == 404 # a key no manifest names stays 404
