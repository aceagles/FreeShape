"""I6.2: the hosted resolver. A Derived in one hosted Document, pinned to a Version of another, rebuilds from the
database; adding that link needs view on the source Document; those who view the linking Document see the pinned
geometry without any grant on the source. Runs on the Hosted fixture of test_serve_hosted (D1 = the Bracket, owned
by the dev person). Versions have no product route yet, so the test inserts the `version` row."""
import json
import uuid

import pytest

from freeshape import kernel as K
from freeshape import links as L
from freeshape import sources as S
from freeshape.engine import wire
from freeshape.hosted import db
from freeshape.hosted.resolver import HostedResolver
from test_serve_hosted import hosted  # noqa: F401  (hosted is a fixture)

BOB, CAROL = "bob@example.test", "carol@example.test"
CLIENT = "client-resolver-1"
DEEPER = {"op": "set_param", "feature": "F2", "key": "depth", "value": 60}


def _req(h, method, path, who=None, body=None):
    headers = {"X-Client-Id": CLIENT}
    if who:
        headers["X-Dev-Person"] = who
    status, raw = h.request(method, path, headers, body)
    return status, raw


def _json(h, method, path, who=None, body=None, expect=200):
    status, raw = _req(h, method, path, who, body)
    assert status == expect, (method, path, status, raw)
    return json.loads(raw)


def _volume(part):
    return K.volume(K.shape_from_brep(part.brep))


def _outputs(h, doc, tab, who=None):
    status, raw = _req(h, "GET", f"/documents/{doc}/tabs/{tab}/outputs", who)
    assert status == 200, raw
    return wire.from_wire(raw)


def _make_version(h, name):
    """Name the head of D1's main Workspace as Version `name`."""
    with db.connect(h.dsn) as conn:
        ws, head = conn.execute("SELECT id, head FROM workspace WHERE document = %s AND name = 'main'",
                                (h.document,)).fetchone()
        conn.execute("INSERT INTO version (id, document, workspace, name, note, microversion, person) "
                     "VALUES (%s, %s, %s, %s, 'first', %s, %s)", (uuid.uuid4(), h.document, ws, name, head, h.person))
        conn.commit()


class World:
    """D1 (the Bracket) with Version v1, then deepened so the head differs; D2 with an empty Part Studio, which B may
    edit and C may view. B and C have no grant on D1."""

    def __init__(self, h):
        self.h = h
        h.start()
        self.d1, self.t1 = str(h.document), "T1"
        _json(h, "POST", f"/documents/{self.d1}/open")
        (self.part,) = _outputs(h, self.d1, self.t1).parts
        self.v1 = _volume(self.part)
        _make_version(h, "v1")
        _json(h, "POST", f"/documents/{self.d1}/tabs/{self.t1}/edit", body=DEEPER)
        (deeper,) = _outputs(h, self.d1, self.t1).parts
        self.v2 = _volume(deeper)
        assert abs(self.v1 - self.v2) > 1
        made = _json(h, "POST", "/documents", body={"name": "Linker"}, expect=201)
        self.d2 = made["id"] if "id" in made else made["document"]["id"]
        _json(h, "POST", f"/documents/{self.d2}/open")
        self.t2 = _json(h, "POST", f"/documents/{self.d2}/tabs", body={"kind": "studio", "name": "Use"},
                        expect=201)["tab"]["id"]
        h.grant(BOB, "edit", self.d2)
        h.grant(CAROL, "view", self.d2)

    def link_edit(self, version="v1"):
        src = {"kind": "studio", "tab": self.t1, "part": self.part.id, "studio_name": "bracket",
               "document": self.d1, "version": version}
        feature = {"id": "F1", "type": "derived", "name": "Derived 1", "suppressed": False,
                   "params": {"source": src, "parts": [self.part.id], "sketches": [], "connectors": []}}
        return {"op": "add_feature", "feature": feature}

    def add_link(self, who=None):
        return _req(self.h, "POST", f"/documents/{self.d2}/tabs/{self.t2}/edit", who, self.link_edit())

    def derived_volumes(self, who=None):
        out = _outputs(self.h, self.d2, self.t2, who)
        assert all(f.error is None for f in out.features if f.type == "derived"), [f.error for f in out.features]
        return [_volume(p) for p in out.parts]


@pytest.fixture
def world(hosted):
    return World(hosted)


def test_a_derived_in_d2_pinned_to_v1_of_d1_rebuilds_with_the_part_at_v1(world):
    status, raw = world.add_link()                       # the owner of both
    assert status == 200, raw
    (vol,) = world.derived_volumes()
    assert vol == pytest.approx(world.v1, rel=1e-9) and abs(vol - world.v2) > 1
    h = world.h                                          # a reopen reads the link from the database again
    assert _json(h, "POST", f"/documents/{world.d2}/close") is not None
    _json(h, "POST", f"/documents/{world.d2}/open")
    (vol,) = world.derived_volumes()
    assert vol == pytest.approx(world.v1, rel=1e-9)


def test_b_with_edit_on_d2_and_no_view_on_d1_gets_403_naming_d1_until_given_view(world):
    status, raw = world.add_link(BOB)
    assert status == 403 and world.d1 in json.loads(raw)["error"], raw
    assert _outputs(world.h, world.d2, world.t2).parts == []          # nothing was added
    world.h.grant(BOB, "view", world.d1)
    status, raw = world.add_link(BOB)
    assert status == 200, raw
    (vol,) = world.derived_volumes(BOB)
    assert vol == pytest.approx(world.v1, rel=1e-9)


def test_c_with_view_on_d2_only_sees_the_derived_part(world):
    assert world.add_link()[0] == 200
    assert _req(world.h, "GET", f"/documents/{world.d1}/shares", CAROL)[0] == 404      # no view on D1
    (vol,) = world.derived_volumes(CAROL)
    assert vol == pytest.approx(world.v1, rel=1e-9)


def test_the_resolver_lists_versions_and_opens_one_read_only(world):
    h = world.h
    res = HostedResolver(lambda: db.connect(h.dsn), _blobs(h))
    assert isinstance(res, S.SourceResolver) and res.document(world.d1) == "Bracket"
    assert res.document("not-a-uuid") is None and res.document(str(uuid.uuid4())) is None
    assert [v["name"] for v in res.versions(world.d1)] == ["v1"]
    view = res.open_version(world.d1, "v1")
    assert view.read_only and view.version["name"] == "v1" and not view.errors
    assert view.tab(world.t1).kind == "studio"
    with pytest.raises(K.KernelError, match="v9"):
        res.open_version(world.d1, "v9")
    with pytest.raises(K.KernelError, match="no-such"):
        res.versions("no-such-document")
    assert L.LinkResolver(registry=res).sources is res


def _blobs(h):
    from freeshape.hosted.blobs import ObjectBlobStore
    return ObjectBlobStore(h.s3.url, h.s3.bucket, h.s3.access_key, h.s3.secret_key)
