"""Per-person undo and redo (I5.4, ADR 0019): a person's undo reverts their own last edit in the Workspace, not
the last edit anyone made.

`undo(session, person)` finds the person's latest Microversion in the session's Workspace that is neither undone
nor itself an undo, and applies its stored inverse (inverse.py) as a new Microversion by that person, with ops
`[{"op": "undo", "of": <its id>}, ...the inverse ops applied]` and the summary "Undo <its summary>".
`redo(session, person)` takes the person's latest undone Microversion and applies the inverse stored with the undo
of it (which re-makes the change, keeping feature and item ids), with ops `[{"op": "redo", "of": <its id>}, ...]`
and the summary "Redo <its summary>".

Which Microversions are done, undone or redoable comes from walking the person's own Microversions along the
parent chain, oldest first: an edit (or a redo) is done; an undo of X takes X off the done list and makes it
redoable; a redo of X takes it off the redoable list; a new edit that is neither clears the redoable list, so a
fresh edit ends the redo chain (as in any editor). A redo Microversion is an ordinary edit for a later undo.

Each inverse op is checked against the tab's data now, before anything is applied:

* a key-path op (`set_param`, `set_value`, `set_row`, `remove_row` with `expect`) whose current value is not its
  `expect` is skipped, reason "changed": someone changed that value since;
* a whole-feature op (`replace_feature`, `replace_item`, an id of `remove_items`) whose `expect_hash` no longer
  matches is a feature-level clash and is not applied, reason "clash";
* an op on a feature or item that no longer exists is skipped, reason "gone"; an add of one that exists again,
  reason "exists".

The other ops are applied, in order, as one batch. Undoing a change others built on is not blocked: their features
show the error. Each skipped entry is {tab, feature, key, reason, by}: `by` is the name of the last person whose
Microversion changed that value (or feature) after the undone one, None when nobody did.

A Drawing's ops are checked by drawing_inverse.check, per drawing item id.

A merge is undone by its merger like any edit of theirs: its inverse covers several tabs (merge_apply.py).

An edit whose Microversion has no inverse (None: a tab added, renamed or deleted) cannot be put
back. Its undo is still recorded, as a Microversion with only the undo op, so the person's next undo reaches the
edit before it; the reply skips it with reason "no_inverse". An inverse of [] (the edit changed no data) applies
nothing and is recorded the same way.

Both return {"type": "undone", "of", "microversion", "summary", "applied": [{tab, op, feature, key}], "skipped":
[...], "rebuilt": [tab ids]}. Nothing to undo (or redo) raises SessionError naming the person.
"""
from __future__ import annotations

import copy
import json

from ..session import SessionError
from . import drawing_inverse
from .inverse import feature_hash, inverse_ops, item_hash

UNDO, REDO = "undo", "redo"
_MISSING = object()


def undo(session, person):
    """Undo `person`'s (a person id) latest edit in the Workspace of `session` (a HostedSession). See the module
    docstring."""
    hist = _History(session.store)
    stack = hist.stacks(person)[0]
    if not stack:
        raise SessionError(f"{hist.name(person)} has nothing to undo")
    target = stack[-1]
    return _apply(session, hist, person, target, hist.inverse(target), UNDO, f"Undo {hist.summary(target)}")


def redo(session, person):
    """Redo `person`'s latest undone edit: apply the inverse stored with its undo. See the module docstring."""
    hist = _History(session.store)
    redoable = hist.stacks(person)[1]
    if not redoable:
        raise SessionError(f"{hist.name(person)} has nothing to redo")
    target, by_undo = redoable[-1]
    return _apply(session, hist, person, by_undo, hist.inverse(by_undo), REDO, f"Redo {hist.summary(target)}",
                  of=target)


# --------------------------------------------------------------------------- the history of a Workspace

class _History:
    """The Microversions of the store's Workspace, in parent-chain order (oldest first), read once."""

    def __init__(self, store):
        self.store = store
        rows = store.conn.execute(
            "SELECT id, parents, person, ops->0->>'op', ops->0->>'of', summary FROM microversion "
            "WHERE workspace = %s", (store._workspace(),)).fetchall()
        by_id = {r[0]: r for r in rows}
        chain, mv = [], store.head
        while mv is not None and mv in by_id:
            chain.append(by_id[mv])
            parents = by_id[mv][1]
            mv = parents[0] if parents else None
        chain.reverse()
        self.chain = [r[0] for r in chain]
        self.index = {mv: i for i, mv in enumerate(self.chain)}
        # the parent of the Workspace's first Microversion is the branch point, which another Workspace made
        self.rows = {r[0]: {"parent": r[1][0] if r[1] else None, "person": r[2], "op": r[3], "of": r[4],
                            "summary": r[5]} for r in chain}
        self._names = {}
        self._tabs = {}

    def stacks(self, person):
        """(done, redoable) of `person`: Microversion ids an undo may take, oldest first, and (undone id, the id of
        its undo) pairs a redo may take, oldest first."""
        done, redoable = [], []
        for mv in self.chain:
            row = self.rows[mv]
            if str(row["person"]) != str(person):
                continue
            if row["op"] == UNDO:
                of = self._id(row["of"])
                done = [x for x in done if x != of]
                redoable.append((of, mv))
            elif row["op"] == REDO:
                of = self._id(row["of"])
                redoable = [p for p in redoable if p[0] != of]
                done.append(mv)
            else:
                done.append(mv)
                redoable = []
        return done, redoable

    def _id(self, text):
        return next((mv for mv in self.chain if str(mv) == text), text)

    def summary(self, mv):
        return self.rows[mv]["summary"]

    def inverse(self, mv):
        return self.store.conn.execute("SELECT inverse FROM microversion WHERE id = %s", (mv,)).fetchone()[0]

    def tabs(self, mv):
        """The tab hash map of Microversion `mv` ({} for None)."""
        if mv is None:
            return {}
        if mv not in self._tabs:
            self._tabs[mv] = dict(self.store.conn.execute(
                "SELECT tabs FROM microversion WHERE id = %s", (mv,)).fetchone()[0])
        return self._tabs[mv]

    def parent(self, mv):
        return self.rows[mv]["parent"]

    def data(self, h, tab):
        return json.loads(self.store._read_content(h, f"tab {tab!r}").decode("utf-8"))

    def name(self, person):
        if person is None:
            return None
        key = str(person)
        if key not in self._names:
            row = self.store.conn.execute("SELECT name FROM person WHERE id = %s", (key,)).fetchone()
            self._names[key] = row[0] if row else key
        return self._names[key]

    def edited_tab(self, mv, inverse, kind_of):
        """The tab Microversion `mv` edited: the one tab of an inverse kind whose data changed against its parent,
        or, when several did (a consumer rebuilt too), the one whose inverse is `inverse`. None when none did."""
        before, after = self.tabs(self.parent(mv)), self.tabs(mv)
        moved = [t for t, h in after.items() if t in before and before[t] != h and kind_of(t) is not None]
        if len(moved) <= 1:
            return moved[0] if moved else None
        want = _canon(inverse)
        for t in moved:
            try:
                got = inverse_ops(self.data(before[t], t), self.data(after[t], t), kind_of(t))
            except ValueError:
                continue
            if _canon(got) == want:
                return t
        return None

    def last_changer(self, mv, tab, probe):
        """The name of the last person whose Microversion after `mv` changed `probe(tab data)`; None if nobody's
        did."""
        i = self.index.get(mv)
        if i is None:
            return None
        prev_hash = self.tabs(mv).get(tab)
        prev = probe(self.data(prev_hash, tab)) if prev_hash else _MISSING
        who = None
        for later in self.chain[i + 1:]:
            h = self.tabs(later).get(tab)
            if h == prev_hash:
                continue
            now = probe(self.data(h, tab)) if h else _MISSING
            if _canon(now) != _canon(prev):
                who = self.rows[later]["person"]
            prev_hash, prev = h, now
        return self.name(who)


def _canon(x):
    if x is _MISSING:
        return "\x00missing"
    return json.dumps(x, sort_keys=True, default=str)


# --------------------------------------------------------------------------- applying an inverse

def _apply(session, hist, person, source, inverse, verb, summary, of=None):
    """Check `inverse` (the inverse stored with Microversion `source`) against the tab's data now, apply what
    still fits as one Microversion by `person` with the marker op first, and return the reply."""
    of = source if of is None else of
    marker = {"op": verb, "of": str(of)}
    applied, skipped, rebuilt = [], [], []
    tab = None
    if inverse and "merge" in inverse[0]:                  # a merge's, over several tabs (merge_apply.py)
        from . import merge_apply
        applied, skipped, rebuilt = merge_apply.revert(
            session, inverse, person, marker, summary,
            lambda tab, probe: hist.last_changer(source, tab, probe))
        return {"type": "undone", "of": str(of), "microversion": str(session.store.head), "summary": summary,
                "applied": applied, "skipped": skipped, "rebuilt": rebuilt}
    if inverse is None:
        skipped.append({"tab": None, "feature": None, "key": None, "reason": "no_inverse", "by": None})
    elif inverse:
        tab = hist.edited_tab(source, inverse, session.tab_kind)
        if tab is None or not session.store.has_tab(tab):
            skipped.append({"tab": tab, "feature": None, "key": None, "reason": "gone", "by": None})
        else:
            kind = session.tab_kind(tab)
            data = json.loads(bytes(session.store.read_tab(tab)).decode("utf-8"))
            ops, refused = _check(kind, copy.deepcopy(inverse), data)
            for op, (feature, key, reason, probe) in refused:
                skipped.append({"tab": tab, "feature": feature, "key": key, "reason": reason,
                                "by": hist.last_changer(source, tab, probe)})
            if ops:
                rebuilt = session.submit_edits(tab, ops, person, prefix=[marker], summary=summary)
                applied = [{"tab": tab, "op": op["op"], **dict(zip(("feature", "key"), _where(kind, op)))}
                           for op in ops]
    if not applied:
        session.commit_marker([marker], person, summary)
    return {"type": "undone", "of": str(of), "microversion": str(session.store.head), "summary": summary,
            "applied": applied, "skipped": skipped, "rebuilt": rebuilt}


def _where(kind, op):
    """(feature, key) an op names, for the reply: a feature or item id (a list of them for a delete), and its key
    path; a Variable Studio row is (None, its index)."""
    if kind == "variables":
        return None, op.get("index")
    target = op.get("feature", op.get("item"))
    if isinstance(target, dict):
        target = target.get("id")
    if target is None and "ids" in op:
        target = list(op["ids"])
    return target, op.get("key")


def _check(kind, ops, data):
    """(ops to apply, [(op, (feature, key, reason, probe))] refused) for the inverse `ops` against tab data `data`.
    `probe(data)` reads what the refusal is about from a tab's data, to find who changed it."""
    if kind == "studio":
        return _check_studio(ops, data)
    if kind == "assembly":
        return _check_assembly(ops, data)
    if kind == "variables":
        return _check_variables(ops, data)
    if kind == "drawing":
        return drawing_inverse.check(ops, data)
    return ops, []


def _path(key):
    return list(key) if isinstance(key, list) else [key]


def _at(node, path):
    for k in path:
        if not isinstance(node, dict) or k not in node:
            return _MISSING
        node = node[k]
    return node


def _same(a, b):
    return _canon(a) == _canon(b)


def _check_studio(ops, data):
    features = {f["id"]: f for f in data.get("features") or []}
    present = set(features)
    keep, refused = [], []

    def feat_probe(fid):
        return lambda d: next((feature_hash(f) for f in d.get("features") or [] if f.get("id") == fid), None)

    def key_probe(fid, path):
        return lambda d: next((_at(f.get("params") or {}, path) for f in d.get("features") or []
                               if f.get("id") == fid), _MISSING)

    for op in ops:
        name = op.get("op")
        if name == "delete_features":
            ids = [i for i in op.get("ids") or [] if i in present]
            for i in op.get("ids") or []:
                if i not in present:
                    refused.append((op, (i, None, "gone", feat_probe(i))))
            if ids:
                keep.append({**op, "ids": ids})
                present.difference_update(ids)
            continue
        if name == "add_feature":
            fid = (op.get("feature") or {}).get("id")
            if fid in present:
                refused.append((op, (fid, None, "exists", feat_probe(fid))))
            else:
                keep.append(op)
                present.add(fid)
            continue
        fid = op["feature"].get("id") if isinstance(op.get("feature"), dict) else op.get("feature")
        key = op.get("key")
        if fid not in present or fid not in features:
            refused.append((op, (fid, key, "gone", feat_probe(fid))))
        elif name == "replace_feature" and "expect_hash" in op and feature_hash(features[fid]) != op["expect_hash"]:
            refused.append((op, (fid, None, "clash", feat_probe(fid))))
        elif name == "set_param" and "expect" in op and \
                not _same(_at(features[fid].get("params") or {}, _path(key)), op["expect"]):
            refused.append((op, (fid, key, "changed", key_probe(fid, _path(key)))))
        else:
            keep.append(op)
    return keep, refused


def _check_assembly(ops, data):
    lists = {lst: {x["id"]: x for x in data.get(lst) or []} for lst in
             ("instances", "mates", "groups", "relations", "connectors", "patterns")}
    present = {lst: set(items) for lst, items in lists.items()}
    keep, refused = [], []

    def find(iid):
        return next(((lst, items[iid]) for lst, items in lists.items() if iid in items and iid in present[lst]),
                    (None, None))

    def item_probe(lst, iid):
        return lambda d: next((item_hash(x) for x in d.get(lst) or [] if x.get("id") == iid), None)

    def key_probe(iid, path):
        def probe(d):
            if iid is None:
                return _at(d, path)
            for lst in lists:
                for x in d.get(lst) or []:
                    if x.get("id") == iid:
                        return _at(x, path)
            return _MISSING
        return probe

    for op in ops:
        name, lst = op.get("op"), op.get("list")
        if name == "remove_items":
            hashes = dict(op.get("expect_hashes") or {})
            ids = []
            for iid in op.get("ids") or []:
                item = lists.get(lst, {}).get(iid) if iid in present.get(lst, ()) else None
                if item is None:
                    refused.append((op, (iid, None, "gone", item_probe(lst, iid))))
                elif iid in hashes and item_hash(item) != hashes[iid]:
                    refused.append((op, (iid, None, "clash", item_probe(lst, iid))))
                else:
                    ids.append(iid)
            if ids:
                keep.append({**op, "ids": ids, "expect_hashes": {i: hashes[i] for i in ids if i in hashes}})
                present[lst].difference_update(ids)
            continue
        if name == "add_item":
            iid = (op.get("item") or {}).get("id")
            if iid in present.get(lst, ()):
                refused.append((op, (iid, None, "exists", item_probe(lst, iid))))
            else:
                keep.append(op)
                present.setdefault(lst, set()).add(iid)
            continue
        if name == "replace_item":
            iid = (op.get("item") or {}).get("id")
            item = lists.get(lst, {}).get(iid) if iid in present.get(lst, ()) else None
            if item is None:
                refused.append((op, (iid, None, "gone", item_probe(lst, iid))))
            elif "expect_hash" in op and item_hash(item) != op["expect_hash"]:
                refused.append((op, (iid, None, "clash", item_probe(lst, iid))))
            else:
                keep.append(op)
            continue
        if name == "set_value":
            iid, path = op.get("item"), _path(op.get("key"))
            node = data if iid is None else find(iid)[1]
            if node is None:
                refused.append((op, (iid, op.get("key"), "gone", key_probe(iid, path))))
            elif "expect" in op and not _same(_at(node, path), op["expect"]):
                refused.append((op, (iid, op.get("key"), "changed", key_probe(iid, path))))
            else:
                keep.append(op)
            continue
        keep.append(op)
    return keep, refused


def _check_variables(ops, data):
    rows = list(data.get("rows") or [])
    keep, refused = [], []

    def row_probe(i):
        return lambda d: (d.get("rows") or [])[i] if i < len(d.get("rows") or []) else None

    for op in ops:
        name, i = op.get("op"), op.get("index")
        if name in ("set_row", "remove_row") and "expect" in op:
            row = rows[i] if isinstance(i, int) and 0 <= i < len(rows) else None
            if row is None or not _same(row, op["expect"]):
                refused.append((op, (None, i, "changed", row_probe(i if isinstance(i, int) else 0))))
                continue
        keep.append(op)
        if name == "remove_row" and isinstance(i, int) and 0 <= i < len(rows):
            rows.pop(i)
        elif name == "add_row" and isinstance(i, int):
            rows.insert(i, {"name": op.get("name", ""), "expression": op.get("expression", "")})
        elif name == "set_row" and isinstance(i, int) and 0 <= i < len(rows):
            rows[i] = {**rows[i], **{k: op[k] for k in ("name", "expression") if k in op}}
    return keep, refused
