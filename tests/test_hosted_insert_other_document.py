"""hosted-versions I4.3: inserting a part of another hosted Document into an Assembly at one of its Versions. D1 (the
Bracket, owned by the dev person A) and D2 are those of test_hosted_link_sources; C may edit D2 and has no grant on
D1."""
import json

import pytest

from test_hosted_link_sources import (CAROL, World, _json, _outputs, _req, _volume, hosted)  # noqa: F401


@pytest.fixture
def world(hosted):
    w = World(hosted)
    w.asm = _json(w.h, "POST", f"/documents/{w.d2}/tabs", body={"kind": "assembly", "name": "Rig"},
                  expect=201)["tab"]["id"]
    return w


def insert(world, who=None, **more):
    body = {"op": "insert", "tab": world.t1, "part": world.part.id, "document": world.d1, "version": "v1", **more}
    return world.edit(body, world.asm, who)


def instances(world):
    return _outputs(world.h, world.d2, world.asm).instances


def sources(world):
    """The sources the Assembly's tab holds, read from the Microversion the edit made."""
    from freeshape.hosted import db
    with db.connect(world.h.dsn) as conn:
        tabs = conn.execute("SELECT tabs FROM microversion WHERE document = %s ORDER BY created DESC LIMIT 1",
                            (world.d2,)).fetchone()[0]
        data = conn.execute("SELECT data FROM tab_content WHERE hash = %s", (tabs[world.asm],)).fetchone()[0]
    return [i["source"] for i in json.loads(data)["instances"]]


def volumes(world):
    out = _outputs(world.h, world.d2, world.asm)
    return [_volume(out.parts[i.part]) for i in out.instances]


def test_insert_names_d1_and_v1_and_link_updates_moves_it_to_v2(world):
    world.deepen()                                      # D1's head is no longer what v1 holds
    status, raw = insert(world)
    assert status == 200, raw
    (inst,) = instances(world)
    (src,) = sources(world)
    assert (src["document"], src["version"], src["tab"], src["part"]) == (world.d1, "v1", world.t1, world.part.id)
    assert "path" not in src and inst.id
    assert volumes(world) == [pytest.approx(world.v1, rel=1e-9)]
    (entry,) = world.updates()
    assert (entry["pinned"], entry["latest"], entry["update_available"], entry["tabs"]) == \
        ("v1", "v2", True, [world.asm])
    status, raw = world.update()
    assert status == 200 and json.loads(raw)["updated"] == 1, raw
    assert sources(world)[0]["version"] == "v2"
    assert volumes(world) == [pytest.approx(world.v2, rel=1e-9)]


def test_c_is_refused_and_sees_nothing_of_d1(world):
    before = world.microversions()
    status, raw = insert(world, CAROL)
    assert status == 403 and b"Bracket" not in raw, raw
    assert instances(world) == [] and world.microversions() == before
    (v,) = _json(world.h, "GET", f"/documents/{world.d1}/versions")["versions"]
    assert _req(world.h, "GET", f"/documents/{world.d1}/versions/{v['id']}/studios", CAROL)[0] == 404


def test_the_picker_lists_the_versions_part_studios_and_parts(world):
    (v,) = _json(world.h, "GET", f"/documents/{world.d1}/versions")["versions"]
    got = _json(world.h, "GET", f"/documents/{world.d1}/versions/{v['id']}/studios")["studios"]
    studio = next(s for s in got if s["tab"] == world.t1)
    assert [p["id"] for p in studio["parts"]] == [world.part.id] and len(studio["parts"][0]["color"]) == 3


@pytest.mark.parametrize("more, says", [({"version": "v9"}, b"no Version"), ({"version": None}, b"Version names"),
                                        ({"part": "nope"}, b"has no part"), ({"config": "Big"}, b"no configuration"),
                                        ({"tab": "T99"}, b"not in Version")])
def test_a_bad_insert_changes_nothing(world, more, says):
    before = world.microversions()
    status, raw = insert(world, **more)
    assert status >= 400 and says in raw, raw
    assert instances(world) == [] and world.microversions() == before
