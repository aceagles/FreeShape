"""Workspaces over HTTP (hosted-versions I2.1, freeshape/hosted/workspaces.py): list, branch from a Version or a
Microversion, rename, delete. Serve runs in dev identity mode on the Hosted fixture of test_serve_hosted, whose owner
makes the requests that carry no X-Dev-Person."""
import functools
import http.client
import json
import uuid

from freeshape.hosted import db
from freeshape.hosted.blobs import ObjectBlobStore
from freeshape.hosted.resolver import HostedResolver
from test_serve_hosted import hosted  # noqa: F401  (hosted is a fixture)

VIEWER = {"X-Dev-Person": "viewer@example.test"}


def _call(h, method, path, body=None, headers=None):
    """(status, reply JSON); sends `body` as JSON with any method, which `Hosted.request` does only for POST."""
    c = http.client.HTTPConnection("127.0.0.1", h.port, timeout=60)
    try:
        headers = dict(headers or {})
        if body is not None:
            headers["Content-Type"] = "application/json"
        c.request(method, f"/documents/{h.document}{path}", body=None if body is None else json.dumps(body),
                  headers=headers)
        r = c.getresponse()
        return r.status, json.loads(r.read())
    finally:
        c.close()


def _list(h, headers=None):
    status, body = _call(h, "GET", "/workspaces", headers=headers)
    assert status == 200, body
    return {w["name"]: w for w in body["workspaces"]}


def _make(h, name, source=None, headers=None):
    body = {"name": name} if source is None else {"name": name, "from": source}
    return _call(h, "POST", "/workspaces", body, headers)


def _edit(h, value, workspace="main"):
    status, body = _call(h, "POST", f"/tabs/T1/edit?workspace={workspace}",
                         {"op": "set_param", "feature": "F2", "key": "depth", "value": value})
    assert status == 200, body


def _open(h, workspace="main"):
    status, body = _call(h, "POST", f"/open?workspace={workspace}", {})
    assert status == 200, body


def _version(h, name, workspace="main"):
    status, body = _call(h, "POST", "/versions", {"name": name, "workspace": workspace})
    assert status == 201, body
    return body


def _sql(h, query, *args):
    with db.connect(h.dsn) as conn:
        cur = conn.execute(query, args)
        rows = cur.fetchall() if cur.description else None
        conn.commit()
        return rows


def test_a_workspace_from_a_version_or_a_microversion_has_it_as_head_and_writes_none(hosted):
    hosted.start()
    _open(hosted)
    first = _list(hosted)["main"]["head"]
    v1 = _version(hosted, "v1")
    _edit(hosted, 13)
    head = _list(hosted)["main"]["head"]
    assert head != first == v1["microversion"]
    before = hosted.microversions()

    status, from_version = _make(hosted, "from-v1", {"version": v1["id"]})
    assert status == 201, from_version
    assert from_version["head"] == from_version["from"] == first and from_version["person"] == "Dev"
    status, from_mv = _make(hosted, "from-mv", {"microversion": head})
    assert status == 201 and from_mv["head"] == from_mv["from"] == head, from_mv
    status, from_main = _make(hosted, "from-main")
    assert status == 201 and from_main["head"] == head, from_main
    assert hosted.microversions() == before

    listed = _list(hosted)
    assert list(listed) == ["main", "from-v1", "from-mv", "from-main"]
    assert listed["from-v1"] == from_version and listed["main"]["from"] is None


def test_branch_points_and_names_that_cannot_be_used_are_refused(hosted):
    hosted.start()
    other = _call(hosted, "GET", "/workspaces")[1]["workspaces"][0]
    for source in ({"microversion": str(uuid.uuid4())}, {"microversion": "junk"}, {"version": str(uuid.uuid4())}):
        assert _make(hosted, "alt", source)[0] == 404, source
    status, body = hosted.request("POST", "/documents", body={"name": "Other"})
    assert status == 201, body
    theirs = _sql(hosted, "SELECT head FROM workspace WHERE document = %s", json.loads(body)["id"])[0][0]
    assert _make(hosted, "alt", {"microversion": str(theirs)})[0] == 404         # of another Document
    for source in ({}, {"version": "a", "microversion": "b"}, {"tag": "v1"}, "v1"):
        assert _make(hosted, "alt", source)[0] == 400, source
    for name in ("", "a b", "x" * 65, "@abc", 7, None):
        assert _call(hosted, "POST", "/workspaces", {"name": name})[0] == 400, name
    assert _make(hosted, "alt")[0] == 201
    assert _make(hosted, "alt")[0] == 409
    assert _make(hosted, "main")[0] == 409
    assert list(_list(hosted)) == ["main", "alt"] and _list(hosted)["main"] == other


def test_main_is_kept_and_rename_and_delete_refuse_what_they_should(hosted):
    hosted.start()
    main = _list(hosted)["main"]["id"]
    assert _call(hosted, "DELETE", f"/workspaces/{main}")[0] == 400
    assert _call(hosted, "PATCH", f"/workspaces/{main}", {"name": "trunk"})[0] == 400
    alt = _make(hosted, "alt")[1]["id"]
    _make(hosted, "beta")
    assert _call(hosted, "PATCH", f"/workspaces/{alt}", {"name": "beta"})[0] == 409
    assert _call(hosted, "PATCH", f"/workspaces/{alt}", {"name": "main"})[0] == 409
    assert _call(hosted, "PATCH", f"/workspaces/{alt}", {"name": "a/b"})[0] == 400
    for unknown in (str(uuid.uuid4()), "junk"):
        assert _call(hosted, "DELETE", f"/workspaces/{unknown}")[0] == 404
        assert _call(hosted, "PATCH", f"/workspaces/{unknown}", {"name": "z"})[0] == 404
    status, body = _call(hosted, "PATCH", f"/workspaces/{alt}", {"name": "gamma"})
    assert status == 200 and body["name"] == "gamma" and body["id"] == alt, body
    assert list(_list(hosted)) == ["main", "gamma", "beta"]
    assert _call(hosted, "POST", "/open?workspace=alt", {})[0] == 404
    _open(hosted, "gamma")


def test_a_view_only_person_lists_but_may_not_create_rename_or_delete(hosted):
    hosted.start()
    alt = _make(hosted, "alt")[1]["id"]
    assert _call(hosted, "GET", "/workspaces", headers=VIEWER)[0] == 404
    hosted.grant(VIEWER["X-Dev-Person"], "view")
    assert list(_list(hosted, VIEWER)) == ["main", "alt"]
    assert _make(hosted, "mine", headers=VIEWER)[0] == 403
    assert _call(hosted, "PATCH", f"/workspaces/{alt}", {"name": "mine"}, VIEWER)[0] == 403
    assert _call(hosted, "DELETE", f"/workspaces/{alt}", headers=VIEWER)[0] == 403
    assert list(_list(hosted)) == ["main", "alt"]
    hosted.grant(VIEWER["X-Dev-Person"], "edit")
    status, body = _make(hosted, "mine", headers=VIEWER)
    assert status == 201 and body["person"] == "viewer", body


def test_a_workspace_with_an_open_session_is_neither_renamed_nor_deleted(hosted):
    hosted.start()
    alt = _make(hosted, "alt")[1]["id"]
    _open(hosted, "alt")
    assert _call(hosted, "DELETE", f"/workspaces/{alt}")[0] == 409
    assert _call(hosted, "PATCH", f"/workspaces/{alt}", {"name": "beta"})[0] == 409
    assert _call(hosted, "POST", "/close?workspace=alt", {})[0] == 200
    # another host's lease counts too, until it expires
    _sql(hosted, "INSERT INTO document_lease (document, workspace, host, expires) "
                 "VALUES (%s, 'alt', 'elsewhere', now() + interval '1 hour')", hosted.document)
    assert _call(hosted, "DELETE", f"/workspaces/{alt}")[0] == 409
    _sql(hosted, "UPDATE document_lease SET expires = now() - interval '1 second' WHERE workspace = 'alt'")
    assert _call(hosted, "DELETE", f"/workspaces/{alt}") == (200, {"deleted": alt})
    assert _sql(hosted, "SELECT 1 FROM document_lease WHERE workspace = 'alt'") == []


def test_a_name_used_again_starts_clean_and_a_rename_keeps_each_persons_view(hosted):
    hosted.start()
    alt = _make(hosted, "alt")[1]["id"]
    _sql(hosted, "INSERT INTO person_view (person, document, workspace, tab, rollback) VALUES (%s, %s, 'alt', 'T1', 1)",
         hosted.person, hosted.document)
    assert _call(hosted, "PATCH", f"/workspaces/{alt}", {"name": "beta"})[0] == 200
    assert _sql(hosted, "SELECT workspace, rollback FROM person_view") == [("beta", 1)]
    assert _call(hosted, "DELETE", f"/workspaces/{alt}")[0] == 200
    assert _sql(hosted, "SELECT 1 FROM person_view") == []
    assert list(_list(hosted)) == ["main"]
    assert _call(hosted, "DELETE", f"/workspaces/{alt}")[0] == 404
    assert _call(hosted, "POST", "/open?workspace=beta", {})[0] == 404
    status, again = _make(hosted, "beta")
    assert status == 201 and again["id"] != alt, again
    _open(hosted, "beta")
    _edit(hosted, 14, "beta")
    heads = dict(_sql(hosted, "SELECT id::text, head::text FROM workspace WHERE document = %s", hosted.document))
    assert heads[alt] == again["from"] != heads[again["id"]]                      # the deleted one did not move


def test_a_link_still_reads_a_version_made_in_a_deleted_workspace(hosted):
    hosted.start()
    alt = _make(hosted, "alt")[1]["id"]
    _version(hosted, "in-alt", "alt")
    assert _call(hosted, "DELETE", f"/workspaces/{alt}")[0] == 200
    blobs = ObjectBlobStore(hosted.s3.url, hosted.s3.bucket, hosted.s3.access_key, hosted.s3.secret_key)
    view = HostedResolver(functools.partial(db.connect, hosted.dsn), blobs).open_version(str(hosted.document), "in-alt")
    assert view.read_only and view.version["name"] == "in-alt"


def test_a_version_made_in_a_deleted_workspace_still_opens(hosted):
    hosted.start()
    alt = _make(hosted, "alt")[1]["id"]
    _open(hosted, "alt")
    _edit(hosted, 17, "alt")
    made = _version(hosted, "in-alt", "alt")
    assert _call(hosted, "POST", "/close?workspace=alt", {})[0] == 200
    assert _call(hosted, "DELETE", f"/workspaces/{alt}")[0] == 200
    assert _call(hosted, "POST", "/versions", {"name": "late", "workspace": "alt"})[0] == 404
    status, body = _call(hosted, "POST", f"/open?at=v:{made['id']}", {})
    assert status == 200 and body["at"] == made["microversion"], body
