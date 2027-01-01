"""Inverse ops of a Drawing tab's edits (PRD 2 I3.5), keyed by drawing item id (a view's or an annotation's).

`inverse_ops(before, after)` reads two snapshots of the tab's data and returns the restore edits of `DRAWING_OPS`
that take `after` back to `before`; `check(ops, data)` is undo.py's test of each against the tab's data now; `apply`
is what the engine runs for a restore edit. They cover the views, the annotations, the sheet, the title block and the
source; the parts list, the saved shape and the exact views follow the source.

* an added item: `remove_items`, with `expect_hashes` of what the edit made;
* a removed item: `add_item` of the whole old item at its old index, placed against where its view (`anchor_o`) is now;
* a moved item: `move_item` by the way back, `expect` the position it holds now;
* any other changed key of an item, the sheet or the title: `set_value` with the old value, `expect` the new one.

A position is taken relative to what carries the item (a view's parent, an annotation's view), so that moving a view
does not count as moving what sits on it: a person's undo of their own projected view removes it after another
person moved the base view. `move_item` takes everything on the item along, as `move_view` does. `with` on a
`move_item` names the view moves of the same inverse it compensates for; it is dropped when one of those is skipped.
An added view that has since got a view or an annotation the inverse does not remove stays ("clash").
"""
from __future__ import annotations

import copy
import hashlib
import json

from ..drawing import DIM_END_KEYS
from ..history import _lcs_ids

LISTS = ("views", "annots")
_ANCHOR = {"views": "parent", "annots": "view"}      # the key naming the view that carries an item
_POS = {"views": "o", "annots": "pos"}               # its paper position
_DERIVED = ("anchor",) + tuple(DIM_END_KEYS)         # an annotation's keys a model change rewrites
_TOL = 1e-6                                          # paper mm
_MISSING = object()


def _norm(x):
    """`x` with floats rounded to _TOL, so that a move and its way back compare equal."""
    if isinstance(x, float):
        return round(x, 6) + 0.0
    if isinstance(x, dict):
        return {k: _norm(v) for k, v in x.items()}
    if isinstance(x, (list, tuple)):
        return [_norm(v) for v in x]
    return x


def _canon(x):
    return "\x00missing" if x is _MISSING else json.dumps(_norm(x), sort_keys=True, separators=(",", ":"), default=str)


def _find(data, iid):
    """(list name, item) of the drawing item `iid`, or (None, None)."""
    for lst in LISTS:
        for x in data.get(lst) or []:
            if x.get("id") == iid:
                return lst, x
    return None, None


def _anchor(data, lst, item):
    """The view carrying `item`, or None."""
    vid = item.get(_ANCHOR[lst])
    return next((v for v in data.get("views") or [] if v.get("id") == vid), None) if vid else None


def rel_pos(data, iid):
    """Item `iid`'s position relative to the view that carries it (its own position on the paper when none does)."""
    lst, item = _find(data, iid)
    if item is None:
        return _MISSING
    at, base = item.get(_POS[lst]), _anchor(data, lst, item)
    if at is None or base is None:
        return at
    return [at[0] - base["o"][0], at[1] - base["o"][1]]


def fingerprint(data, iid):
    """The `expect_hashes` entry of item `iid`: its data with the position made relative and the derived keys out."""
    lst, item = _find(data, iid)
    if item is None:
        return None
    skip = (_POS[lst],) + (_DERIVED if lst == "annots" else ())
    plain = {k: v for k, v in item.items() if k not in skip}
    plain["rel"] = rel_pos(data, iid)
    return hashlib.sha256(_canon(plain).encode("utf-8")).hexdigest()


# --------------------------------------------------------------------------- the inverse

def _source(data):
    s = data.get("source")
    return {k: v for k, v in s.items() if k != "relpath"} if isinstance(s, dict) else s


def _set(item, key, old, new):
    op = {"op": "set_value", "item": item, "key": key}
    op.update({"remove": True} if old is _MISSING else {"value": copy.deepcopy(old)})
    op.update({"expect_missing": True} if new is _MISSING else {"expect": copy.deepcopy(new)})
    return op


def inverse_ops(before, after) -> list:
    """The restore edits that take a Drawing tab's data `after` back to `before`."""
    removes, moves, sets, adds, kept = [], [], [], [], {}
    for root in ("sheet", "title"):
        o, n = before.get(root) or {}, after.get(root) or {}
        sets += [_set(None, [root, k], o.get(k, _MISSING), n.get(k, _MISSING)) for k in sorted(set(o) | set(n))
                 if _canon(o.get(k, _MISSING)) != _canon(n.get(k, _MISSING))]
    for lst in LISTS:
        old_list, new_list = before.get(lst) or [], after.get(lst) or []
        old_ids, new_ids = {x["id"] for x in old_list}, {x["id"] for x in new_list}
        keep = _lcs_ids([x["id"] for x in old_list if x["id"] in new_ids],
                        [x["id"] for x in new_list if x["id"] in old_ids])
        kept[lst] = [x for x in new_list if x["id"] in keep]
        gone = [x["id"] for x in new_list if x["id"] not in keep]                   # added or reordered
        if gone:
            removes.insert(0, {"op": "remove_items", "list": lst, "ids": gone,    # annotations before views
                               "expect_hashes": {i: fingerprint(after, i) for i in gone}})
        for i, x in enumerate(old_list):
            if x["id"] not in keep:                                                 # removed or reordered
                base = _anchor(before, lst, x)
                adds.append({"op": "add_item", "list": lst, "item": copy.deepcopy(x), "index": i,
                             "anchor_o": None if base is None else list(base["o"])})
    shift, moved_by = {}, {}        # per view: how far the move_items carry it, and which of them do
    for lst in LISTS:
        olds = {x["id"]: x for x in before.get(lst) or []}
        for x in kept[lst]:
            o, iid, pos = olds[x["id"]], x["id"], _POS[lst]
            base = x.get(_ANCHOR[lst])
            carried, by = shift.get(base, [0.0, 0.0]), moved_by.get(base, [])
            if lst == "views":
                shift[iid], moved_by[iid] = carried, by
            if o.get(pos) is not None and x.get(pos) is not None:
                delta = [o[pos][k] - x[pos][k] - carried[k] for k in (0, 1)]
                if max(map(abs, delta)) > _TOL:
                    op = {"op": "move_item", "item": iid, "key": [pos], "delta": delta, "expect": rel_pos(after, iid)}
                    if by:
                        op["with"] = list(by)
                    moves.append(op)
                    if lst == "views":
                        shift[iid] = [o[pos][0] - x[pos][0], o[pos][1] - x[pos][1]]
                        moved_by[iid] = by + [iid]
            for k in sorted((set(o) | set(x)) - {pos}):
                if _canon(o.get(k, _MISSING)) != _canon(x.get(k, _MISSING)):
                    sets.append(_set(iid, [k], o.get(k, _MISSING), x.get(k, _MISSING)))
    ops = removes + moves + sets + adds
    if _canon(_source(before)) != _canon(_source(after)):       # last: re-reading the model may rewrite the ends
        ops.append(_set(None, ["source"], before.get("source"), after.get("source")))
    return ops


# --------------------------------------------------------------------------- the check before an undo

def _value(data, iid, key):
    """The value at set_value's `key` of item `iid` (None: of the tab)."""
    node = data if iid is None else _find(data, iid)[1]
    for k in key:
        if not isinstance(node, dict) or k not in node:
            return _MISSING
        node = node[k]
    return node


def _holds(data, op):
    """Whether a set_value's `expect` is what the data holds now."""
    now = _value(data, op.get("item"), op["key"])
    if op.get("expect_missing"):
        return now is _MISSING
    if "expect" not in op:
        return True
    if op["key"] == ["source"]:
        return _canon(_source({"source": now})) == _canon(_source({"source": op["expect"]}))
    return _canon(now) == _canon(op["expect"])


def _dependents(data, iid):
    """The ids of the views and annotations the view `iid` carries directly."""
    return sorted(x["id"] for lst in LISTS for x in data.get(lst) or [] if x.get(_ANCHOR[lst]) == iid)


def check(ops, data):
    """(ops to apply, [(op, (item id, key, reason, probe))] refused) for the inverse `ops` against tab data `data`,
    as undo._check_studio."""
    keep, refused, lost_moves = [], [], set()
    present = {x["id"] for lst in LISTS for x in data.get(lst) or []}

    def refuse(op, iid, key, reason, probe):
        refused.append((op, (iid, key, reason, probe)))

    def item_probe(iid):
        return lambda d: fingerprint(d, iid)

    going = set()
    for op in ops:
        if op["op"] != "remove_items":
            continue
        hashes = op.get("expect_hashes") or {}
        for iid in op["ids"]:
            if iid not in present:
                refuse(op, iid, None, "gone", item_probe(iid))
            elif iid in hashes and fingerprint(data, iid) != hashes[iid]:
                refuse(op, iid, None, "clash", item_probe(iid))
            else:
                going.add(iid)
    while True:                          # a view something else was put on since stays, and so does its parent
        used = [i for i in going if any(d not in going for d in _dependents(data, i))]
        if not used:
            break
        for iid in used:
            going.discard(iid)
            op = next(o for o in ops if o["op"] == "remove_items" and iid in o["ids"])
            refuse(op, iid, None, "clash", lambda d, i=iid: _dependents(d, i))

    for op in ops:
        name = op["op"]
        if name == "remove_items":
            ids = [i for i in op["ids"] if i in going]
            if ids:
                keep.append({**op, "ids": ids, "expect_hashes": {i: op["expect_hashes"][i] for i in ids}})
                present.difference_update(ids)
        elif name == "add_item":
            item = op["item"]
            iid, base = item["id"], item.get(_ANCHOR[op["list"]])
            if iid in present:
                refuse(op, iid, None, "exists", item_probe(iid))
            elif base and base not in present:
                refuse(op, iid, None, "gone", item_probe(base))
            else:
                keep.append(op)
                present.add(iid)
        elif name == "move_item":
            iid = op["item"]
            if lost_moves.intersection(op.get("with") or []):
                continue                    # it only made up for a move that is skipped
            if iid not in present:
                refuse(op, iid, op.get("key"), "gone", lambda d, i=iid: rel_pos(d, i))
                lost_moves.add(iid)
            elif _canon(rel_pos(data, iid)) != _canon(op["expect"]):
                refuse(op, iid, op.get("key"), "changed", lambda d, i=iid: rel_pos(d, i))
                lost_moves.add(iid)
            else:
                keep.append(op)
        elif name == "set_value":
            iid, key = op.get("item"), op["key"]
            probe = lambda d, i=iid, k=key: _value(d, i, k)      # noqa: E731
            if iid is not None and iid not in present:
                refuse(op, iid, key, "gone", probe)
            elif not _holds(data, op):
                refuse(op, iid, key, "changed", probe)
            else:
                keep.append(op)
        else:
            keep.append(op)
    return keep, refused


# --------------------------------------------------------------------------- the restore edits, in the engine

def _point(v, what):
    if (not isinstance(v, (list, tuple)) or len(v) != 2
            or any(isinstance(x, bool) or not isinstance(x, (int, float)) or not abs(x) < float("inf") for x in v)):
        raise ValueError(f"{what} is 2 finite numbers")
    return [float(x) for x in v]


def apply(doc, edit):
    """Run a restore edit (set_value, add_item, remove_items, move_item) on DrawingDoc `doc` as one undo step.
    Raises ValueError, changing nothing, when it does not fit the sheet."""
    op = edit.get("op")
    data = {"views": doc.views, "annots": doc.annots, "sheet": doc.sheet, "title": doc.title, "source": doc.source}

    def item(iid):
        found = _find(data, iid)[1]
        if found is None:
            raise ValueError(f"nothing with id {iid!r} on this drawing")
        return found

    if op == "set_value":
        iid, key = edit.get("item"), edit.get("key")
        root = iid is None
        if not isinstance(key, list) or len(key) != (2 if root and key[:1] != ["source"] else 1):
            raise ValueError("key is [sheet, name], [title, name], [source] or, of an item, [name]")
        if root and key != ["source"] and (key[0] not in ("sheet", "title") or key[1] not in data[key[0]]):
            raise ValueError(f"the drawing has no {key!r}")
        if not root and (item(iid) is None or key[0] in ("id", "parent", "view", "o", "pos")):
            raise ValueError(f"set_value does not change {key[0]!r}")
        if not _holds(data, edit):
            raise ValueError(f"{iid or 'the sheet'!r} {key!r} has changed since")
        if "value" not in edit and not edit.get("remove"):
            raise ValueError("set_value needs a value")
        doc.checkpoint()
        target = doc if key == ["source"] else data[key[0]] if root else item(iid)
        if key == ["source"]:
            doc.source = copy.deepcopy(edit.get("value"))
        elif edit.get("remove"):
            target.pop(key[-1], None)
        else:
            target[key[-1]] = copy.deepcopy(edit["value"])
    elif op == "add_item":
        lst, new = edit.get("list"), edit.get("item")
        if lst not in LISTS or not isinstance(new, dict) or not isinstance(new.get("id"), str):
            raise ValueError("add_item needs a list (views or annots) and an item with an id")
        if _find(data, new["id"])[1] is not None:
            raise ValueError(f"id {new['id']!r} is taken on this drawing")
        new = copy.deepcopy(new)
        new[_POS[lst]] = _point(new.get(_POS[lst]), _POS[lst])
        if new.get(_ANCHOR[lst]):
            base = item(new[_ANCHOR[lst]])
            if edit.get("anchor_o") is not None:             # its view has moved since: it comes back on it
                was = _point(edit["anchor_o"], "anchor_o")
                new[_POS[lst]] = [new[_POS[lst]][k] + base["o"][k] - was[k] for k in (0, 1)]
        items = data[lst]
        index = edit.get("index")
        doc.checkpoint()
        items.insert(index if isinstance(index, int) and 0 <= index <= len(items) else len(items), new)
        doc._counter = max(doc._counter, int("".join(c for c in new["id"] if c.isdigit()) or 0))
    elif op == "remove_items":
        lst, ids = edit.get("list"), edit.get("ids")
        if lst not in LISTS or not isinstance(ids, list):
            raise ValueError("remove_items needs a list (views or annots) and ids")
        hashes = edit.get("expect_hashes") or {}
        for iid in ids:
            if _find(data, iid)[0] != lst:
                raise ValueError(f"no {lst[:-1]} {iid!r} on this drawing")
            if iid in hashes and fingerprint(data, iid) != hashes[iid]:
                raise ValueError(f"{iid!r} has changed since")
            if any(d not in ids for d in _dependents(data, iid)):
                raise ValueError(f"{iid!r} still carries views or annotations")
        doc.checkpoint()
        setattr(doc, lst, [x for x in data[lst] if x["id"] not in ids])
    else:                                                    # move_item
        iid, delta = edit.get("item"), _point(edit.get("delta"), "delta")
        item(iid)
        if "expect" in edit and _canon(rel_pos(data, iid)) != _canon(edit["expect"]):
            raise ValueError(f"{iid!r} has moved since")
        doc.checkpoint()

        def shift(x, pos):
            if x.get(pos) is not None:
                x[pos] = [x[pos][0] + delta[0], x[pos][1] + delta[1]]

        lst, moved = _find(data, iid)
        shift(moved, _POS[lst])
        stack = [iid] if lst == "views" else []
        while stack:                                          # what the view carries comes along
            vid = stack.pop()
            for a in doc.annots:
                if a.get("view") == vid:
                    shift(a, "pos")
            for ch in doc.views:
                if ch.get("parent") == vid:
                    shift(ch, "o")
                    stack.append(ch["id"])
    doc.changed()
