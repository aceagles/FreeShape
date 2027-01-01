"""Inverse ops (I5.2, I5.3, US-15): the edits that take a tab from `after` back to `before`.

`inverse_ops(before, after, kind)` reads two snapshots of one tab (its parsed tab data, or for a Part Studio
`history.snapshot`) and returns the ops, in order, that undo what changed between them. `kind` is the tab kind:
"studio" (the default), "assembly", "variables" or "drawing" (drawing_inverse.py). `RULES` names the inverse rule of every op of the engine
contract (`engine/contract.py`), per tab kind; `missing_rules()` lists the contract ops that have none.

Part Studio ("studio"), from the features list:

* a feature `after` added: {"op": "delete_features", "ids": [..]} (one op for all of them);
* a feature `after` removed: {"op": "add_feature", "feature": <the whole old feature>, "index": <its old index>},
  in old-index order, so each lands where it was;
* a changed params key path (history.changed_keys): {"op": "set_param", "feature", "key", "value": <old>,
  "expect": <new>}; `key` is the key itself for a top-level key, else the list of keys;
* a rename: {"op": "rename_feature", "feature", "name": <old name>};
* a suppress or unsuppress: {"op": "set_suppressed", "feature", "value": <old>};
* a sketch, or any change set_param cannot put back (a new type, a params key `before` lacks, a feature key other
  than name / suppressed / params): {"op": "replace_feature", "feature": <the whole old feature>,
  "expect_hash": feature_hash(<the new feature>)};
* a feature moved in the list: deleted and added again at its old index, as a removed one.

Assembly ("assembly"), from the item lists (ITEM_LISTS: instances, mates, groups, relations, connectors, patterns,
each item matched by its id) and the tab's own keys (name, uid, explode). The inverse uses the Assembly's raw
restore edits, which change the data as given and do not solve, so an edit's side effects (a solve moving other
instances, a mate's values, a relation's phase) are put back too:

* an item `after` added: {"op": "remove_items", "list", "ids": [..], "expect_hashes": {id: item_hash(<new item>)}};
* an item `after` removed: {"op": "add_item", "list", "item": <the whole old item>, "index": <its old index>};
* a changed key path inside an item (an instance's T, a mate's offset): {"op": "set_value", "item": <id>,
  "key": [..], "value": <old>, "expect": <new>}; a key one side lacks: {"op": "replace_item", "list",
  "item": <the whole old item>, "expect_hash": item_hash(<the new item>)};
* an instance whose `source` changed (set_standard_params: a Standard part's params): one replace_item with the
  whole old instance, after every other change. A raw restore edit re-reads the parts, which re-derives what the
  data holds from the source (the instance's part_name, a named connector frame in a mate), so a set_value per key
  would find its `expect` gone after the first; the last re-read, with the old source back, leaves them as before;
* a changed key of the tab itself: {"op": "set_value", "item": None, "key": [<key>], "value", "expect"};
* an item moved in its list: removed and added again at its old index.

`id_counter` is not put back: an id freed by an undone insert is never handed out again (I6.1, as desktop undo).

Variable Studio ("variables"), from the rows (matched by position, the common head and tail kept):

* a row `after` added: {"op": "remove_row", "index", "expect": <the new row>};
* a row `after` removed: {"op": "add_row", "name", "expression", "index"};
* a row changed in place: {"op": "set_row", "index", "name" and / or "expression": <old>, "expect": <the new row>}.

`expect`, `expect_hash` and `expect_hashes` let the undo refuse an inverse whose target has changed since. Rollback,
hidden features and open folders are a Per-person view (I5.5), not part of the model, so they get no inverse;
neither do Part Studio configurations, folders and part overrides yet (their rules say so).
"""
from __future__ import annotations

import copy
import hashlib
import json

from ..engine.contract import ASSEMBLY_OPS, DRAWING_OPS, STUDIO_OPS, VARIABLES_OPS
from ..history import _lcs_ids, changed_keys
from . import drawing_inverse

_OWN_OPS = ("name", "suppressed", "params")      # the feature keys an op other than replace_feature changes


def feature_hash(feature) -> str:
    """sha256 of the feature as canonical JSON (sorted keys, no spaces): the `expect_hash` of a replace_feature."""
    text = json.dumps(feature, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def inverse_ops(before, after, kind="studio") -> list:
    """The ops that take snapshot `after` of a tab of kind `kind` back to `before` (see the module docstring); []
    when nothing an inverse covers changed. Raises ValueError for a kind with no inverses."""
    if kind == "drawing":
        return drawing_inverse.inverse_ops(before, after)
    if kind == "assembly":
        return _assembly_inverse(before, after)
    if kind == "variables":
        return _variables_inverse(before, after)
    if kind != "studio":
        raise ValueError(f"no inverse ops for a {kind!r} tab")
    return _studio_inverse(before, after)


def _studio_inverse(before, after):
    old_list, new_list = before.get("features") or [], after.get("features") or []
    old = {f["id"]: f for f in old_list}
    new = {f["id"]: f for f in new_list}
    kept = _lcs_ids([f["id"] for f in old_list if f["id"] in new], [f["id"] for f in new_list if f["id"] in old])
    gone = [f["id"] for f in new_list if f["id"] not in old or f["id"] not in kept]       # added or moved
    ops = [{"op": "delete_features", "ids": gone}] if gone else []
    for f in new_list:
        if f["id"] in kept:
            ops += _feature_inverse(old[f["id"]], f)
    for i, f in enumerate(old_list):
        if f["id"] not in new or f["id"] not in kept:                                   # removed or moved
            ops.append({"op": "add_feature", "feature": copy.deepcopy(f), "index": i})
    return ops


def _feature_inverse(o, f):
    """The ops that turn feature `f` back into `o` (same id, same place in the list)."""
    if json.dumps(o, sort_keys=True, default=str) == json.dumps(f, sort_keys=True, default=str):
        return []
    if _needs_replace(o, f):
        return [{"op": "replace_feature", "feature": copy.deepcopy(o), "expect_hash": feature_hash(f)}]
    ops = []
    if o.get("name") != f.get("name"):
        ops.append({"op": "rename_feature", "feature": f["id"], "name": o.get("name")})
    if bool(o.get("suppressed")) != bool(f.get("suppressed")):
        ops.append({"op": "set_suppressed", "feature": f["id"], "value": bool(o.get("suppressed"))})
    op_, np_ = o.get("params") or {}, f.get("params") or {}
    for path in changed_keys(op_, np_):
        ops.append({"op": "set_param", "feature": f["id"], "key": path[0] if len(path) == 1 else list(path),
                    "value": copy.deepcopy(_at(op_, path)), "expect": copy.deepcopy(_at(np_, path))})
    return ops


def _needs_replace(o, f):
    if f.get("type") == "sketch" or o.get("type") != f.get("type"):
        return True
    if any(o.get(k) != f.get(k) for k in set(o) | set(f) if k not in _OWN_OPS and k != "id"):
        return True
    if any((k in o) != (k in f) for k in ("name", "suppressed")):
        return True              # rename_feature / set_suppressed write the key; they cannot take it away
    op_ = o.get("params") or {}
    return any(not _has(op_, path) for path in changed_keys(op_, f.get("params") or {}))


def _has(node, path):
    for k in path:
        if not isinstance(node, dict) or k not in node:
            return False
        node = node[k]
    return True


def _at(node, path):
    for k in path:
        node = node[k]
    return node


# =========================================================================== the rule of every contract op

_NO_CHANGE = "none: changes no model data, so it needs no inverse"
_VIEW = "none: a Per-person view setting (I5.5), not model data"
_DIFF = "the diff of the tab's data before and after (as the edit it undoes, any edit's)"
_ADDED = "remove_items of what it added, expect_hashes of each (positions relative to the view carrying it)"
_NOT_YET = "none yet: a Part Studio inverse reads the features list only; an undo of this edit changes nothing"

RULES = {
    "studio": {
        "set_param": "set_param of the changed key path, value <old>, expect <new>; replace_feature when the "
                     "path is new or gone",
        "replace_feature": "replace_feature with the whole old feature, expect_hash of the new one (or set_param "
                           "for each changed params key when that puts it back)",
        "add_feature": "delete_features of the added ids",
        "delete_features": "add_feature of each whole old feature at its old index",
        "set_suppressed": "set_suppressed with the old value",
        "set_rollback": _VIEW,
        "rename_feature": "rename_feature with the old name",
        "set_part_override": _NOT_YET,
        "set_features_hidden": _VIEW,
        "make_folder": _NOT_YET,
        "ungroup_folder": _NOT_YET,
        "remove_from_folder": _NOT_YET,
        "rename_folder": _NOT_YET,
        "set_folder_open": _VIEW,
        "set_folder_suppressed": "set_suppressed of each member feature with its old value",
        "set_configs": _NOT_YET,
        "set_active_config": _NOT_YET,
        "set_stored_build": _NO_CHANGE + " (a stored build, no undo step; an Import job lands it in one batch with the "
                            "add_feature, whose delete_features undoes both)",
        "undo": _DIFF, "redo": _DIFF,
        "save": _NO_CHANGE,
    },
    "assembly": {
        "move_instance": "set_value of each changed instance key (T of the moved instance and of any the solve "
                         "moved), value <old>, expect <new>",
        "set_hidden": "set_value [hidden] with the old value",
        "set_fixed": "set_value [fixed] with the old value, and T of any instance the solve moved",
        "set_suppressed": "set_value [suppressed] of the mate with the old value, and what the solve moved",
        "insert": "remove_items of the inserted instances, expect_hashes of each",
        "insert_step": ("remove_items of the inserted instances, expect_hashes of each (the held STEP blob stays; "
                        "the same for data or blob)"),
        "add_origin_connector": "remove_items of the added connector",
        "insert_standard": "remove_items of the fastened Mates it made, then of the inserted instances (one per hole, "
                           "or `quantity` free ones), expect_hashes of each; set_value of what the solve moved",
        "set_standard_params": "replace_item of each changed instance with the whole old one (old params and part "
                               "name), expect_hash of the new one, last; set_value of what the solve moved and of "
                               "each Mate's connector frame that followed the params",
        "rename": "set_value [name] of the instance or mate with the old name",
        "delete_instances": "add_item of each whole old instance at its old index, and of the mates, connectors, "
                            "groups and patterns it took with it; set_value of what else changed",
        "delete_mates": "add_item of each whole old mate at its old index; set_value of each relation's phase",
        "solve": "set_value of each changed key (T, mate values)",
        "refresh": "set_value of each changed key (part names, connector frames)",
        "move_begin": _NO_CHANGE + "; with T, point, turn or slide (its first move_to) as move_to",
        "move_to": "set_value [T] of each instance the drag moved (T, point, turn or slide alike), value <old>, "
                   "expect <new>, and of each mate value the move changed",
        "move_end": _NO_CHANGE + " when it has nothing to finish; a cut-short last move it finishes, or cancel: true "
                                 "putting every instance back where move_begin found it, as move_to",
        "add_relation": "remove_items of the added relation, expect_hashes of it",
        "replace_relation": "set_value of each changed key of the relation (its phase too), or replace_item with "
                            "the whole old relation when a key is new or gone",
        "set_relation_suppressed": "set_value [suppressed] of the relation with the old value, and [phase] when "
                                   "unsuppressing recaptured it",
        "delete_relation": "add_item of the whole old relation (its id, suppressed flag and phase) at its old index",
        "add_mate": "remove_items of the added mate; set_value of what the solve moved",
        "replace_mate": "set_value of each changed key of the mate, or replace_item with the whole old mate when "
                        "a key is new or gone; set_value of what the solve moved",
        "undo": _DIFF, "redo": _DIFF,
        "save": _NO_CHANGE,
        "set_value": "set_value of the same key with the old value, expect <new>",
        "add_item": "remove_items of the added item",
        "remove_items": "add_item of each whole old item at its old index",
        "replace_item": "replace_item with the whole old item, or set_value of each changed key",
    },
    "variables": {
        "add_row": "remove_row at the added index, expect the new row",
        "set_row": "set_row at the index with the old name / expression, expect the new row",
        "remove_row": "add_row with the old name and expression at the old index",
        "save": _NO_CHANGE,
    },
    "drawing": {
        "set_source": "set_value [source] with the old source, and of each dimension end that followed the new model",
        "set_sheet": "set_value [sheet, name] of each changed setting, value <old>, expect <new>",
        "add_base_view": _ADDED,
        "add_projected_view": _ADDED,
        "add_section_view": _ADDED,
        "add_detail_view": _ADDED,
        "move_view": "move_item of the moved view back, expect where it is now; what it carries comes with it",
        "delete_items": "add_item of each whole old view and annotation at its old index",
        "set_title": "set_value [title, cell] of each changed cell with the old text",
        "set_view": "set_value of each changed key of the view and of its projected views, and move_item back",
        "add_dimension": _ADDED,
        "set_dimension": "move_item of its text back; set_value of dp and text with the old values",
        "add_note": _ADDED,
        "add_balloon": _ADDED,
        "auto_balloons": _ADDED,
        "add_bom": _ADDED,
        "auto_layout": "remove_items of the views and annotations it laid out, then add_item of the old ones",
        "refresh": "set_value of each changed key of an annotation",
        "move_item": "move_item back, expect where it is now",
        "set_value": "set_value of the same key with the old value, expect <new>",
        "add_item": "remove_items of the added item",
        "remove_items": "add_item of each whole old item at its old index",
        "undo": _DIFF, "redo": _DIFF,
        "save": _NO_CHANGE,
    },
}

CONTRACT = {"studio": STUDIO_OPS, "assembly": ASSEMBLY_OPS, "drawing": DRAWING_OPS, "variables": VARIABLES_OPS}


def missing_rules(contract=None, rules=None) -> list:
    """[(kind, op)] for every op of `contract` ({kind: {op: doc}}, default the engine's) with no rule in `rules`
    (default RULES); [] when every op has one."""
    contract, rules = contract or CONTRACT, rules or RULES
    return [(kind, op) for kind, ops in contract.items() for op in ops if op not in rules.get(kind, {})]


# =========================================================================== Assembly

ITEM_LISTS = ("instances", "mates", "groups", "relations", "connectors", "patterns")
_ROOT_KEYS = ("name", "uid", "explode")
_ROOT_DEFAULTS = {"explode": {"steps": [], "amount": 1.0}}       # AssemblyDoc.from_data's default for an absent key


def item_hash(item) -> str:
    """The `expect_hash` of an Assembly item: feature_hash of the item as the tab data holds it."""
    return feature_hash(item)


def _root(data, key):
    return data.get(key, copy.deepcopy(_ROOT_DEFAULTS.get(key)))


def _assembly_inverse(before, after):
    removes, changes, adds, resourced = [], [], [], []
    for key in _ROOT_KEYS:
        o, n = _root(before, key), _root(after, key)
        if not _same_json(o, n):
            changes.append({"op": "set_value", "item": None, "key": [key], "value": copy.deepcopy(o),
                            "expect": copy.deepcopy(n)})
    for lst in ITEM_LISTS:
        old_list, new_list = before.get(lst) or [], after.get(lst) or []
        old = {x["id"]: x for x in old_list}
        new = {x["id"]: x for x in new_list}
        kept = _lcs_ids([x["id"] for x in old_list if x["id"] in new], [x["id"] for x in new_list if x["id"] in old])
        gone = [x for x in new_list if x["id"] not in kept]                       # added or moved
        if gone:
            removes.append({"op": "remove_items", "list": lst, "ids": [x["id"] for x in gone],
                            "expect_hashes": {x["id"]: item_hash(x) for x in gone}})
        for x in new_list:
            if x["id"] not in kept:
                continue
            o = old[x["id"]]
            if lst == "instances" and not _same_json(o.get("source"), x.get("source")):
                resourced.append({"op": "replace_item", "list": lst, "item": copy.deepcopy(o),
                                  "expect_hash": item_hash(x)})
            else:
                changes += _item_inverse(lst, o, x)
        adds += [{"op": "add_item", "list": lst, "item": copy.deepcopy(x), "index": i}
                 for i, x in enumerate(old_list) if x["id"] not in kept]          # removed or moved
    # what refers to an item goes before it, and comes back after it
    removes.sort(key=lambda op: -ITEM_LISTS.index(op["list"]))
    # an instance with its old source goes back last: the re-read after it re-derives what follows the source
    return removes + adds + changes + resourced


def _item_inverse(lst, o, n):
    """The ops that turn Assembly item `n` back into `o` (same id, same place in its list)."""
    if _same_json(o, n):
        return []
    paths = changed_keys(o, n)
    if any(not _has(o, p) or not _has(n, p) for p in paths):
        return [{"op": "replace_item", "list": lst, "item": copy.deepcopy(o), "expect_hash": item_hash(n)}]
    return [{"op": "set_value", "item": n["id"], "key": list(p), "value": copy.deepcopy(_at(o, p)),
             "expect": copy.deepcopy(_at(n, p))} for p in paths]


def _same_json(a, b):
    return json.dumps(a, sort_keys=True, default=str) == json.dumps(b, sort_keys=True, default=str)


# =========================================================================== Variable Studio

def _variables_inverse(before, after):
    old, new = before.get("rows") or [], after.get("rows") or []
    head = 0
    while head < min(len(old), len(new)) and _same_json(old[head], new[head]):
        head += 1
    tail = 0
    while tail < min(len(old), len(new)) - head and _same_json(old[-1 - tail], new[-1 - tail]):
        tail += 1
    o_mid, n_mid = old[head:len(old) - tail], new[head:len(new) - tail]
    ops = []
    common = min(len(o_mid), len(n_mid))
    for i in range(common):                                    # rows changed in place
        o, n = o_mid[i], n_mid[i]
        if _same_json(o, n):
            continue
        op = {"op": "set_row", "index": head + i}
        for k in ("name", "expression"):
            if o.get(k, "") != n.get(k, ""):
                op[k] = o.get(k, "")
        op["expect"] = copy.deepcopy(n)
        ops.append(op)
    for i in range(len(n_mid) - 1, common - 1, -1):            # rows added: removed from the last
        ops.append({"op": "remove_row", "index": head + i, "expect": copy.deepcopy(n_mid[i])})
    for i in range(common, len(o_mid)):                        # rows removed: added back in order
        ops.append({"op": "add_row", "name": o_mid[i].get("name", ""), "expression": o_mid[i].get("expression", ""),
                    "index": head + i})
    return ops
