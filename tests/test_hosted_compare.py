"""GET /documents/<id>/compare (hosted-versions I3.4) on the Hosted fixture of test_serve_hosted, whose Bracket is
owned by the dev person (named Dev)."""
import uuid

from test_hosted_versions_api import BOB, _head, _open, call
from test_serve_hosted import hosted  # noqa: F401  (hosted is a fixture)


def _edit(h, doc, body, workspace="main"):
    status, out = call(h, "POST", f"/documents/{doc}/tabs/T1/edit?workspace={workspace}", body=body)
    assert status == 200, out


def _compare(h, doc, old, new, who=None):
    return call(h, "GET", f"/documents/{doc}/compare?old={old}&new={new}", who)


FILLET = {"type": "fillet", "name": "Fillet 2", "suppressed": False, "params": {"edges": [], "radius": 1.0}}


def _v1_then_changes(h):
    """Name v1, then on main change Extrude 1's depth, add a Fillet and delete the Slot cut Extrude."""
    h.start()
    doc = _open(h)
    status, v1 = call(h, "POST", f"/documents/{doc}/versions", body={"name": "v1"})
    assert status == 201, v1
    first = _head(h)
    _edit(h, doc, {"op": "set_param", "feature": "F2", "key": "depth", "value": 55.0})
    _edit(h, doc, {"op": "add_feature", "feature": FILLET})
    _edit(h, doc, {"op": "delete_features", "ids": ["F7"]})
    return doc, v1, first


def _changes(row):
    return sorted((f["kind"], f["name"]) for f in row["features"])


def test_compare_a_version_with_the_head_says_what_changed(hosted):
    doc, v1, _ = _v1_then_changes(hosted)
    before = hosted.microversions()
    status, out = _compare(hosted, doc, f"v:{v1['id']}", "w:main")
    assert status == 200, out
    assert set(out) == {"tabs", "old_label", "new_label"}
    assert (out["old_label"], out["new_label"]) == ("v1", "main")
    [row] = out["tabs"]
    assert (row["id"], row["status"]) == ("T1", "changed")
    assert "old" not in row and "new" not in row
    assert _changes(row) == [("added", "Fillet 2"), ("changed", "Extrude 1"), ("removed", "Slot cut")]
    changed = next(f for f in row["features"] if f["kind"] == "changed")
    assert changed["lines"] == ["Depth: 40 mm → 55 mm"]
    assert hosted.microversions() == before


def test_a_microversion_and_a_workspace_by_id_are_refs_too(hosted):
    doc, v1, first = _v1_then_changes(hosted)
    status, alt = call(hosted, "POST", f"/documents/{doc}/workspaces",
                       body={"name": "alt", "from": {"version": v1["id"]}})
    assert status == 201, alt
    status, out = _compare(hosted, doc, f"m:{first}", f"w:{alt['id']}")
    assert status == 200, out
    assert (out["old_label"], out["new_label"]) == (first, "alt")
    assert [(r["status"], r["features"]) for r in out["tabs"]] == [("same", [])]
    assert _compare(hosted, doc, "w:alt", "w:main")[1] == {**_compare(hosted, doc, f"v:{v1['id']}", "w:main")[1],
                                                           "old_label": "alt"}


def test_an_unknown_ref_is_404_and_a_missing_one_400(hosted):
    hosted.start()
    doc = _open(hosted)
    nobody = uuid.uuid4()
    for ref in (f"v:{nobody}", f"m:{nobody}", f"w:{nobody}", "w:nope", "v:x", "m:x", "w:", "w:%00", "x:main", "main"):
        assert _compare(hosted, doc, ref, "w:main")[0] == 404, ref
        assert _compare(hosted, doc, "w:main", ref)[0] == 404, ref
    assert call(hosted, "GET", f"/documents/{doc}/compare?new=w:main")[0] == 400
    assert call(hosted, "GET", f"/documents/{doc}/compare?old=w:main")[0] == 400


def test_compare_needs_view_on_the_document(hosted):
    hosted.start()
    doc = _open(hosted)
    assert _compare(hosted, doc, "w:main", "w:main", BOB)[0] == 404
    hosted.grant("bob@example.test", "view")
    assert _compare(hosted, doc, "w:main", "w:main", BOB)[0] == 200


def test_comparing_opens_no_session(hosted):
    hosted.start()
    doc = str(hosted.document)
    assert _compare(hosted, doc, "w:main", "w:main")[0] == 200
    status, out = call(hosted, "GET", f"/documents/{doc}/tabs/T1/outputs")
    assert status == 409 and "open" in out["error"], (status, out)
