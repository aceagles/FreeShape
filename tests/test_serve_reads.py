"""I3.2: while the session lock is held, GET .../outputs and .../mesh.json answer from the last published outputs.

The edit is held for EDIT_S after the engine has applied it and before the server has published it, so a read that
took the lock would wait that long, and one that asked the engine would see the new revision."""
import http.client
import json
import os
import shutil
import threading
import time

import pytest

from freeshape import serve as SV
from freeshape.engine import process as P
from freeshape.engine import wire
from freeshape.session import DocumentSession

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
EDIT = {"op": "set_param", "feature": "F5", "key": "diameter", "value": 7.0}
EDIT_S = 2.0
READ_S = 0.2


class _Served:
    def __init__(self, tmp_path):
        folder = str(tmp_path / "Doc")
        shutil.copytree(os.path.join(ROOT, "examples", "documents", "bracket"), folder)
        self.session = DocumentSession(folder, spares=0)
        self.server = SV.make_server(self.session, 0)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        assert self.server.wait_started(30)

    def request(self, method, path, body=None):
        """(status, body bytes)."""
        data = None if body is None else json.dumps(body).encode()
        c = http.client.HTTPConnection("127.0.0.1", self.server.port, timeout=60)
        try:
            c.request(method, path, data, {"Content-Type": "application/json"} if data else {})
            r = c.getresponse()
            return r.status, r.read()
        finally:
            c.close()

    def revision(self, what, tab="T1"):
        """The revision `GET /tabs/<tab>/<what>` answers with."""
        status, body = self.request("GET", f"/tabs/{tab}/{what}")
        assert status == 200, body[:300]
        return wire.from_wire(body).revision if what == "outputs" else json.loads(body)["revision"]

    def published_revision(self, what, tab="T1"):
        """`revision(what)` while the session lock is held, so it is what was published, not what the engine says."""
        with self.server.lock:
            return self.revision(what, tab)

    def close(self):
        try:
            SV.close_all(self.server, self.session)
        finally:
            P.SPARES.clear()


@pytest.fixture
def served(tmp_path):
    s = _Served(tmp_path)
    try:
        yield s
    finally:
        s.close()


class _SlowEdit:
    """One edit of T1 on its own thread, held EDIT_S once the engine has applied it."""

    def __init__(self, served, monkeypatch, edit=EDIT, fail=False):
        self.applied = threading.Event()
        self.reply = None
        real = served.session.submit_edit

        def slow(tab, e):
            rebuilt = real(tab, e)
            self.applied.set()
            time.sleep(EDIT_S)
            if fail:
                raise RuntimeError("failed after the engine applied it")
            return rebuilt
        monkeypatch.setattr(served.session, "submit_edit", slow)
        self.thread = threading.Thread(
            target=lambda: setattr(self, "reply", served.request("POST", "/tabs/T1/edit", edit)))
        self.thread.start()
        assert self.applied.wait(30)

    def join(self, status=200):
        self.thread.join(60)
        assert self.reply is not None and self.reply[0] == status, self.reply


@pytest.mark.parametrize("what", ["outputs", "mesh.json"])
def test_a_read_during_an_edit_gives_the_previous_revision_at_once(served, monkeypatch, what):
    before = served.revision(what)
    edit = _SlowEdit(served, monkeypatch)
    t0 = time.perf_counter()
    during = served.revision(what)
    took = time.perf_counter() - t0
    assert edit.thread.is_alive()
    edit.join()
    assert during == before and took < READ_S, (during, before, took)
    assert served.revision(what) > before


@pytest.mark.parametrize("what", ["outputs", "mesh.json"])
def test_a_tab_never_read_before_waits_for_its_rebuild(served, monkeypatch, what):
    old = served.session.outputs("T1").revision       # the session itself: nothing is published by this
    edit = _SlowEdit(served, monkeypatch)
    t0 = time.perf_counter()
    got = served.revision(what)
    took = time.perf_counter() - t0
    edit.join()
    assert got > old and took > EDIT_S / 2, (got, old, took)


def test_an_edit_that_fails_after_applying_is_not_hidden_by_the_published_outputs(served, monkeypatch):
    before = served.revision("outputs")
    _SlowEdit(served, monkeypatch, fail=True).join(500)
    assert served.published_revision("outputs") > before


def test_an_edit_publishes_what_it_rebuilt_before_it_is_answered(served):
    before = served.revision("mesh.json")
    assert served.request("POST", "/tabs/T1/edit", EDIT)[0] == 200
    second = served.published_revision("mesh.json")
    assert served.request("POST", "/tabs/T1/edit", {"op": "undo"})[0] == 200
    assert before < second < served.published_revision("mesh.json") == served.published_revision("outputs")


def test_a_new_tab_is_published_and_a_deleted_one_is_dropped(served):
    doc = f"/documents/{served.session.id}"
    status, body = served.request("POST", doc + "/tabs", {"kind": "studio"})
    assert status == 201, body
    tab = json.loads(body)["tab"]["id"]
    published = served.server.docs[served.session.id].published
    assert tab in published
    c = http.client.HTTPConnection("127.0.0.1", served.server.port, timeout=60)
    try:
        c.request("DELETE", f"{doc}/tabs/{tab}")
        assert c.getresponse().status == 200
    finally:
        c.close()
    assert tab not in served.server.docs[served.session.id].published
    assert served.request("GET", f"{doc}/tabs/{tab}/outputs")[0] == 404
