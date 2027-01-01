"""Versions of a hosted Document (hosted-versions I1.2): GET and POST /documents/<id>/versions, GET one, and
open?at=v:<id>. Runs serve in dev identity mode on the Hosted fixture of test_serve_hosted: its Bracket is owned by
the dev person (named Dev), who makes the requests that carry no X-Dev-Person."""
import json
import uuid
from datetime import datetime, timezone

from freeshape.engine import wire
from freeshape.hosted import db
from test_serve_hosted import hosted  # noqa: F401  (hosted is a fixture)

BOB = {"X-Dev-Person": "bob@example.test"}
EDIT = {"op": "set_param", "feature": "F5", "key": "diameter"}


def call(h, method, path, who=None, body=None):
    status, raw = h.request(method, path, who, body)
    return status, json.loads(raw)


def _open(h):
    doc = str(h.document)
    status, out = call(h, "POST", f"/documents/{doc}/open")
    assert status == 200, out
    return doc


def _edit(h, doc, value):
    status, out = call(h, "POST", f"/documents/{doc}/tabs/T1/edit", body={**EDIT, "value": value})
    assert status == 200, out


def _parts(h, doc, workspace="main"):
    """{part id: mesh key} of the Part Studio; a mesh key is a hash of the part's geometry."""
    status, raw = h.request("GET", f"/documents/{doc}/tabs/T1/display?workspace={workspace}")
    assert status == 200, raw
    return {p.id: p.mesh for p in wire.from_wire(raw).parts}


def _head(h):
    with db.connect(h.dsn) as conn:
        return str(conn.execute("SELECT head FROM workspace WHERE document = %s AND name = 'main'",
                                (h.document,)).fetchone()[0])


def _versions(doc):
    return f"/documents/{doc}/versions"


def test_a_version_names_the_head_and_its_name_is_used_once(hosted):
    hosted.start()
    doc = _open(hosted)
    assert call(hosted, "GET", _versions(doc)) == (200, {"versions": []})
    _edit(hosted, doc, 7.0)
    _edit(hosted, doc, 7.5)
    status, v1 = call(hosted, "POST", _versions(doc), body={"name": " v1 ", "note": "first"})
    assert status == 201, v1
    assert set(v1) == {"id", "name", "note", "person", "created", "microversion", "workspace"}
    assert (v1["name"], v1["note"], v1["person"], v1["workspace"]) == ("v1", "first", "Dev", "main")
    assert v1["microversion"] == _head(hosted)
    assert call(hosted, "GET", _versions(doc)) == (200, {"versions": [v1]})
    assert call(hosted, "GET", f"{_versions(doc)}/{v1['id']}") == (200, v1)
    assert call(hosted, "POST", _versions(doc), body={"name": "v1"})[0] == 409
    _edit(hosted, doc, 8.0)
    status, v2 = call(hosted, "POST", _versions(doc), body={"name": "v2"})
    assert status == 201 and v2["note"] == "" and v2["microversion"] != v1["microversion"], v2
    assert call(hosted, "GET", _versions(doc)) == (200, {"versions": [v1, v2]})       # oldest first


def test_bad_names_and_unknown_things_are_refused_and_change_nothing(hosted):
    hosted.start()
    doc = _open(hosted)
    for body in ({}, {"name": ""}, {"name": "   "}, {"name": "x" * 101}, {"name": 7}, {"name": "a\nb"},
                 {"name": "v", "note": 3}, {"name": "v", "note": "\0"}, {"name": "v", "workspace": 1}):
        status, out = call(hosted, "POST", _versions(doc), body=body)
        assert status == 400, (body, status, out)
    assert call(hosted, "POST", _versions(doc), body={"name": "v", "workspace": "nope"})[0] == 404
    assert call(hosted, "GET", f"{_versions(doc)}/{uuid.uuid4()}")[0] == 404
    assert call(hosted, "GET", f"{_versions(doc)}/nonsense")[0] == 404
    assert call(hosted, "GET", _versions(doc)) == (200, {"versions": []})
    assert call(hosted, "POST", _versions(doc), body={"name": "x" * 100})[0] == 201


def test_a_viewer_lists_but_may_not_create_and_a_stranger_sees_nothing(hosted):
    hosted.start()
    doc = _open(hosted)
    v1 = call(hosted, "POST", _versions(doc), body={"name": "v1"})[1]
    assert call(hosted, "GET", _versions(doc), BOB)[0] == 404
    assert call(hosted, "GET", f"{_versions(doc)}/{v1['id']}", BOB)[0] == 404
    hosted.grant("bob@example.test", "view")
    assert call(hosted, "GET", _versions(doc), BOB) == (200, {"versions": [v1]})
    assert call(hosted, "GET", f"{_versions(doc)}/{v1['id']}", BOB) == (200, v1)
    assert call(hosted, "POST", _versions(doc), BOB, {"name": "v2"})[0] == 403
    assert call(hosted, "GET", _versions(doc)) == (200, {"versions": [v1]})


def test_an_imported_version_lists_with_person_import(hosted):
    hosted.start()
    doc = str(hosted.document)
    when = datetime(2020, 1, 2, tzinfo=timezone.utc)
    vid = uuid.uuid4()
    with db.connect(hosted.dsn) as conn:                     # as hosted/importer.py writes a tag: no person
        conn.execute("INSERT INTO version (id, document, workspace, name, note, microversion, person, created) "
                     "SELECT %s, document, id, 'old', '', head, NULL, %s FROM workspace WHERE document = %s",
                     (vid, when, hosted.document))
        conn.commit()
    status, out = call(hosted, "GET", _versions(doc))
    assert status == 200, out
    assert [(v["id"], v["name"], v["person"], v["created"]) for v in out["versions"]] \
        == [(str(vid), "old", "import", when.timestamp())]


def test_a_version_keeps_its_display_when_the_head_moves(hosted):
    hosted.start()
    doc = _open(hosted)
    _parts(hosted, doc)                                      # builds and stores the head's display
    v1 = call(hosted, "POST", _versions(doc), body={"name": "v1"})[1]
    _edit(hosted, doc, 9.0)
    _parts(hosted, doc)
    with db.connect(hosted.dsn) as conn:
        kept = conn.execute("SELECT count(*) FROM display_manifest WHERE microversion = %s AND pinned",
                            (v1["microversion"],)).fetchone()[0]
    assert kept == 1


def test_open_at_a_version_shows_its_parts_after_later_edits(hosted):
    hosted.start()
    doc = _open(hosted)
    _edit(hosted, doc, 7.0)
    _edit(hosted, doc, 7.5)
    then = _parts(hosted, doc)
    v1 = call(hosted, "POST", _versions(doc), body={"name": "v1"})[1]
    _edit(hosted, doc, 8.5)
    _edit(hosted, doc, 9.5)
    assert _parts(hosted, doc) != then
    status, out = call(hosted, "POST", f"/documents/{doc}/open?at=v:{v1['id']}")
    assert status == 200, out
    assert out["at"] == v1["microversion"]
    assert _parts(hosted, doc, out["workspace"]) == then
