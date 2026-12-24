"""I3.2: a read made after an edit is never older than the edit, also for a tab the edit did not rebuild.

The hinge's Assembly (T2) links parts of its Part Studio (T1). A link that reads parts takes no digest of the Part
Studio's Mate connectors, so adding one rebuilds only T1 and T2's revision does not move, yet T2's outputs list the
connector on its instances. What was published for T2 before the edit must not answer a read made after it."""
import json
import os
import shutil
import threading
import time

import pytest

from freeshape import serve as SV
from freeshape.engine import wire
from freeshape.session import DocumentSession
from tests.test_serve_reads import _Served

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HELD_S = 0.5


class _Hinge(_Served):
    def __init__(self, tmp_path):
        folder = str(tmp_path / "Hinge")
        shutil.copytree(os.path.join(ROOT, "examples", "documents", "hinge"), folder)
        self.session = DocumentSession(folder, spares=0)
        self.server = SV.make_server(self.session, 0)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        assert self.server.wait_started(30)
        self.doc = self.server.docs[self.session.id]

    def outputs(self, tab):
        status, body = self.request("GET", f"/tabs/{tab}/outputs")
        assert status == 200, body[:300]
        return wire.from_wire(body)

    def connectors(self):
        """The ids of the connectors the Assembly's instances offer, as a read of its outputs gives them."""
        return sorted(c.id for i in self.outputs("T2").instances for c in i.connectors)

    def while_held(self, read):
        """`read()` made while another call holds the session lock for HELD_S; (its result, seconds it took)."""
        self.doc.lock.acquire()
        timer = threading.Timer(HELD_S, self.doc.lock.release)
        timer.start()
        try:
            t0 = time.perf_counter()
            return read(), time.perf_counter() - t0
        finally:
            timer.join()

    def add_connector(self, owner, fid, name):
        """What web/e2e/s10_connectors.spec.ts posts: a Mate connector at the origin of part `owner` of T1."""
        params = {"name": name, "ref": {"origin": True}, "kind": "face", "click": None, "snap": None, "x_ref": None,
                  "flip": False, "owner": owner}
        status, body = self.request("POST", "/tabs/T1/edit", {"op": "add_feature", "feature": {
            "id": fid, "type": "mate_connector", "name": name, "suppressed": False, "params": params}})
        assert status == 200, body[:300]
        return json.loads(body)["rebuilt"]


@pytest.fixture
def hinge(tmp_path):
    s = _Hinge(tmp_path)
    try:
        yield s
    finally:
        s.close()


def test_the_tabs_that_consume_a_tab_are_its_consumers(hinge):
    assert hinge.session.consumers(["T1"]) == {"T2"}
    assert hinge.session.consumers(["T2"]) == set()
    assert hinge.session.consumers(["T1", "T2"]) == set()


def test_a_read_of_a_consumer_after_an_edit_is_not_what_was_published_before_it(hinge):
    assert hinge.connectors() == []                          # read once, so T2 is published
    revision = hinge.outputs("T2").revision
    got, took = hinge.while_held(hinge.connectors)
    assert got == [] and took < HELD_S / 2, (got, took)      # nothing changed: the published outputs, at once
    # the case this file is for: neither edit rebuilds T2, and its revision stays
    assert hinge.add_connector("F2/1", "F90", "Top") == ["T1"]
    assert hinge.add_connector("F4/1", "F91", "Hub") == ["T1"]
    got, _ = hinge.while_held(hinge.connectors)
    assert got == ["F90", "F91"], got
    assert hinge.outputs("T2").revision == revision
    got, took = hinge.while_held(hinge.connectors)           # that read published T2 again
    assert got == ["F90", "F91"] and took < HELD_S / 2, (got, took)


def test_an_edit_of_a_consumer_leaves_its_upstream_published(hinge):
    revision = hinge.outputs("T1").revision
    instance = hinge.outputs("T2").instances[0].id
    status, body = hinge.request("POST", "/tabs/T2/edit", {"op": "add_origin_connector", "instance": instance})
    assert status == 200 and json.loads(body)["rebuilt"] == ["T2"], body[:300]
    out, took = hinge.while_held(lambda: hinge.outputs("T1"))
    assert out.revision == revision and took < HELD_S / 2, took
