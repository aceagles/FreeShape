"""Hosted dialog accept (I3.3): accepting an existing feature's dialog sends one set_param per changed key (plus
rename_feature and set_suppressed), committed as one Microversion; a type change falls back to replace_feature.
Runs `serve --hosted` on the fixtures of test_serve_hosted. Pure diff cases need no services."""
import functools
import json
import uuid

import pytest

from freeshape.hosted import db
from freeshape.hosted.blobs import ObjectBlobStore
from freeshape.hosted.store_pg import PostgresStore
from freeshape.hosted.diff import dialog_edits
from test_serve_hosted import hosted  # noqa: F401  (hosted is a fixture)

CLIENT = "client-aaaa1111"
OTHER = "client-bbbb2222"
EXTRUDE = {"id": "F2", "type": "extrude", "name": "Extrude 1", "suppressed": False,
           "params": {"depth": 40.0, "flip": False, "end": "blind", "nested": {"a": 1, "b": [1, 2]}}}


def _ops(h):
    """[(summary, ops)] of the Document's Microversions, oldest first."""
    with db.connect(h.dsn) as conn:
        rows = conn.execute("SELECT summary, ops FROM microversion WHERE document = %s ORDER BY created",
                            (uuid.UUID(str(h.document)),)).fetchall()
    return [(s, o if not isinstance(o, str) else json.loads(o)) for s, o in rows]


def _call(h, verb, path, body=None, client=CLIENT):
    status, raw = h.request("POST", path, {"X-Client-Id": client}, body or {})
    return status, json.loads(raw) if raw[:1] in (b"{", b"[") else raw


def _open_dialog(h, doc, client=CLIENT):
    status, got = _call(h, "open", f"/documents/{doc}/tabs/T1/features/F2/dialog", client=client)
    assert status == 201, got
    return got["dialog"]


def _accept(h, doc, did, client=CLIENT):
    status, got = _call(h, "accept", f"/documents/{doc}/tabs/T1/dialog/{did}/accept", client=client)
    assert status == 200, got
    return got


def _update(h, doc, did, values, client=CLIENT):
    status, got = _call(h, "update", f"/documents/{doc}/tabs/T1/dialog/{did}/update", {"values": values}, client)
    assert status == 200, (got, values)


def _open_doc(h):
    h.start()
    doc = str(h.document)
    assert h.request("POST", f"/documents/{doc}/open")[0] == 200
    return doc


def _edit(h, doc, edit, client=OTHER):
    status, raw = h.request("POST", f"/documents/{doc}/tabs/T1/edit", {"X-Client-Id": client}, edit)
    assert status == 200, raw


def _features(h):
    """{id: feature} of tab T1 as the database's head holds it."""
    s3 = h.s3
    store = PostgresStore(functools.partial(db.connect, h.dsn),
                          ObjectBlobStore(s3.url, s3.bucket, s3.access_key, s3.secret_key), h.document)
    try:
        return {f["id"]: f for f in json.loads(bytes(store.read_tab("T1")).decode("utf-8"))["features"]}
    finally:
        store.close()


def _feature(h, doc, fid):
    return _features(h)[fid]


def test_a_depth_change_sends_one_set_param_and_one_microversion_with_one_op(hosted):
    doc = _open_doc(hosted)
    before = len(_ops(hosted))
    did = _open_dialog(hosted, doc)
    _update(hosted, doc, did, {"depth": "13"})
    _accept(hosted, doc, did)
    rows = _ops(hosted)
    assert len(rows) == before + 1
    summary, ops = rows[-1]
    assert [o["op"] for o in ops] == ["set_param"]
    assert ops[0]["key"] == "depth" and ops[0]["feature"] == "F2" and ops[0]["value"] == 13
    assert summary.startswith("set_param")


def test_a_change_made_elsewhere_while_the_dialog_was_open_survives_the_accept(hosted):
    doc = _open_doc(hosted)
    did = _open_dialog(hosted, doc)
    _edit(hosted, doc, {"op": "set_param", "feature": "F2", "key": "flip", "value": True})
    _update(hosted, doc, did, {"depth": "13"})
    _accept(hosted, doc, did)
    ops = _ops(hosted)
    assert [[o["key"] for o in ops_] for _, ops_ in ops[-2:]] == [["flip"], ["depth"]]
    params = _feature(hosted, doc, "F2")["params"]
    assert params["flip"] is True and params["depth"] == 13


def test_a_param_and_the_name_make_one_microversion_with_two_ops(hosted):
    doc = _open_doc(hosted)
    _edit(hosted, doc, {"op": "add_feature", "feature": {"type": "variable", "name": "#w = 1", "suppressed": False,
                                                          "params": {"name": "w", "expr": "1"}}})
    fid = next(f["id"] for f in _features(hosted).values() if f["type"] == "variable" and f["params"]["name"] == "w")
    before = len(_ops(hosted))
    status, got = _call(hosted, "open", f"/documents/{doc}/tabs/T1/features/{fid}/dialog")
    assert status == 201, got
    _update(hosted, doc, got["dialog"], {"expr": "2"})
    _accept(hosted, doc, got["dialog"])
    rows = _ops(hosted)
    assert len(rows) == before + 1
    ops = rows[-1][1]
    assert [o["op"] for o in ops] == ["set_param", "rename_feature"]
    assert ops[0]["key"] == "expr" and ops[1]["name"] == "#w = 2"
    assert _feature(hosted, doc, fid)["name"] == "#w = 2"


def test_dialog_edits_pure_cases():
    a = dict(EXTRUDE)
    assert dialog_edits("F2", a, dict(a)) == []
    b = {**a, "name": "Boss", "params": {**a["params"], "depth": 13.0}}
    assert dialog_edits("F2", a, b) == [{"op": "set_param", "feature": "F2", "key": "depth", "value": 13.0},
                                        {"op": "rename_feature", "feature": "F2", "name": "Boss"}]
    c = {**a, "suppressed": True, "params": {**a["params"], "nested": {"a": 2, "b": [1, 2]}}}
    assert dialog_edits("F2", a, c) == [{"op": "set_param", "feature": "F2", "key": ["nested", "a"], "value": 2},
                                        {"op": "set_suppressed", "feature": "F2", "value": True}]
    assert dialog_edits("F2", a, {**a, "type": "revolve"}) is None                   # replace_feature instead
    assert dialog_edits("F2", a, {**a, "params": {"depth": 40.0}}) is None          # a removed key
    assert dialog_edits("F2", a, {**a, "extra": 1}) is None                          # an unknown top-level key
    assert dialog_edits("F2", a, {**a, "params": {**a["params"], "depth": 1}})[0]["value"] == 1
