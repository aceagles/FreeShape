"""The merge routes (freeshape/hosted/merge_routes.py, I3.3), through `serve --hosted` on the Hosted fixture of
test_serve_hosted. The dev person ("Dev") owns the Bracket; Bob has an edit grant. `alt` is merged into `main`."""
import json

from freeshape.hosted import db
from test_serve import Served
from test_serve_hosted import hosted  # noqa: F401  (hosted is a fixture)

BOB, VIEWER = "bob@example.test", "viewer@example.test"
AS_BOB = {"X-Dev-Person": BOB, "X-Client-Id": "bbbbbbbb1"}
AS_VIEWER = {"X-Dev-Person": VIEWER}


def _post(h, path, body=None, headers=None):
    status, raw = h.request("POST", f"/documents/{h.document}{path}", headers, body)
    return status, json.loads(raw)


def _start(h):
    h.start()
    h.grant(BOB, "edit")
    assert _post(h, "/open")[0] == 200
    status, body = h.request("POST", f"/documents/{h.document}/workspaces", None, {"name": "alt"})
    assert status == 201, body
    assert _post(h, "/open?workspace=alt")[0] == 200


def _edit(h, workspace, op):
    status, body = _post(h, f"/tabs/T1/edit?workspace={workspace}", op)
    assert status == 200, body


def _set(feature, key, value):
    return {"op": "set_param", "feature": feature, "key": key, "value": value}


def _preview(h, headers=None, source="alt", target="main"):
    return _post(h, "/merge/preview", {"source": source, "target": target}, headers)


def _apply(h, plan, headers=None, source="alt", target="main"):
    return _post(h, "/merge", {"source": source, "target": target, "plan": plan}, headers)


def _add_variable(h, workspace, name):
    _edit(h, workspace, {"op": "add_feature", "feature": {"type": "variable", "name": name,
                                                          "params": {"name": name, "expr": "1"}}})


def test_preview_then_apply_reports_the_merge_and_the_same_hash_is_then_stale(hosted):
    _start(hosted)
    for op in (_set("F2", "depth", 20.0), _set("F8", "distance", 3.0), _set("F5", "diameter", 8.0)):
        _edit(hosted, "alt", op)
    _edit(hosted, "main", _set("F2", "depth", 15.0))
    _edit(hosted, "main", {"op": "delete_features", "ids": ["F8"]})
    _add_variable(hosted, "alt", "a")                                   # a whole feature the merge adds
    rows = hosted.microversions()

    status, got = _preview(hosted)
    assert status == 200, got
    assert set(got) == {"base", "up_to_date", "changes", "clashes", "skips", "rekeyed", "claimed", "plan"}
    assert got["base"] and got["up_to_date"] is False and got["claimed"] == [] and len(got["plan"]) == 64
    where = {"tab", "tab_name", "feature", "feature_name", "key"}
    assert all(set(c) == where | {"action", "value"} for c in got["changes"])
    values = {(c["feature"], tuple(c["key"] or ())): c["value"] for c in got["changes"]}
    assert values["F2", ("params", "depth")] == 20.0 and values["F5", ("params", "diameter")] == 8.0
    (added,) = [c for c in got["changes"] if c["action"] == "add"]      # a whole feature: its plain settings only
    assert set(added["value"]) == {"params"} and added["value"]["params"]["expr"] == "1"
    (clash,) = got["clashes"]
    assert set(clash) == where | {"base", "target", "source"}
    assert (clash["feature"], clash["base"], clash["target"], clash["source"]) == ("F2", 40.0, 15.0, 20.0)
    assert got["skips"] and all(set(s) == where | {"reason", "message"} for s in got["skips"])
    assert {(s["feature"], s["reason"]) for s in got["skips"]} == {("F8", "deleted")}
    assert got["rekeyed"] == []                       # new ids carry a suffix, so the two sides never collide
    assert hosted.microversions() == rows, "a preview writes nothing"

    status, report = _apply(hosted, got["plan"])
    assert status == 200, report
    assert set(report) == {"microversion", "applied", "clashes", "skipped", "failed"}
    assert report["microversion"] and report["failed"] == []
    assert report["clashes"] == got["clashes"] and report["skipped"] == got["skips"]
    assert all(set(a) == {"tab", "op", "feature"} for a in report["applied"]) and report["applied"]
    assert hosted.microversions() == rows + 1
    assert _apply(hosted, got["plan"]) == (409, {"error": "stale"})
    assert hosted.microversions() == rows + 1


def test_a_viewer_may_preview_but_not_apply_and_bad_requests_are_400(hosted):
    _start(hosted)
    hosted.grant(VIEWER, "view")
    status, got = _preview(hosted, AS_VIEWER)
    assert status == 200 and got["up_to_date"] is True and got["changes"] == [], got
    rows = hosted.microversions()
    assert _apply(hosted, got["plan"], AS_VIEWER)[0] == 403
    status, report = _apply(hosted, got["plan"])
    assert status == 200 and report["microversion"] is None and report["applied"] == [], report
    for source, target in (("main", "main"), ("nowhere", "main"), ("alt", "nowhere"), ("a b", "main")):
        assert _preview(hosted, source=source, target=target)[0] == 400, (source, target)
        assert _apply(hosted, got["plan"], source=source, target=target)[0] == 400, (source, target)
    for body in ({}, {"source": "alt"}, {"source": "alt", "target": 3}, {"source": "alt", "target": "main", "x": "y"}):
        assert _post(hosted, "/merge/preview", body)[0] == 400, body
        assert _post(hosted, "/merge", body)[0] == 400, body
    assert _post(hosted, "/merge", {"source": "alt", "target": "main"})[0] == 400      # no plan
    assert hosted.microversions() == rows


def test_a_claim_is_listed_by_the_preview_and_refuses_the_apply_by_name(hosted):
    _start(hosted)
    _edit(hosted, "alt", _set("F2", "depth", 20.0))
    assert _post(hosted, "/tabs/T1/features/F2/dialog", {}, AS_BOB)[0] == 201
    status, got = _preview(hosted)
    assert status == 200, got
    (holder,) = got["claimed"]
    assert set(holder) == {"person", "name"} and holder["name"] == "bob"
    rows = hosted.microversions()
    assert _apply(hosted, got["plan"]) == (409, {"error": "claimed", "holders": got["claimed"]})
    assert hosted.microversions() == rows


def test_a_closed_target_is_merged_into(hosted):
    _start(hosted)
    _edit(hosted, "alt", _set("F2", "depth", 20.0))
    assert _post(hosted, "/close")[0] == 200
    status, got = _preview(hosted)
    assert status == 200, got
    status, report = _apply(hosted, got["plan"])
    assert status == 200 and report["microversion"], report
    with db.connect(hosted.dsn) as conn:
        head = conn.execute("SELECT head FROM workspace WHERE document = %s AND name = 'main'",
                            (hosted.document,)).fetchone()[0]
    assert str(head) == report["microversion"]


def test_folder_mode_has_no_merge_routes(tmp_path):
    served = Served(str(tmp_path / "Doc"))
    try:
        for path in ("/documents/x/merge", "/documents/x/merge/preview"):
            assert served.request("POST", path, {"source": "alt", "target": "main"})[0] == 404, path
    finally:
        served.close()
