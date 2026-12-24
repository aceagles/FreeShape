"""Inverse ops for Part Studio edits (I5.2, US-15): the edits that take a Part Studio from `after` back to `before`.

`inverse_ops(before, after)` reads two snapshots of one Part Studio (`history.snapshot`, or a tab's parsed .fshape
data: anything with a "features" list) and returns the ops, in order, that undo what changed between them:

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

`expect` and `expect_hash` let the undo refuse an inverse whose target has changed since. Rollback, hidden features
and open folders are a Per-person view (I5.5), not part of the model, so they get no inverse; neither do
configurations, folders and part overrides here.
"""
from __future__ import annotations

import copy
import hashlib
import json

from ..history import _lcs_ids, changed_keys

_OWN_OPS = ("name", "suppressed", "params")      # the feature keys an op other than replace_feature changes


def feature_hash(feature) -> str:
    """sha256 of the feature as canonical JSON (sorted keys, no spaces): the `expect_hash` of a replace_feature."""
    text = json.dumps(feature, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def inverse_ops(before, after) -> list:
    """The ops that take Part Studio snapshot `after` back to `before` (see the module docstring); [] when the
    features are the same."""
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
