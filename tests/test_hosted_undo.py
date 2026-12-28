"""Per-person undo and redo (freeshape/hosted/undo.py, I5.4, ADR 0019).

Two people, A and B, edit the Bracket through one HostedSession (as `serve --hosted` does: one session, each edit
names its person). A's undo reverts A's own last edit and leaves B's work alone; a value B changed since is skipped
and reported with B's name. The last tests go through `serve --hosted`: the reply, the `undone` push to the person
only, and the error when there is nothing to undo."""
import asyncio
import copy
import json
import os
import sys
import uuid

sys.path.insert(0, os.path.dirname(__file__))

import aiohttp  # noqa: E402
import pytest  # noqa: E402

from freeshape.hosted.undo import redo, undo  # noqa: E402
from freeshape.session import SessionError  # noqa: E402
from test_hosted_microversions import TAB, env  # noqa: E402,F401  (env is a fixture)
from test_serve_hosted import CLIENT, _next, hosted  # noqa: E402,F401  (hosted is a fixture)

FILLET = {"id": "F9", "type": "fillet", "name": "Fillet 2", "suppressed": False,
          "params": {"edges": [], "radius": 2.0}}


def _set(feature, key, value):
    return {"op": "set_param", "feature": feature, "key": key, "value": value}


def _people(env):
    """Persons A and B, and a session whose first edit (by the seed's person) has already rewritten the seeded part
    refs in the hosted form, so no undo below carries that rewrite."""
    ids = {}
    for name in ("A", "B"):
        ids[name] = uuid.uuid4()
        env.sql("INSERT INTO person (id, email, name) VALUES (%s, %s, %s) RETURNING id",
                (ids[name], f"{name.lower()}@example.test", name))
    s = env.session()
    s.submit_edit(TAB, {"op": "rename_feature", "feature": "F8", "name": "Chamfer A"}, env.person)
    return s, ids["A"], ids["B"]


def _features(env):
    return {f["id"]: f for f in json.loads(env.store().read_tab(TAB))["features"]}


def _head_row(env):
    ops, summary, person = env.sql("SELECT ops, summary, person FROM microversion WHERE id = %s", (env.head(),))[0]
    return ops, summary, person


def test_a_undoes_their_depth_and_b_s_fillet_stays(env):
    s, a, b = _people(env)
    s.submit_edit(TAB, _set("F2", "depth", 25.0), a)
    mv_a = env.head()
    s.submit_edit(TAB, {"op": "add_feature", "feature": copy.deepcopy(FILLET)}, b)
    out = undo(s, a)
    f = _features(env)
    assert f["F2"]["params"]["depth"] == 40.0 and "F9" in f
    assert out["type"] == "undone" and out["skipped"] == [] and out["of"] == str(mv_a)
    assert out["applied"] == [{"tab": TAB, "op": "set_param", "feature": "F2", "key": "depth"}]
    ops, summary, person = _head_row(env)
    assert ops[0] == {"op": "undo", "of": str(mv_a)} and ops[1]["op"] == "set_param" and ops[1]["value"] == 40.0
    assert summary == "Undo set_param Extrude 1 depth" and person == a
    assert out["microversion"] == str(env.head())


def test_a_and_b_edit_different_params_of_one_feature_and_b_s_value_survives_a_s_undo(env):
    s, a, b = _people(env)
    s.submit_edit(TAB, _set("F2", "depth", 25.0), a)
    s.submit_edit(TAB, _set("F2", "depth2", 12.0), b)
    undo(s, a)
    params = _features(env)["F2"]["params"]
    assert params["depth"] == 40.0 and params["depth2"] == 12.0


def test_a_value_b_changed_since_is_skipped_with_b_s_name(env):
    s, a, b = _people(env)
    s.submit_edit(TAB, _set("F2", "depth", 20.0), a)
    s.submit_edit(TAB, _set("F2", "depth", 30.0), b)
    out = undo(s, a)
    assert out["applied"] == []
    assert out["skipped"] == [{"tab": TAB, "feature": "F2", "key": "depth", "reason": "changed", "by": "B"}]
    assert _features(env)["F2"]["params"]["depth"] == 30.0
    ops, summary, _ = _head_row(env)
    assert ops == [{"op": "undo", "of": out["of"]}] and summary == "Undo set_param Extrude 1 depth"
    # the skipped edit counts as undone: B's own undo still has B's edit to revert
    assert undo(s, b)["applied"][0]["key"] == "depth"
    assert _features(env)["F2"]["params"]["depth"] == 20.0


def _moved_point(feature, point, dx):
    f = copy.deepcopy(feature)
    f["params"]["sketch"]["points"][point][0] += dx
    return {"op": "replace_feature", "feature": f}


def test_a_sketch_b_changed_since_clashes_at_feature_level(env):
    s, a, b = _people(env)
    s.submit_edit(TAB, _moved_point(_features(env)["F6"], "p1", -1.0), a)
    a_slot = _features(env)["F6"]
    points = list(a_slot["params"]["sketch"]["points"])
    s.submit_edit(TAB, _moved_point(a_slot, points[-1], 0.5), b)
    b_slot = _features(env)["F6"]
    out = undo(s, a)
    assert out["applied"] == []
    assert out["skipped"] == [{"tab": TAB, "feature": "F6", "key": None, "reason": "clash", "by": "B"}]
    assert _features(env)["F6"] == b_slot, "a clashing inverse is not applied"


def test_redo_after_undo_reapplies_a_s_change_and_a_new_edit_ends_the_redo_chain(env):
    s, a, b = _people(env)
    s.submit_edit(TAB, _set("F2", "depth", 25.0), a)
    s.submit_edit(TAB, {"op": "add_feature", "feature": copy.deepcopy(FILLET)}, a)
    undo(s, a)
    assert "F9" not in _features(env)
    undo(s, a)
    assert _features(env)["F2"]["params"]["depth"] == 40.0
    out = redo(s, a)                                     # the latest undone first: the depth
    assert _features(env)["F2"]["params"]["depth"] == 25.0 and "F9" not in _features(env)
    ops, summary, _ = _head_row(env)
    assert ops[0]["op"] == "redo" and ops[0]["of"] == out["of"] and summary == "Redo set_param Extrude 1 depth"
    redo(s, a)
    assert _features(env)["F9"] == FILLET, "the redone fillet keeps its id and params"
    with pytest.raises(SessionError, match="^A has nothing to redo$"):
        redo(s, a)
    undo(s, a)                                           # a redo is an edit a later undo takes
    assert "F9" not in _features(env)
    s.submit_edit(TAB, _set("F2", "depth2", 11.0), a)    # a fresh edit ends the redo chain
    with pytest.raises(SessionError, match="^A has nothing to redo$"):
        redo(s, a)


def test_an_undo_with_nothing_left_names_the_person(env):
    s, a, b = _people(env)
    with pytest.raises(SessionError, match="^B has nothing to undo$"):
        undo(s, b)
    s.submit_edit(TAB, _set("F2", "depth", 25.0), a)
    with pytest.raises(SessionError, match="^B has nothing to undo$"):
        undo(s, b)
    undo(s, a)
    with pytest.raises(SessionError, match="^A has nothing to undo$"):
        undo(s, a)


def test_an_edit_with_no_inverse_is_marked_undone_and_skipped(env):
    """A tab added stores inverse None: its undo applies nothing, reports it, and the next undo reaches the edit
    before it."""
    s, a, b = _people(env)
    s.submit_edit(TAB, _set("F2", "depth", 25.0), a)
    s.person = a                                         # a tab-list change is the session person's
    tid = s.add_tab("variables", "Sizes")
    out = undo(s, a)
    assert out["applied"] == [] and out["rebuilt"] == []
    assert out["skipped"] == [{"tab": None, "feature": None, "key": None, "reason": "no_inverse", "by": None}]
    assert out["summary"].startswith("Undo add_tab") and env.store().has_tab(tid)
    undo(s, a)
    assert _features(env)["F2"]["params"]["depth"] == 40.0


# --------------------------------------------------------------------------- through serve --hosted

B_HEADERS = {"X-Dev-Person": "b@example.test"}


def _post_edit(h, doc, edit, headers=None):
    status, body = h.request("POST", f"/documents/{doc}/tabs/T1/edit", headers, edit)
    return status, json.loads(body)


def test_served_undo_replies_and_pushes_undone_to_its_person_only(hosted):
    hosted.grant("b@example.test", "edit")
    hosted.start()
    doc = str(hosted.document)
    assert hosted.request("POST", f"/documents/{doc}/open")[0] == 200
    # the session's first edit also rewrites the seeded part refs: B makes it, so A's undos below carry none of it
    assert _post_edit(hosted, doc, {"op": "rename_feature", "feature": "F8", "name": "Chamfer B"}, B_HEADERS)[0] == 200
    assert _post_edit(hosted, doc, _set("F2", "depth", 20.0))[0] == 200           # A (the dev default person)
    assert _post_edit(hosted, doc, _set("F2", "depth", 30.0), B_HEADERS)[0] == 200
    assert _post_edit(hosted, doc, _set("F2", "depth2", 12.0))[0] == 200

    async def go():
        base = f"http://127.0.0.1:{hosted.port}/ws?document={doc}"
        async with aiohttp.ClientSession() as s, \
                s.ws_connect(f"{base}&client=bbbbbbb12", headers=B_HEADERS) as on_b, \
                s.ws_connect(f"{base}&client={CLIENT}") as on_a:
            await _next(on_b, "hello")
            await _next(on_a, "hello")
            loop = asyncio.get_running_loop()
            status, reply = await loop.run_in_executor(None, _post_edit, hosted, doc, {"op": "undo"})
            assert status == 200, reply
            assert reply["type"] == "undone" and reply["applied"][0]["key"] == "depth2" and reply["skipped"] == []
            pushed = await _next(on_a, "undone")
            assert pushed["of"] == reply["of"] and pushed["applied"] == reply["applied"]
            assert (await _next(on_b, "changed"))["rebuilt"] == ["T1"]
            status, reply = await loop.run_in_executor(None, _post_edit, hosted, doc, {"op": "undo"})
            assert status == 200 and reply["applied"] == []
            assert reply["skipped"] == [{"tab": "T1", "feature": "F2", "key": "depth", "reason": "changed",
                                         "by": "b"}]
            await _next(on_a, "undone")
            heard = []
            try:
                while True:
                    heard.append((await asyncio.wait_for(on_b.receive_json(), 1.5))["type"])
            except asyncio.TimeoutError:
                pass
            assert "undone" not in heard, heard
    asyncio.run(asyncio.wait_for(go(), 120))


def test_served_undo_with_nothing_to_undo_is_a_400_naming_the_person(hosted):
    hosted.grant("b@example.test", "edit")
    hosted.start()
    doc = str(hosted.document)
    assert hosted.request("POST", f"/documents/{doc}/open")[0] == 200
    before = hosted.microversions()
    status, body = _post_edit(hosted, doc, {"op": "undo"}, B_HEADERS)
    assert status == 400 and body["error"] == "b has nothing to undo", body
    status, body = _post_edit(hosted, doc, {"op": "redo"}, B_HEADERS)
    assert status == 400 and body["error"] == "b has nothing to redo", body
    assert hosted.microversions() == before
