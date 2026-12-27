"""`serve --hosted` tab-list routes (I1.11): adding a tab of each kind, renaming and deleting a tab each record one
Microversion, the new tab ids follow the hosted id policy, and a reopened Document shows the tab list as left."""
import json
import re
import uuid

from freeshape.hosted import db
from test_serve_hosted import hosted  # noqa: F401  (hosted is a fixture)

TAB_ID = re.compile(r"^T\d+-[a-z2-7]{4}$")


def _ops(h):
    """[(summary, ops)] of the Document's Microversions, oldest first."""
    with db.connect(h.dsn) as conn:
        return [(r[0], r[1]) for r in conn.execute(
            "SELECT summary, ops FROM microversion WHERE document = %s ORDER BY created", (h.document,)).fetchall()]


def _tabs(h, doc):
    status, body = h.request("GET", f"/documents/{doc}/tabs")
    assert status == 200, body
    return [(t["id"], t["kind"], t["name"]) for t in json.loads(body)["tabs"]]


def test_add_rename_delete_each_record_one_microversion_and_survive_a_reopen(hosted):
    hosted.start()
    doc = str(hosted.document)
    assert hosted.request("POST", f"/documents/{doc}/open")[0] == 200
    before = hosted.microversions()
    added = {}
    for kind in ("studio", "assembly", "variables", "drawing"):
        status, body = hosted.request("POST", f"/documents/{doc}/tabs", body={"kind": kind, "name": f"New {kind}"})
        assert status == 201, body
        added[kind] = json.loads(body)["tab"]["id"]
        assert TAB_ID.match(added[kind]), added
    assert hosted.microversions() == before + 4
    ops = [o[0] for _, o in _ops(hosted)[-4:]]
    assert [o["op"] for o in ops] == ["add_tab"] * 4
    assert [o["tab"] for o in ops] == list(added.values()) and [o["kind"] for o in ops] == list(added)
    assert all(re.fullmatch(r"[0-9a-f]{64}", o["manifest"]) for o in ops)

    status, body = hosted.request("POST", f"/documents/{doc}/tabs/{added['studio']}/rename", body={"name": "Renamed"})
    assert status == 200, body
    assert hosted.microversions() == before + 5
    op = _ops(hosted)[-1][1][0]
    assert op["op"] == "rename_tab" and op["tab"] == added["studio"] and op["name"] == "Renamed"

    status, body = hosted.request("DELETE", f"/documents/{doc}/tabs/{added['drawing']}")
    assert status == 200, body
    assert hosted.microversions() == before + 6
    op = _ops(hosted)[-1][1][0]
    assert op["op"] == "delete_tab" and op["tab"] == added["drawing"]

    left = _tabs(hosted, doc)
    assert [t[0] for t in left][1:] == [added["studio"], added["assembly"], added["variables"]]
    assert (added["studio"], "studio", "Renamed") in left
    assert hosted.request("POST", f"/documents/{doc}/close")[0] == 200
    assert hosted.request("POST", f"/documents/{doc}/open")[0] == 200
    assert _tabs(hosted, doc) == left
    assert hosted.microversions() == before + 6


SKETCH = {"id": "F1-aaaa", "type": "sketch", "name": "Box", "suppressed": False, "params": {
    "plane": {"kind": "std", "name": "Front"},
    "sketch": {"points": {"origin": [0.0, 0.0], "p2": [10.0, 0.0], "p3": [10.0, 5.0]},
               "entities": {"l1": {"type": "line", "p1": "origin", "p2": "p2", "construction": False},
                            "l2": {"type": "line", "p1": "p2", "p2": "p3", "construction": False}},
               "constraints": []}}}


def test_a_new_tab_and_an_edit_in_it_survive_close_and_reopen(hosted):
    hosted.start()
    doc = str(hosted.document)
    assert hosted.request("POST", f"/documents/{doc}/open")[0] == 200
    status, body = hosted.request("POST", f"/documents/{doc}/tabs", body={"kind": "studio", "name": "Fresh"})
    assert status == 201, body
    tab = json.loads(body)["tab"]["id"]
    status, body = hosted.request("POST", f"/documents/{doc}/tabs/{tab}/edit",
                                  body={"op": "add_feature", "feature": SKETCH})
    assert status == 200, body
    status, before = hosted.request("GET", f"/documents/{doc}/tabs/{tab}/outputs")
    assert status == 200
    listed = _tabs(hosted, doc)
    assert (tab, "studio", "Fresh") in listed
    assert hosted.request("POST", f"/documents/{doc}/close")[0] == 200
    assert hosted.request("POST", f"/documents/{doc}/open")[0] == 200
    assert _tabs(hosted, doc) == listed
    status, after = hosted.request("GET", f"/documents/{doc}/tabs/{tab}/outputs")
    assert status == 200
    from test_serve_hosted_many import _model
    assert _model(after) == _model(before)
