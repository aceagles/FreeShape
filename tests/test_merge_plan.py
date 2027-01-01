"""The merge planner (freeshape/hosted/merge_plan.py, I3.1): hand-built Microversion rows in, a plan out. No database.

`Doc` keeps the rows and contents of one Document; `edit` records a Microversion as the Hosted service does: the ops as
they were sent, and the tab data after them."""
import copy
import hashlib
import json
import os
import random
import subprocess
import sys

import pytest

from freeshape.hosted import merge_plan as MP

T1 = "T1-aaaa"


class Doc:
    def __init__(self):
        self.rows, self.content, self.n = [], {}, 0

    def put(self, data):
        text = json.dumps(data, indent=1)
        h = hashlib.sha256(text.encode()).hexdigest()
        self.content[h] = text.encode()
        return h

    def load(self, h):
        return self.content[h]

    def row(self, i):
        return next(r for r in self.rows if r["id"] == i)

    def tabs(self, i):
        return {t: json.loads(self.content[h]) for t, h in self.row(i)["tabs"].items()}

    def manifest(self, i):
        return json.loads(self.content[self.row(i)["manifest_hash"]])

    def commit(self, parents, ops, tabs, manifest, kind="edit"):
        self.n += 1
        mid = f"m{self.n}"
        self.rows.append({"id": mid, "parents": list(parents), "created": self.n, "kind": kind, "ops": ops,
                          "tabs": {t: self.put(d) for t, d in tabs.items()}, "manifest_hash": self.put(manifest)})
        return mid

    def start(self, **tabs):
        """A first Microversion holding `tabs` {id with _ for -: (kind, data)}."""
        tabs = {t.replace("_", "-"): v for t, v in tabs.items()}
        entries = [{"id": t, "kind": k, "file": f"{t}.x", "name": f"Tab {t}"} for t, (k, _) in tabs.items()]
        return self.commit([], [{"op": "create"}], {t: d for t, (_, d) in tabs.items()},
                           {"name": "Doc", "tabs": entries})

    def edit(self, parent, ops, change, kind="edit"):
        """A Microversion on `parent`: `change(tabs, manifest)` makes in the data what `ops` did."""
        tabs, manifest = self.tabs(parent), self.manifest(parent)
        change(tabs, manifest)
        return self.commit([parent], ops if isinstance(ops, list) else [ops], tabs, manifest, kind)

    def plan(self, source, target):
        plan = MP.plan_merge(self.rows, source, target, self.load)
        assert json.loads(json.dumps(plan)) == plan
        return plan

    def merge(self, plan):
        """What the replay will record: the plan applied to the target, as a merge Microversion."""
        tabs, manifest = result(self, plan)
        ops = [{"op": "merge", "source": plan["source"], "base": plan["base"], "ids": plan["ids"]}]
        for e in plan["tabs"]:
            if e["action"] == "ops":
                ops += [{**op, "tab": e["tab"]} for op in e["ops"]]
            elif e["action"] != "delete":
                ops.append({"op": "write_tab", "tab": e["tab"], "hash": e["hash"]})
        return self.commit([plan["target"], plan["source"]], ops, tabs, manifest, "merge")


def feature(fid, type="extrude", name=None, **params):
    return {"id": fid, "type": type, "name": name or f"{type} {fid}", "suppressed": False, "params": params}


def studio(*features, **more):
    return "studio", {"features": list(features), "rollback": None, "overrides": {}, **more}


def find(data, fid, lst="features"):
    return next(f for f in data[lst] if f["id"] == fid)


def set_param(fid, key, value, tab=T1):
    def change(tabs, _m):
        find(tabs[tab], fid)["params"][key] = value
    return {"op": "set_param", "feature": fid, "key": key, "value": value}, change


def replace(f, tab=T1):
    def change(tabs, _m):
        feats = tabs[tab]["features"]
        feats[[x["id"] for x in feats].index(f["id"])] = copy.deepcopy(f)
    return {"op": "replace_feature", "feature": f}, change


def add(f, index=None, tab=T1):
    """Recorded as the browser sends it: without the id the engine gives the feature."""
    def change(tabs, _m):
        feats = tabs[tab]["features"]
        feats.insert(len(feats) if index is None else index, copy.deepcopy(f))
    return {"op": "add_feature", "feature": {k: v for k, v in f.items() if k != "id"}}, change


def delete(fid, tab=T1):
    def change(tabs, _m):
        tabs[tab]["features"] = [f for f in tabs[tab]["features"] if f["id"] != fid]
    return {"op": "delete_features", "ids": [fid]}, change


def put_tab(tab, kind, data, name=None):
    def change(tabs, m):
        tabs[tab] = copy.deepcopy(data)
        m["tabs"].append({"id": tab, "kind": kind, "file": f"{name or tab}.x", "name": name or tab})
    return {"op": "add_tab", "tab": tab, "kind": kind, "name": name or tab, "manifest": "x"}, change


def drop_tab(tab):
    def change(tabs, m):
        del tabs[tab]
        m["tabs"] = [e for e in m["tabs"] if e["id"] != tab]
    return {"op": "delete_tab", "tab": tab, "name": tab, "manifest": "x"}, change


def result(doc, plan):
    """(tabs, manifest) after the plan is applied to its target: a small model of the engine's edits."""
    tabs, manifest = doc.tabs(plan["target"]), plan["manifest"] or doc.manifest(plan["target"])
    for e in plan["tabs"]:
        if e["action"] == "delete":
            del tabs[e["tab"]]
        elif e["action"] in ("add", "write"):
            text = e["data"] if e["data"] is not None else doc.load(e["hash"]).decode()
            assert hashlib.sha256(text.encode()).hexdigest() == e["hash"]
            tabs[e["tab"]] = json.loads(text)
        else:
            for op in e["ops"]:
                apply(tabs[e["tab"]], copy.deepcopy(op))
    return tabs, manifest


def apply(d, op):
    name = op["op"]
    lst = d.get(op.get("list", "features"), [])
    ids = [x["id"] for x in lst]
    if name in ("add_feature", "add_item"):
        item = op.get("feature") or op["item"]
        assert item["id"] not in ids and 0 <= op["index"] <= len(lst)
        d.setdefault(op.get("list", "features"), lst).insert(op["index"], item)
    elif name in ("delete_features", "remove_items"):
        assert set(op["ids"]) <= set(ids)
        lst[:] = [x for x in lst if x["id"] not in op["ids"]]
    elif name in ("replace_feature", "replace_item"):
        item = op.get("feature") or op["item"]
        lst[ids.index(item["id"])] = item
    elif name == "set_param":
        keys = op["key"] if isinstance(op["key"], list) else [op["key"]]
        node = find(d, op["feature"])["params"]
        for k in keys[:-1]:
            node = node[k]
        node[keys[-1]] = op["value"]
    elif name == "rename_feature":
        find(d, op["feature"])["name"] = op["name"]
    elif name == "set_suppressed":
        find(d, op["feature"])["suppressed"] = op["value"]
    elif name == "set_part_override":
        d["overrides"].setdefault(op["part"], {}).update({k: v for k, v in op.items() if k not in ("op", "part")})
    elif name == "set_configs":
        d["configs"] = {"rows": op["rows"], "active": op["active"]}
    elif name == "make_folder":
        d.setdefault("folders", {})[op["folder"]] = {"name": op["name"], "open": True}
        for i in op["ids"]:
            find(d, i)["folder"] = op["folder"]
    elif name == "ungroup_folder":
        del d["folders"][op["folder"]]
        for f in lst:
            if f.get("folder") == op["folder"]:
                del f["folder"]
    elif name == "rename_folder":
        d["folders"][op["folder"]]["name"] = op["name"]
    elif name == "set_value":
        assert op["item"] is None
        d[op["key"][0]] = op["value"]
    elif name == "set_stored_build":
        d.setdefault("python_builds", {})[op["feature"]] = op["build"]
    else:
        assert name == "solve", name


def ids(data, lst="features"):
    return [x["id"] for x in data[lst]]


def keys(entries):
    return [(e["tab"], e["feature"], e["key"]) for e in entries]


@pytest.fixture
def doc():
    return Doc()


@pytest.fixture
def base(doc):
    return doc.start(T1_aaaa=studio(feature("F1", "sketch", sketch={"points": {"p1": [0, 0]}}),
                                    feature("F2", depth=10, angle=0, end={"type": "blind", "flip": False}),
                                    feature("F3", depth=5)))


# ------------------------------------------------------------------------------------------- common ancestor

def test_a_straight_branch_starts_at_the_branch_point(doc, base):
    s = doc.edit(base, *set_param("F2", "depth", 20))
    t = doc.edit(base, *set_param("F3", "depth", 6))
    assert MP.common_ancestor(doc.rows, s, t) == base
    assert doc.plan(s, t)["base"] == base


def test_a_second_merge_starts_at_the_source_head_of_the_first(doc, base):
    s = doc.edit(base, *set_param("F2", "depth", 20))
    t = doc.edit(base, *set_param("F2", "depth", 15))
    m = doc.merge(doc.plan(s, t))
    s2 = doc.edit(s, *set_param("F3", "depth", 7))
    plan = doc.plan(s2, m)
    assert plan["base"] == s and plan["clashes"] == []
    assert plan["tabs"][0]["ops"] == [{"op": "set_param", "feature": "F3", "key": "depth", "value": 7}]


def test_a_criss_cross_takes_the_newer_common_ancestor(doc, base):
    a = doc.edit(base, *set_param("F2", "depth", 20))
    b = doc.edit(base, *set_param("F3", "depth", 6))
    ab, ba = doc.merge(doc.plan(b, a)), doc.merge(doc.plan(a, b))
    assert MP.common_ancestor(doc.rows, ab, ba) == b
    assert MP.common_ancestor(list(reversed(doc.rows)), ba, ab) == b


def test_heads_with_no_history_in_common_or_a_missing_row_are_refused(doc, base):
    other = doc.start(T1_aaaa=studio())
    with pytest.raises(MP.PlanError, match="no history"):
        doc.plan(other, base)
    with pytest.raises(MP.PlanError, match="missing"):
        MP.plan_merge([r for r in doc.rows if r["id"] != base], doc.edit(base, *delete("F3")), other, doc.load)


# ------------------------------------------------------------------------------------------- clashes

def test_one_value_set_on_both_sides_is_one_clash_and_the_source_s_goes_in(doc, base):
    s = doc.edit(base, *set_param("F2", "depth", 20))
    t = doc.edit(base, *set_param("F2", "depth", 15))
    plan = doc.plan(s, t)
    assert keys(plan["clashes"]) == [(T1, "F2", ["params", "depth"])]
    c = plan["clashes"][0]
    assert (c["base"], c["target"], c["source"], c["feature_name"]) == (10, 15, 20, "extrude F2")
    assert find(result(doc, plan)[0][T1], "F2")["params"]["depth"] == 20


def test_equal_values_are_no_clash_and_other_keys_both_go_in(doc, base):
    s = doc.edit(doc.edit(base, *set_param("F2", "depth", 20)), *set_param("F2", "angle", 3))
    t = doc.edit(doc.edit(base, *set_param("F2", "depth", 20)), *set_param("F3", "depth", 8))
    plan = doc.plan(s, t)
    assert plan["clashes"] == [] and keys(plan["changes"]) == [(T1, "F2", ["params", "angle"])]
    got = result(doc, plan)[0][T1]
    assert find(got, "F2")["params"]["angle"] == 3 and find(got, "F3")["params"]["depth"] == 8


def test_a_value_set_and_put_back_does_not_overwrite_the_target(doc, base):
    s = doc.edit(base, *set_param("F2", "depth", 20))
    op, change = set_param("F2", "depth", 10)
    s = doc.edit(s, [{"op": "undo", "of": s}, {**op, "expect": 20}], change)
    plan = doc.plan(s, doc.edit(base, *set_param("F2", "depth", 15)))
    assert not plan["up_to_date"] and plan["tabs"] == plan["clashes"] == plan["changes"] == []


def test_a_sketch_replaced_on_both_sides_is_one_feature_clash(doc, base):
    def sketch(x):
        return replace(feature("F1", "sketch", sketch={"points": {"p1": [x, 0], "p2": [x, 9]}}))
    plan = doc.plan(doc.edit(base, *sketch(1)), doc.edit(base, *sketch(2)))
    assert keys(plan["clashes"]) == [(T1, "F1", None)]
    assert find(result(doc, plan)[0][T1], "F1")["params"]["sketch"]["points"]["p1"] == [1, 0]


def test_a_param_clashes_with_a_replace_of_the_whole_feature(doc, base):
    whole = feature("F2", name="extrude F2", depth=10, angle=45, end={"type": "blind", "flip": False})
    one, other = doc.edit(base, *set_param("F2", "depth", 20)), doc.edit(base, *replace(whole))
    plan = doc.plan(one, other)
    assert keys(plan["clashes"]) == [(T1, "F2", None)]
    params = find(result(doc, plan)[0][T1], "F2")["params"]
    assert params["depth"] == 20 and params["angle"] == 45
    plan = doc.plan(other, one)
    assert keys(plan["clashes"]) == [(T1, "F2", None)]
    assert find(result(doc, plan)[0][T1], "F2")["params"]["depth"] == 10


def test_a_nested_key_clashes_with_the_key_that_holds_it(doc, base):
    def nested(tabs, _m):
        find(tabs[T1], "F2")["params"]["end"]["flip"] = True
    fine = doc.edit(base, {"op": "set_param", "feature": "F2", "key": ["end", "flip"], "value": True}, nested)
    wide = doc.edit(base, *set_param("F2", "end", {"type": "through", "flip": False}))
    for s, t in ((fine, wide), (wide, fine)):
        assert keys(doc.plan(s, t)["clashes"]) == [(T1, "F2", ["params", "end"])]
    assert find(result(doc, doc.plan(fine, wide))[0][T1], "F2")["params"]["end"] == {"type": "through", "flip": True}


@pytest.mark.parametrize("kind, op", [("drawing", "add_note"), ("variables", "set_row")])
def test_a_drawing_or_variable_studio_changed_on_both_sides_is_one_tab_clash(doc, kind, op):
    b = doc.start(T1_aaaa=(kind, {"rows": [1]}))
    s, t = (doc.edit(b, {"op": op}, lambda tabs, _m, v=v: tabs[T1].update(rows=[1, v])) for v in (2, 3))
    plan = doc.plan(s, t)
    assert keys(plan["clashes"]) == [(T1, None, None)]
    assert plan["tabs"][0]["action"] == "write" and result(doc, plan)[0][T1]["rows"] == [1, 2]


def test_a_restore_clashes_with_a_param_as_one_tab(doc, base):
    def restored(tabs, _m):
        tabs[T1]["features"] = [feature("F2", depth=1, angle=1, end={}), feature("F3", depth=1)]
    r = doc.edit(base, {"op": "restore", "of": "m0"}, restored, kind="restore")
    e = doc.edit(doc.edit(base, *set_param("F2", "depth", 20)), *set_param("F3", "depth", 30))
    plan = doc.plan(e, r)
    assert keys(plan["clashes"]) == [(T1, None, None)]
    got = result(doc, plan)[0][T1]
    assert ids(got) == ["F2", "F3"] and find(got, "F2")["params"] == {"depth": 20, "angle": 1, "end": {}}
    plan = doc.plan(r, e)
    assert keys(plan["clashes"]) == [(T1, None, None)]
    assert result(doc, plan)[0][T1] == doc.tabs(r)[T1]


def test_an_op_the_planner_does_not_know_changes_the_whole_tab(doc, base):
    def change(tabs, _m):
        find(tabs[T1], "F2")["params"]["depth"] = 99
    plan = doc.plan(doc.edit(base, {"op": "from_the_future"}, change), base)
    assert [e["action"] for e in plan["tabs"]] == ["write"]


def test_a_drawing_that_only_followed_its_part_is_no_change(doc):
    b = doc.start(T1_aaaa=studio(feature("F2", depth=10)), T2_bbbb=("drawing", {"source": {"tab": T1}, "seen": 10}))

    def side(depth):
        op, change = set_param("F2", "depth", depth)

        def both(tabs, m):
            change(tabs, m)
            tabs["T2-bbbb"]["seen"] = depth
        return doc.edit(b, op, both)
    plan = doc.plan(side(20), side(15))
    assert keys(plan["clashes"]) == [(T1, "F2", ["params", "depth"])] and [e["tab"] for e in plan["tabs"]] == [T1]


# ------------------------------------------------------------------------------------------- skips and deletes

def test_an_edit_of_a_feature_the_target_deleted_is_one_skip(doc, base):
    plan = doc.plan(doc.edit(base, *set_param("F3", "depth", 9)), doc.edit(base, *delete("F3")))
    assert [(k["feature"], k["key"], k["reason"]) for k in plan["skips"]] == [("F3", ["params", "depth"], "deleted")]
    assert plan["tabs"] == plan["clashes"] == []


def test_a_delete_of_a_feature_the_target_edited_is_one_clash_and_goes_in(doc, base):
    plan = doc.plan(doc.edit(base, *delete("F3")), doc.edit(base, *set_param("F3", "depth", 9)))
    assert keys(plan["clashes"]) == [(T1, "F3", None)] and plan["clashes"][0]["source"] is None
    assert plan["tabs"][0]["ops"] == [{"op": "delete_features", "ids": ["F3"]}]


def test_the_gate_s_scenario_gives_one_clash_one_skip_and_both_additions(doc, base):
    s = doc.edit(base, *set_param("F2", "depth", 20))
    s = doc.edit(s, *add(feature("F4-ssss", "fillet", radius=1, edges=[{"part": "F2/0"}])))
    s = doc.edit(s, *set_param("F3", "depth", 9))
    s = doc.edit(s, *add(feature("F5-ssss", depth=1)))
    t = doc.edit(base, *set_param("F2", "depth", 15))
    t = doc.edit(doc.edit(t, *delete("F3")), *add(feature("F4-tttt", depth=2)))
    plan = doc.plan(s, t)
    assert keys(plan["clashes"]) == [(T1, "F2", ["params", "depth"])]
    assert [k["feature"] for k in plan["skips"]] == ["F3"]
    assert [c["feature"] for c in plan["changes"] if c["action"] == "add"] == ["F4-ssss", "F5-ssss"]
    assert ids(result(doc, plan)[0][T1]) == ["F1", "F2", "F4-ssss", "F5-ssss", "F4-tttt"]
    m = doc.merge(plan)
    plan = doc.plan(doc.edit(s, *set_param("F4-ssss", "radius", 2)), m)
    assert plan["clashes"] == [] and plan["skips"] == []
    assert plan["tabs"][0]["ops"] == [{"op": "set_param", "feature": "F4-ssss", "key": "radius", "value": 2}]


# ------------------------------------------------------------------------------------------- additions and ids

def test_an_addition_goes_after_the_feature_before_it_in_the_source(doc, base):
    s = doc.edit(base, *add(feature("F4-ssss"), 1))
    s = doc.edit(s, *add(feature("F5-ssss"), 0))
    t = doc.edit(base, *add(feature("F4-tttt")))
    assert ids(result(doc, doc.plan(s, t))[0][T1]) == ["F5-ssss", "F1", "F4-ssss", "F2", "F3", "F4-tttt"]


def test_a_pre_hosting_feature_id_added_on_both_sides_is_re_keyed_in_the_source(doc, base):
    s = doc.edit(base, *add(feature("F7", depth=1)))
    s = doc.edit(s, *set_param("F7", "depth", 2))
    s = doc.edit(s, *add(feature("F8-ssss", "fillet", name="F7 edge", edges=[
        {"part": "F7/0", "name": "E2;SKT;:HF1:4,E;:G;XTR;:HF7:8,F"}, {"part": "F70/0"}])))
    s = doc.edit(s, *set_param("F3", "up_to", {"part": "F7/0.1"}))
    t = doc.edit(base, *add(feature("F7", depth=50)))
    plan = doc.plan(s, t)
    [r] = plan["rekeyed"]
    new = r["new"]
    assert r == {"kind": "feature", "tab": T1, "old": "F7", "new": new} and new.startswith("F7-") and len(new) == 7
    got = result(doc, plan)[0][T1]
    assert find(got, "F7")["params"]["depth"] == 50 and find(got, new)["params"]["depth"] == 2
    f8 = find(got, "F8-ssss")
    assert f8["name"] == "F7 edge" and f8["params"]["edges"] == [
        {"part": f"{new}/0", "name": f"E2;SKT;:HF1:4,E;:G;XTR;:H{new}:8,F"}, {"part": "F70/0"}]
    later = {"op": "set_param", "feature": "F3", "key": "up_to", "value": {"part": f"{new}/0.1"}}
    assert later in plan["tabs"][0]["ops"]
    # the next merges, both ways, know the two F7s apart
    m = doc.merge(plan)
    again = doc.plan(doc.edit(s, *set_param("F7", "depth", 3)), m)
    assert again["clashes"] == again["rekeyed"] == []
    assert again["tabs"][0]["ops"] == [{"op": "set_param", "feature": new, "key": "depth", "value": 3}]
    back = doc.plan(doc.edit(m, *set_param(new, "depth", 4)), s)
    assert back["clashes"] == [] and [x["old"] for x in back["rekeyed"]] == ["F7"]
    got = result(doc, back)[0][T1]
    assert find(got, "F7")["params"]["depth"] == 4 and find(got, back["rekeyed"][0]["new"])["params"]["depth"] == 50


def test_a_pre_hosting_tab_id_added_on_both_sides_is_re_keyed_with_its_links(doc, base):
    s = doc.edit(base, *put_tab("T2", *studio(feature("F1", depth=1), _tab_id="T2"), name="Arm"))
    s = doc.edit(s, *put_tab("T3-ssss", "assembly", {"instances": [
        {"id": "I1", "source": {"kind": "studio", "tab": "T2", "part": "F1/0"}},
        {"id": "I2", "source": {"kind": "studio", "tab": "T2", "document": "other", "version": "v1"}}]}))
    t = doc.edit(base, *put_tab("T2", *studio(feature("F1", depth=2)), name="Arm"))
    plan = doc.plan(s, t)
    [r] = plan["rekeyed"]
    tabs, manifest = result(doc, plan)
    assert r["kind"] == "tab" and [e["id"] for e in manifest["tabs"]] == [T1, r["new"], "T3-ssss", "T2"]
    assert len({e["file"] for e in manifest["tabs"]}) == 4
    assert tabs["T2"]["features"][0]["params"]["depth"] == 2
    assert tabs[r["new"]]["features"][0]["params"]["depth"] == 1 and tabs[r["new"]]["_tab_id"] == r["new"]
    assert [i["source"]["tab"] for i in tabs["T3-ssss"]["instances"]] == [r["new"], "T2"]
    assert next(e for e in plan["tabs"] if e["tab"] == r["new"])["blobs_from"] == "T2"


def test_merging_back_and_forth_keeps_same_numbered_items_apart(doc):
    """Two Workspaces that each made an I3 merge both ways and again: each I3 stays one part with its own place."""
    def places(head):
        return sorted(i["T"][0][3] for i in doc.tabs(head)["A-aaaa"]["instances"])

    b = doc.start(A_aaaa=assembly([inst("I1")]))
    alt = asm_edit(doc, b, "insert", instances=[inst("I1"), inst("I3", 1.0)])
    main = asm_edit(doc, b, "insert", instances=[inst("I1"), inst("I3", 2.0)])
    main = doc.merge(doc.plan(alt, main))
    back = doc.plan(main, alt)
    assert back["clashes"] == back["skips"] == []
    alt = doc.merge(back)
    assert places(main) == places(alt) == [0.0, 1.0, 2.0]
    moved = [inst(i["id"], 9.0 if i["T"][0][3] == 2.0 else i["T"][0][3])           # alt moves the part main made
             for i in doc.tabs(alt)["A-aaaa"]["instances"]]
    alt = asm_edit(doc, alt, "move_instance", instances=moved)
    plan = doc.plan(alt, main)
    assert plan["clashes"] == plan["rekeyed"] == [] and keys(plan["changes"]) == [("A-aaaa", "I3", None)]
    assert places(doc.merge(plan)) == [0.0, 1.0, 9.0]


# ------------------------------------------------------------------------------------------- the tab list

def test_tabs_added_renamed_and_deleted_merge(doc):
    b = doc.start(T1_aaaa=studio(feature("F1")), T2_bbbb=studio(), T3_cccc=studio(),
                  T4_dddd=studio(feature("F1", depth=1)))

    def rename(tab, name):
        def change(_tabs, m):
            next(e for e in m["tabs"] if e["id"] == tab)["name"] = name
        return {"op": "rename_tab", "tab": tab, "name": name, "manifest": "x"}, change
    s = doc.edit(b, *put_tab("T5-ssss", *studio()))
    s = doc.edit(doc.edit(s, *rename("T2-bbbb", "S")), *drop_tab("T3-cccc"))
    s = doc.edit(doc.edit(s, *drop_tab("T4-dddd")), {"op": "rename", "name": "New"}, lambda _t, m: m.update(name="New"))
    t = doc.edit(b, *put_tab("T5-tttt", *studio()))
    t = doc.edit(doc.edit(t, *rename("T2-bbbb", "T")), *set_param("F1", "depth", 2, "T4-dddd"))
    plan = doc.plan(s, t)
    tabs, manifest = result(doc, plan)
    assert set(tabs) == {T1, "T2-bbbb", "T5-ssss", "T5-tttt"} == {e["id"] for e in manifest["tabs"]}
    assert manifest["name"] == plan["document_name"] == "New"
    assert next(e for e in manifest["tabs"] if e["id"] == "T2-bbbb")["name"] == "S"
    assert sorted(keys(plan["clashes"]), key=str) == [("T2-bbbb", None, ["name"]), ("T4-dddd", None, None)]


def test_a_tab_the_target_links_to_is_not_deleted_and_an_edit_of_a_deleted_tab_is_skipped(doc):
    b = doc.start(T1_aaaa=studio(feature("F1")), T2_bbbb=studio(feature("F1")))
    linking = put_tab("T3-tttt", "assembly", {"instances": [{"id": "I1", "source": {"kind": "studio", "tab": T1}}]})
    plan = doc.plan(doc.edit(b, *drop_tab(T1)), doc.edit(b, *linking))
    assert [(k["tab"], k["reason"]) for k in plan["skips"]] == [(T1, "linked")] and plan["tabs"] == []
    plan = doc.plan(doc.edit(b, *set_param("F1", "depth", 3, "T2-bbbb")), doc.edit(b, *drop_tab("T2-bbbb")))
    assert [(k["tab"], k["feature"], k["reason"]) for k in plan["skips"]] == [("T2-bbbb", None, "deleted")]


# ------------------------------------------------------------------------------------------- Assembly

def inst(i, x=0.0, **more):
    return {"id": i, "name": f"Part {i}", "source": {"kind": "studio", "tab": T1, "part": "F1/0"},
            "T": [[1.0, 0.0, 0.0, x]], **more}


def mate(i, a, b, offset=0.0):
    return {"id": i, "name": f"Mate {i}", "a": {"inst": a}, "b": {"inst": b}, "offset": offset}


def assembly(instances, mates=(), **more):
    return "assembly", {"instances": list(instances), "mates": list(mates), "groups": [], "relations": [], **more}


def asm_edit(doc, parent, op, **lists):
    return doc.edit(parent, {"op": op}, lambda tabs, _m: tabs["A-aaaa"].update(copy.deepcopy(lists)))


def asm_result(doc, plan):
    return result(doc, plan)[0]["A-aaaa"]


def test_assembly_changes_clash_per_item_and_same_numbered_additions_both_survive(doc):
    i1, i2, m1 = inst("I1"), inst("I2"), mate("M1", "I1", "I2")
    b = doc.start(A_aaaa=assembly([i1, i2], [m1]))
    s = asm_edit(doc, b, "insert", instances=[inst("I1", 5.0), i2, inst("I3", 7.0)],
                 mates=[m1, mate("M4", "I3", "I1")])
    t = asm_edit(doc, b, "insert", instances=[inst("I1", 6.0), inst("I2", 1.0), inst("I3", 8.0, _brep_blob="k")],
                 mates=[m1, mate("M4", "I3", "I2")])
    plan = doc.plan(s, t)
    assert keys(plan["clashes"]) == [("A-aaaa", "I1", None)]
    new = {r["old"]: r["new"] for r in plan["rekeyed"]}
    got = asm_result(doc, plan)
    assert ids(got, "instances") == ["I1", "I2", new["I3"], "I3"]
    assert [find(got, i, "instances")["T"][0][3] for i in ("I1", "I2", "I3", new["I3"])] == [5.0, 1.0, 8.0, 7.0]
    assert all(i.replace("_", "").isalnum() for i in new.values())           # what a Context accepts as an instance id
    assert find(got, new["M4"], "mates")["a"]["inst"] == new["I3"] and find(got, "M4", "mates")["a"]["inst"] == "I3"
    assert plan["tabs"][0]["ops"][-1] == {"op": "solve"}


def test_an_instance_deleted_on_one_side_takes_the_other_side_s_mates_with_it(doc):
    i1, i2, i3 = inst("I1"), inst("I2"), inst("I3")
    b = doc.start(A_aaaa=assembly([i1, i2, i3]))
    gone = asm_edit(doc, b, "delete_instances", instances=[i1, i3])
    mated = asm_edit(doc, b, "add_mate", mates=[mate("M4", "I1", "I2"), mate("M5", "I1", "I3")],
                     groups=[{"id": "G6", "name": "G", "instances": ["I1", "I2", "I3"]}])
    plan = doc.plan(mated, gone)
    assert [(k["feature"], k["reason"]) for k in plan["skips"]] == [("M4", "deleted")]
    got = asm_result(doc, plan)
    assert ids(got, "mates") == ["M5"] and got["groups"][0]["instances"] == ["I1", "I3"]
    plan = doc.plan(gone, mated)
    assert [c["feature"] for c in plan["clashes"]] == ["M4", "G6"]
    got = asm_result(doc, plan)
    assert ids(got, "mates") == ["M5"] and got["groups"][0]["instances"] == ["I1", "I3"]


def test_a_mate_the_target_moved_to_an_instance_the_source_deleted_goes_too(doc):
    parts = [inst("I1"), inst("I2"), inst("I3")]
    b = doc.start(A_aaaa=assembly(parts, [mate("M4", "I1", "I2")]))
    s = asm_edit(doc, b, "delete_instances", instances=parts[:2])
    t = asm_edit(doc, b, "replace_mate", mates=[mate("M4", "I1", "I3")])
    plan = doc.plan(s, t)
    assert keys(plan["clashes"]) == [("A-aaaa", "M4", None)] and asm_result(doc, plan)["mates"] == []


# ------------------------------------------------------------------------------------------- the rest of a Part Studio

def test_overrides_configurations_and_folders_merge(doc, base):
    def grouped(tabs, _m):
        d = tabs[T1]
        d["folders"] = {"D1": {"name": "Body", "open": True}}
        for f in d["features"][1:]:
            f["folder"] = "D1"
    s = doc.edit(base, {"op": "make_folder", "ids": ["F2", "F3"]}, grouped)
    s = doc.edit(s, {"op": "set_part_override", "part": "F2/0", "color": [1, 0, 0]},
                 lambda tabs, _m: tabs[T1].update(overrides={"F2/0": {"color": [1, 0, 0]}}))
    s = doc.edit(s, {"op": "set_configs"},
                 lambda tabs, _m: tabs[T1].update(configs={"rows": [{"name": "L"}], "active": 0}))
    t = doc.edit(base, {"op": "set_part_override", "part": "F2/0", "name": "Lid"},
                 lambda tabs, _m: tabs[T1].update(overrides={"F2/0": {"name": "Lid"}}))
    plan = doc.plan(s, t)
    got = result(doc, plan)[0][T1]
    assert plan["clashes"] == [] and got["overrides"] == {"F2/0": {"name": "Lid", "color": [1, 0, 0]}}
    assert got["configs"]["rows"] == [{"name": "L"}] and got["folders"]["D1"]["name"] == "Body"
    split = doc.plan(s, doc.edit(base, *add(feature("F4-tttt"), 2)))
    assert [(k["feature"], k["reason"]) for k in split["skips"]] == [("D1", "unsupported")]


def test_any_run_of_edits_merges_into_an_unchanged_target_exactly(doc, base):
    """Into a target with no changes, the plan gives the source's features, whatever was done to them."""
    rng = random.Random(7)
    for round_ in range(60):
        s = base
        for n in range(rng.randint(1, 8)):
            have = doc.tabs(s)[T1]["features"]
            pick = rng.choice(have)["id"] if have else None
            what = rng.choice(["add", "add", "set", "delete", "move"]) if have else "add"
            if what == "add":
                edit = add(feature(f"F{n}-r{round_:03d}", depth=n), rng.randint(0, len(have)))
            elif what == "set":
                edit = set_param(pick, "depth", rng.random())
            elif what == "delete":
                edit = delete(pick)
            else:
                def edit_(tabs, _m, pick=pick, to=rng.randint(0, len(have) - 1)):
                    feats = tabs[T1]["features"]
                    feats.insert(to, feats.pop([f["id"] for f in feats].index(pick)))
                edit = {"op": "add_feature"}, edit_
            s = doc.edit(s, *edit)
        plan = doc.plan(s, base)
        assert plan["clashes"] == plan["skips"] == []
        assert result(doc, plan)[0][T1]["features"] == doc.tabs(s)[T1]["features"]


# ------------------------------------------------------------------------------------------- the plan itself

def test_a_source_the_target_already_holds_is_up_to_date(doc, base):
    t = doc.edit(base, *set_param("F2", "depth", 15))
    plan = doc.plan(base, t)
    assert plan["up_to_date"] and plan["manifest"] is None
    assert plan["tabs"] == plan["changes"] == plan["clashes"] == plan["skips"] == plan["rekeyed"] == []


def test_the_hash_is_equal_for_equal_inputs_and_changes_with_either_head(doc, base):
    s, t = doc.edit(base, *add(feature("F7", depth=1))), doc.edit(base, *add(feature("F7", depth=2)))
    first = doc.plan(s, t)
    assert first == doc.plan(s, t) and first["hash"] == MP.plan_hash(first) and first["rekeyed"]
    s2, t2 = doc.edit(s, *set_param("F2", "depth", 1)), doc.edit(t, {"op": "save"}, lambda *_: None)
    assert len({first["hash"], doc.plan(s2, t)["hash"], doc.plan(s, t2)["hash"]}) == 3


def test_every_contract_op_has_a_key_rule():
    from freeshape.engine import contract as C
    ops = {"studio": C.STUDIO_OPS, "assembly": C.ASSEMBLY_OPS, "drawing": C.DRAWING_OPS, "variables": C.VARIABLES_OPS}
    assert {k: set(v) for k, v in MP.KEY_RULES.items()} == {k: set(v) for k, v in ops.items()}


def test_the_planner_imports_no_database_geometry_or_server():
    code = ("import freeshape.hosted.merge_plan, sys; "
            "assert not {'psycopg', 'OCP', 'aiohttp', 'freeshape.serve'} & set(sys.modules)")
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    subprocess.run([sys.executable, "-c", code], check=True, cwd=root)


def test_the_engine_accepts_a_plan_s_ops(doc):
    """The ops of one plan through the real engine: re-keyed feature, folder, override, delete, rename."""
    from freeshape.document import PartStudioDoc
    from freeshape.engine import InProcessEngine
    new = PartStudioDoc()
    new.features = [feature("F1", "variable", expr="1"), feature("F2", "variable", expr="2"),
                    feature("F3", "variable", expr="3")]
    for f in new.features:
        f["params"]["name"] = f["id"].lower()
    b = doc.start(T1_aaaa=("studio", json.loads(new.to_data())))

    def var(expr):
        f = feature("F7", "variable", expr=expr)
        f["params"]["name"] = f"v{expr}"
        return f

    def grouped(tabs, _m):
        tabs[T1]["folders"] = {"D1": {"name": "Top", "open": True}}
        for f in tabs[T1]["features"][:2]:
            f["folder"] = "D1"
    s = doc.edit(doc.edit(b, *add(var("70"), 1)), {"op": "make_folder", "ids": ["F1", "F7"]}, grouped)
    s = doc.edit(doc.edit(s, *delete("F3")), *set_param("F2", "expr", "22"))
    t = doc.edit(b, *add(var("71")))
    plan = doc.plan(s, t)
    with InProcessEngine() as eng:
        eng.open_tab_data("studio", doc.load(doc.row(t)["tabs"][T1]), T1, "Tab")
        for op in plan["tabs"][0]["ops"]:
            eng.submit_edit(T1, op)
        got = json.loads(eng.tab_data(T1))
    want = result(doc, plan)[0][T1]
    assert got["features"] == want["features"] and got["folders"] == want["folders"]
    assert ids(got) == ["F1", plan["rekeyed"][0]["new"], "F2", "F7"] and find(got, "F2")["params"]["expr"] == "22"


def test_the_engine_accepts_an_assembly_plan_s_ops(doc):
    """Adds, a replace, a remove and the closing solve through the real engine, which checks each raw edit."""
    from freeshape.assembly import AssemblyDoc
    from freeshape.engine import InProcessEngine

    def part(i, x=0.0, **more):
        T = [[1.0, 0.0, 0.0, x], [0.0, 1.0, 0.0, 0.0], [0.0, 0.0, 1.0, 0.0], [0.0, 0.0, 0.0, 1.0]]
        return {**inst(i), "T": T, "fixed": False, "hidden": False, **more}
    data = json.loads(AssemblyDoc().to_data())
    b = doc.start(A_aaaa=("assembly", {**data, "instances": [part("I1"), part("I2")]}))
    s = asm_edit(doc, b, "insert", instances=[part("I1", 5.0), part("I3", 7.0)])
    t = asm_edit(doc, b, "insert", instances=[part("I1"), part("I2"), part("I3", 8.0)])
    plan = doc.plan(s, t)
    with InProcessEngine() as eng:
        eng.open_tab_data("assembly", doc.load(doc.row(t)["tabs"]["A-aaaa"]), "A-aaaa", "Tab")
        for op in plan["tabs"][0]["ops"]:
            eng.submit_edit("A-aaaa", op)
        got = json.loads(eng.tab_data("A-aaaa"))
    assert [(i["id"], i["T"][0][3]) for i in got["instances"]] == [
        ("I1", 5.0), (plan["rekeyed"][0]["new"], 7.0), ("I3", 8.0)]
