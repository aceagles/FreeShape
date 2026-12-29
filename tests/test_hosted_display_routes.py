"""I1.4: the display manifest and mesh block routes under `serve --hosted`: blocks live in the object store under
`display/`, both routes need view access, and a mesh key is served only through a Document whose manifest names it.
Run decision: the card's tests/hosted/test_display_routes.py lives beside the other hosted tests."""
import hashlib
import http.client
import json

from freeshape import display as D
from freeshape.engine import wire
from importwait import wait_done
from tests.fixtures import repeated_parts as RP
from test_serve_hosted import hosted  # noqa: F401  (a fixture)

BOB = "bob@example.test"
SHAPES = 12


def call(h, method, path, who=None, data=None):
    c = http.client.HTTPConnection("127.0.0.1", h.port, timeout=300)
    try:
        headers = {"X-Client-Id": "client-aaaa1111"}
        if who:
            headers["X-Dev-Person"] = who
        if method == "POST":
            headers["Content-Type"] = "application/octet-stream" if isinstance(data, bytes) else "application/json"
            if not isinstance(data, bytes):
                data = json.dumps(data or {})
        c.request(method, path, body=data, headers=headers)
        r = c.getresponse()
        return r.status, r.read()
    finally:
        c.close()


def _loaded(hosted, tmp_path):
    """Start the server; the owner opens the Bracket and imports the 12-shape fixture into T1."""
    hosted.start()
    doc = str(hosted.document)
    assert call(hosted, "POST", f"/documents/{doc}/open")[0] == 200
    step = RP.build(tmp_path / "repeated.step")
    with open(step, "rb") as fh:
        status, raw = call(hosted, "POST", f"/documents/{doc}/tabs/T1/import?name=repeated.step", data=fh.read())
    assert status == 202, raw[:300]
    wait_done(lambda: json.loads(call(hosted, "GET", f"/documents/{doc}/import-jobs")[1])["jobs"], json.loads(raw))
    return doc


def test_owner_gets_display_and_all_12_meshes_from_the_object_store(hosted, s3_endpoint, tmp_path):
    doc = _loaded(hosted, tmp_path)
    status, raw = call(hosted, "GET", f"/documents/{doc}/tabs/T1/display")
    assert status == 200
    keys = sorted({p.mesh for p in wire.from_wire(raw).parts})
    assert len(keys) == SHAPES + 1                     # the 12 shapes and the Bracket's own part, already on T1
    for key in keys:
        status, block = call(hosted, "GET", f"/documents/{doc}/meshes/{key}")
        assert status == 200 and D.decode_mesh(block).tris.shape[0] > 0, key
    held = {o["Key"] for o in s3_endpoint.client().list_objects_v2(Bucket=s3_endpoint.bucket, Prefix="display/")
            .get("Contents", [])}
    manifest = hashlib.sha256(raw).hexdigest()            # I3.3: the manifest is stored beside the blocks
    assert held == {"display/" + k for k in keys} | {"display/" + manifest}


def test_a_second_person_is_refused_on_both_routes_until_the_document_is_shared(hosted, tmp_path):
    doc = _loaded(hosted, tmp_path)
    _, raw = call(hosted, "GET", f"/documents/{doc}/tabs/T1/display")
    key = wire.from_wire(raw).parts[0].mesh
    call(hosted, "GET", "/me", BOB)
    shown = f"/documents/{doc}/tabs/T1/display", f"/documents/{doc}/meshes/{key}"
    refused = [call(hosted, "GET", p, BOB) for p in shown]
    assert [r[0] for r in refused] == [404, 404], refused
    assert refused[0] == call(hosted, "GET", f"/documents/{doc}/tabs/T1/outputs", BOB)    # the refusal outputs gives
    hosted.grant(BOB, "view")
    assert [call(hosted, "GET", p, BOB)[0] for p in shown] == [200, 200]


def test_a_mesh_key_of_an_unshared_document_is_refused_through_any_document(hosted, tmp_path):
    doc = _loaded(hosted, tmp_path)
    _, raw = call(hosted, "GET", f"/documents/{doc}/tabs/T1/display")
    key = wire.from_wire(raw).parts[0].mesh
    call(hosted, "GET", "/me", BOB)
    status, made = call(hosted, "POST", "/documents", BOB, {"name": "Bobs"})
    assert status == 201, made
    mine = json.loads(made)["id"]
    assert call(hosted, "POST", f"/documents/{mine}/open", BOB)[0] == 200
    # through the owner's Document (no access) and through her own (a Document whose manifests do not name the key)
    assert call(hosted, "GET", f"/documents/{doc}/meshes/{key}", BOB)[0] == 404
    assert call(hosted, "GET", f"/documents/{mine}/meshes/{key}", BOB)[0] == 404
    assert call(hosted, "GET", f"/documents/{doc}/meshes/{key}")[0] == 200


def test_group_changes(hosted, tmp_path):
    """I5.2 (the card says tests/hosted/test_display_routes.py): hiding a group of 20 is a view setting, so no
    Microversion; recolouring it is one `colors` edit, so exactly one."""
    doc = _loaded(hosted, tmp_path)
    out = wire.from_wire(call(hosted, "GET", f"/documents/{doc}/tabs/T1/display")[1])
    by = {}
    for p in out.parts:
        by.setdefault(p.mesh, []).append(p.id)
    ids = next(v for v in by.values() if len(v) == 20)
    edit = f"/documents/{doc}/tabs/T1/edit"
    before = hosted.microversions()
    status, body = call(hosted, "POST", edit, None, {"op": "set_part_override", "parts": ids, "hidden": True})
    assert status == 200, body
    assert hosted.microversions() == before
    # the person's own view (the manifest does not carry the per-person eye yet: outputs does)
    shown = wire.from_wire(call(hosted, "GET", f"/documents/{doc}/tabs/T1/outputs")[1])
    assert {p.id for p in shown.parts if p.hidden} == set(ids)
    status, body = call(hosted, "POST", edit, None, {"op": "set_part_override", "colors": {i: [1, 0, 0] for i in ids}})
    assert status == 200, body
    assert hosted.microversions() == before + 1
    recoloured = wire.from_wire(call(hosted, "GET", f"/documents/{doc}/tabs/T1/outputs")[1])
    assert all(list(p.color) == [1, 0, 0] for p in recoloured.parts if p.id in set(ids))
