"""Files saved by upstream FreeShape 3.4 open in this fork (freeshape/migrate_upstream.py, ADR 0001).

The fixtures in tests/fixtures/upstream_3_4 were written by upstream's own code (commit 0793d56; see generate.py
there): a Part Studio (a plate with a hole and a filleted corner, a pin, a mate connector), an Assembly of the two
parts with a revolute mate, an Assembly with a gear relation, and a Drawing. expected.json holds what upstream
measured of them. Upstream names parts "F2:p1" where this fork names them "F2/1", and its face and edge names use
another grammar (no ";"), which loading strips (card 1 of the v3.4 merge rulings)."""
import json
import os
import shutil
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import numpy as np  # noqa: E402
import pytest  # noqa: E402

from freeshape import kernel as K, migrate_upstream as MU, migrations as M  # noqa: E402
from freeshape.assembly import AssemblyDoc  # noqa: E402
from freeshape.document import PartStudioDoc  # noqa: E402
from freeshape.drawing import DrawingDoc  # noqa: E402
from freeshape.links import LinkResolver  # noqa: E402

FIXTURES = os.path.join(os.path.dirname(__file__), "fixtures", "upstream_3_4")
with open(os.path.join(FIXTURES, "expected.json"), encoding="utf-8") as _fh:
    EXPECTED = json.load(_fh)
PLATE, PIN = MU.part_id(EXPECTED["plate"]), MU.part_id(EXPECTED["pin"])


@pytest.fixture
def files(tmp_path):
    """The upstream files, copied: nothing a test saves lands in the repository."""
    for name in os.listdir(FIXTURES):
        if name.endswith((".fshape", ".fasm", ".fdwg")):
            shutil.copy(os.path.join(FIXTURES, name), tmp_path / name)
    return tmp_path


def _raw(name):
    with open(os.path.join(FIXTURES, name), encoding="utf-8") as fh:
        return json.load(fh)


def _refs(x):
    """Every reference dict (it names a part, or is a mate end's `ref`) at any depth of `x`."""
    if isinstance(x, dict):
        if "kind" in x and ("part" in x or "area" in x or "len" in x):
            yield x
        for v in x.values():
            yield from _refs(v)
    elif isinstance(x, list):
        for v in x:
            yield from _refs(v)


def _turn_about_z(T0, T1):
    R = np.asarray(T1, float)[:3, :3] @ np.asarray(T0, float)[:3, :3].T
    return float(np.degrees(np.arctan2(R[1, 0], R[0, 0])))


# ------------------------------------------------------------------ the fixtures are what they claim to be
def test_the_fixtures_are_in_upstreams_shape():
    studio = _raw("plate.fshape")
    assert studio["version"] == 2 and "versions" in studio and "version_blobs" in studio
    assert MU.is_upstream_document(studio)
    assert EXPECTED["plate"] == "F2:p1" and EXPECTED["pin"] == "F7:p1"
    named = [r["name"] for r in _refs(studio["features"]) if "name" in r]
    assert named and all(";" not in n for n in named)                 # upstream's grammar, e.g. "F2|end"
    connector = next(f for f in studio["features"] if f["type"] == "mate_connector")
    assert "on" in connector["params"] and "ref" not in connector["params"]
    asm = _raw("pin_in_plate.fasm")
    assert asm["version"] == 1
    assert sorted(i["source"]["part"] for i in asm["instances"]) == ["F2:p1", "F7:p1"]
    assert all("name" in m[side]["ref"] for m in asm["mates"] for side in "ab")
    assert isinstance(_raw("geared_pins.fasm")["relations"][0]["a"], str)      # a mate id, not {"mate", "dof"}
    assert _raw("plate.fdwg")["source"]["part"] == "F2:p1"


# ------------------------------------------------------------------ ids
@pytest.mark.parametrize("upstream, fork", [("F4:p1", "F4/1"), ("F12:p3", "F12/3"), ("F4:p1.2", "F4/1.2"),
                                             ("F4:p2.1.3", "F4/2.1.3")])
def test_an_upstream_part_id_becomes_the_forks(upstream, fork):
    assert MU.is_upstream_part_id(upstream) and MU.part_id(upstream) == fork
    assert MU.part_id(fork) == fork and not MU.is_upstream_part_id(fork)


@pytest.mark.parametrize("other", ["F4:2", "F4", "I3", "p1", "F4:p", None, 7])
def test_other_ids_are_left_alone(other):
    assert MU.part_id(other) == other and not MU.is_upstream_part_id(other)


def test_names_in_the_forks_grammar_are_kept():
    fork_name = "F2;:Hface1"
    refs = [{"part": "F2:p1", "kind": "face", "name": "F2|end"}, {"part": "F2:p1", "kind": "face", "name": fork_name}]
    out = MU.adopt_ids({"views": refs})
    assert out["views"] == [{"part": "F2/1", "kind": "face"}, {"part": "F2/1", "kind": "face", "name": fork_name}]


# ------------------------------------------------------------------ Part Studio
def test_the_part_studio_rebuilds_with_fork_part_ids(files):
    doc = PartStudioDoc.load(str(files / "plate.fshape"))
    assert not doc.errors, doc.errors
    assert set(doc.state.parts) == {PLATE, PIN} == {"F2/1", "F7/1"}
    for upstream_id, want in EXPECTED["parts"].items():
        shape = doc.state.parts[MU.part_id(upstream_id)].shape
        assert K.volume(shape) == pytest.approx(want["volume"], abs=1e-4)          # the hole and the fillet are there
        assert (len(K.faces(shape)), len(K.edges(shape))) == (want["faces"], want["edges"])
    assert doc.part_id("F2:p1") == "F2/1"                 # an id an upstream Assembly or Drawing still names
    assert ":p" not in json.dumps(doc.features)


def test_references_with_upstream_names_resolve(files):
    doc = PartStudioDoc.load(str(files / "plate.fshape"))
    fillet = doc.feature(EXPECTED["fillet"])
    (edge,) = fillet["params"]["edges"]
    assert edge["part"] == PLATE and "name" not in edge            # upstream's "F2|F1.l6&F2|F1.l7" is gone
    assert all("name" not in r or ";" in r["name"] for r in _refs(doc.features))
    assert fillet["id"] not in doc.errors and not getattr(doc, "error_refs", {}).get(fillet["id"])
    # the reference still finds its edge when the feature is built again with another size
    fillet["params"]["radius"] = 5.0
    doc.rebuild()
    assert not doc.errors, doc.errors
    lost = (5.0 ** 2 - np.pi * 5.0 ** 2 / 4) * 10                 # a 5 mm corner taken off the 10 mm thick plate
    assert K.volume(doc.state.parts[PLATE].shape) == pytest.approx(40 * 30 * 10 - np.pi * 16 * 10 - lost, abs=1e-4)


def test_the_upstream_mate_connector_sits_where_upstream_put_it(files):
    doc = PartStudioDoc.load(str(files / "plate.fshape"))
    fid = EXPECTED["connector"]
    assert fid not in doc.errors
    con = doc.state.connectors[fid]
    assert con["part"] == PLATE
    want = EXPECTED["connector_frame"]
    for axis in ("o", "z", "x"):
        assert np.allclose(con["frame"][axis], want[axis], atol=1e-5), axis


def test_the_part_studio_saves_as_a_fork_file(files):
    doc = PartStudioDoc.load(str(files / "plate.fshape"))
    doc.save(str(files / "saved.fshape"))
    with open(files / "saved.fshape", encoding="utf-8") as fh:
        saved = json.load(fh)
    assert saved["version"] == M.latest_version("document") and not MU.is_upstream_document(saved)
    assert ":p" not in json.dumps(saved["features"])
    again = PartStudioDoc.load(str(files / "saved.fshape"))
    assert not again.errors and set(again.state.parts) == {PLATE, PIN}
    assert K.volume(again.state.parts[PLATE].shape) == pytest.approx(EXPECTED["parts"]["F2:p1"]["volume"], abs=1e-4)


def test_a_fork_part_studio_is_not_taken_for_an_upstream_one(files):
    doc = PartStudioDoc.load(str(files / "plate.fshape"))
    fork = json.loads(doc.to_json())
    assert not MU.is_upstream_document(fork) and MU.adopt_document(fork) is fork


def test_an_upstream_surface_without_surface_op_is_stamped_new():
    """Upstream's surfaces go by `surface_op`; one saved before that key existed is New whatever its `op` says
    (upstream's test_surface_add_old_files_stay_new). Here a surface with no `surface_op` goes by `op`, so an
    adopted upstream file gets the key. One that has it keeps it; solids and fork files are left alone."""
    def feat(fid, ftype="extrude", **params):
        return {"id": fid, "type": ftype, "name": fid, "suppressed": False, "params": params}
    data = {"version": 2, "versions": [], "version_blobs": {}, "features": [
        feat("F1", creation="surface", op="add", curves=[]),
        feat("F2", creation="surface", op="add", surface_op="add", curves=[]),
        feat("F3", creation="solid", op="add", regions=[]),
        feat("F4", "revolve", creation="surface", op="new", curves=[]),
        feat("F5", "fillet", edges=[], radius=1.0)]}
    assert MU.is_upstream_document(data)
    got = {f["id"]: f["params"].get("surface_op") for f in MU.adopt_document(data)["features"]}
    assert got == {"F1": "new", "F2": "add", "F3": None, "F4": "new", "F5": None}
    fork = {"version": 5, "features": [feat("F1", creation="surface", op="add", curves=[])]}
    assert "surface_op" not in MU.adopt_document(fork)["features"][0]["params"]


def test_part_ids_and_connectors_say_upstream_only_at_upstreams_version():
    """A script stamps upstream's format number (2) and writes no version history: then a part id or a connector
    in upstream's form says whose it is. This fork keeps such connectors as they are, and saves at version 3 or
    later: there they say nothing, or every load would send the file through the chain from version 2 again."""
    studio = _raw("plate.fshape")
    for key in MU.UPSTREAM_ONLY_KEYS:
        del studio[key]
    assert MU.is_upstream_document(studio)                                    # ids "F2:p1" and the connector
    only_connector = dict(studio, features=[f for f in studio["features"] if f["type"] == "mate_connector"])
    only_connector["features"][0] = dict(only_connector["features"][0], params={"on": {"kind": "origin"}})
    assert MU.is_upstream_document(only_connector)
    for version in (3, M.latest_version("document"), M.latest_version("document") + 1):
        assert not MU.is_upstream_document(dict(studio, version=version))
        assert not MU.is_upstream_document(dict(only_connector, version=version))
    assert not MU.is_upstream_document(dict(studio, version=1))               # the format both projects shared
    assert not MU.is_upstream_document(dict(studio, version="two"))           # the loader's own message, not ours
    assert MU.is_upstream_document(dict(_raw("plate.fshape"), version=3))     # upstream's history keys: any version


# ------------------------------------------------------------------ Assembly
def _assembly(files, name="pin_in_plate.fasm"):
    """The Assembly as the app opens a loose file: its Part Studio found by the path beside it (links.py)."""
    return AssemblyDoc.load(str(files / name), resolver=LinkResolver().resolve_source)


def _pin_axis_offset(a, iid, hole_xy):
    """How far the pin's axis (through (60, 15) in its Part Studio, along Z) is from the hole's, and from parallel."""
    T = a.T(iid)
    p = T[:3, :3] @ np.array([60.0, 15.0, 0.0]) + T[:3, 3]
    z = T[:3, :3] @ np.array([0.0, 0.0, 1.0])
    return float(np.hypot(p[0] - hole_xy[0], p[1] - hole_xy[1])), float(np.hypot(z[0], z[1]))


def test_the_assembly_finds_its_parts_in_the_upstream_part_studio(files):
    a = _assembly(files)
    assert not a.errors, a.errors
    assert {i["id"]: i["source"]["part"] for i in a.instances} == {"I1": PLATE, "I2": PIN}
    assert set(a.parts) == {"I1", "I2"}
    assert K.volume(a.parts["I1"].shape) == pytest.approx(EXPECTED["parts"]["F2:p1"]["volume"], abs=1e-4)
    assert K.volume(a.parts["I2"].shape) == pytest.approx(EXPECTED["parts"]["F7:p1"]["volume"], abs=1e-4)
    for iid, want in EXPECTED["instances"].items():
        assert np.allclose(a.T(iid), want["T"], atol=1e-5), iid          # nothing moved on opening


def test_the_assembly_finds_its_parts_without_the_saved_copies(files):
    """Each instance also carries a copy of its part (`_brep`) for when the Part Studio is missing. Without the
    copies the parts can only come from the Part Studio, by their converted ids."""
    d = _raw("pin_in_plate.fasm")
    for inst in d["instances"]:
        inst.pop("_brep", None)
    with open(files / "pin_in_plate.fasm", "w", encoding="utf-8") as fh:
        json.dump(d, fh)
    a = _assembly(files)
    assert not a.errors, a.errors
    assert set(a.parts) == {"I1", "I2"}


def test_the_upstream_mate_solves(files):
    a = _assembly(files)
    (m,) = a.mates
    assert m["id"] == EXPECTED["mate"] and m["type"] == "revolute"
    assert all("name" not in m[side]["ref"] for side in "ab")           # upstream's "F7|F6.c2", "F4|F3.c2"
    assert a.solve() and not a.errors
    assert _pin_axis_offset(a, "I2", (10, 15)) == pytest.approx((0, 0), abs=1e-5)
    # pull the pin away and tip it: the mate brings its axis back into the hole
    T = a.T("I2").copy()
    T[:3, 3] += (7.0, -4.0, 3.0)
    tip = np.radians(20)
    T[:3, :3] = np.array([[1, 0, 0], [0, np.cos(tip), -np.sin(tip)], [0, np.sin(tip), np.cos(tip)]]) @ T[:3, :3]
    a.instance("I2")["T"] = T.tolist()
    assert _pin_axis_offset(a, "I2", (10, 15))[0] > 1
    assert a.solve() and not a.errors
    assert _pin_axis_offset(a, "I2", (10, 15)) == pytest.approx((0, 0), abs=1e-5)
    assert np.allclose(a.T("I1"), np.eye(4))                              # the plate is fixed


def test_the_assembly_saves_as_a_fork_file(files):
    a = _assembly(files)
    a.save(str(files / "saved.fasm"))
    with open(files / "saved.fasm", encoding="utf-8") as fh:
        saved = json.load(fh)
    assert saved["version"] == M.latest_version("assembly")
    assert sorted(i["source"]["part"] for i in saved["instances"]) == [PLATE, PIN]
    again = _assembly(files, "saved.fasm")
    assert not again.errors and set(again.parts) == {"I1", "I2"} and again.solve()
    assert np.allclose(again.T("I2"), a.T("I2"), atol=1e-6)


# ------------------------------------------------------------------ relations
def test_an_upstream_gear_relation_turns_the_way_upstream_turned_it(files):
    geared = EXPECTED["geared"]
    a = _assembly(files, "geared_pins.fasm")
    assert not a.errors, a.errors
    (r,) = a.relations
    assert r["id"] == geared["relation"] and r["type"] == "gear" and r["ratio"] == geared["ratio"]
    assert r["a"] == {"mate": geared["mates"][0], "dof": "rz"} and r["b"] == {"mate": geared["mates"][1], "dof": "rz"}
    assert r["reverse"] is geared["reverse"] and r["phase"] is not None             # held where the parts are
    saved = {i["id"]: i["T"] for i in _raw("geared_pins.fasm")["instances"]}
    assert all(np.allclose(a.T(iid), T, atol=1e-6) for iid, T in saved.items())      # nothing moved on opening
    before = [a.T(i).copy() for i in geared["pins"]]
    mid = geared["mates"][0]
    start = a.mate(mid)["values"]["rz"]
    _reached, ok = a.drive_mate(mid, "rz", start + 10.0)
    assert ok and not a.errors
    first, second = (_turn_about_z(t0, a.T(i)) for t0, i in zip(before, geared["pins"]))
    up_first, up_second = geared["turned_by_upstream"]
    assert abs(first) == pytest.approx(10.0, abs=1e-3)
    assert up_second / up_first == pytest.approx(-2.0, abs=1e-3)                    # upstream: twice, the other way
    assert second / first == pytest.approx(up_second / up_first, abs=1e-3)


def test_add_relation_takes_upstreams_call(files):
    """Scripts and plugins written for upstream call add_relation(type, mate a, mate b, ratio=...)."""
    a = _assembly(files, "geared_pins.fasm")
    a.relations = []
    m1, m2 = EXPECTED["geared"]["mates"]
    before = [a.T(i["id"]).copy() for i in a.instances]
    r = a.add_relation("gear", m1, m2, ratio=3.0)
    assert a.relations == [r] and r["type"] == "gear" and r["ratio"] == 3.0 and r["reverse"] is True
    assert r["a"] == {"mate": m1, "dof": "rz"} and r["b"] == {"mate": m2, "dof": "rz"} and r["phase"] is not None
    assert all(np.allclose(a.T(i["id"]), T) for i, T in zip(a.instances, before))     # nothing moves
    with pytest.raises(K.KernelError):
        a.add_relation("rack", m1, m2)                      # a rack needs a sliding mate on its second side
    with pytest.raises(K.KernelError):
        a.add_relation("gear", m1, "M99")
    assert a.relations == [r]
    fork_style = a.make_relation("gear")                    # the fork's own call still works, with its checkpoint
    fork_style["a"], fork_style["b"] = {"mate": m2, "dof": "rz"}, {"mate": m1, "dof": "rz"}
    assert a.add_relation(fork_style, False) is fork_style and len(a.relations) == 2


# ------------------------------------------------------------------ Drawing
def test_the_drawing_finds_its_part(files):
    g = DrawingDoc.load(str(files / "plate.fdwg"), resolver=LinkResolver().resolve_drawing_source)
    assert g.source["part"] == PLATE
    assert len(g.views) == 1
    assert g.shape is not None
    assert K.volume(g.shape) == pytest.approx(EXPECTED["parts"]["F2:p1"]["volume"], abs=1e-4)
    assert g.error is None, g.error             # (a link that fails says so here and shows the saved copy)
