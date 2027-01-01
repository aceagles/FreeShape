"""merge_plan (I3.1, ADR 0018): what merging one Workspace of a hosted Document into another would do.

Pure: it reads plain Microversion rows and tab JSON and returns a plan, a dict that survives `json.dumps`. It changes
nothing and imports no database, geometry or server code. The preview shows a plan; the replay applies it.

    plan_merge(rows, source_head, target_head, load) -> plan

`rows` are Microversions, dicts or objects with `id`, `parents` (first parent first), `created`, `kind` ("edit" when
absent, "merge", "restore", "import"), `ops`, `tabs` ({tab id: content hash}) and `manifest_hash`; every ancestor of
both heads must be there. `load(hash)` returns the content with that hash, tab data or manifest (bytes, text or a dict).
PlanError: a missing row, or two heads with no common ancestor.

How it works
------------
The base is the newest common ancestor that is not an ancestor of another. A change is a key whose value at a head
differs from its value at the base. The recorded ops since the base say how coarse each key is (a `replace_feature`
changes the whole feature, a `restore` the whole tab); the values come from the tab data. So:

* a value set twice is one change, and one set and put back (an undo) is none: it never overwrites the target;
* ids the engine made while it applied an op are known, though the recorded op does not hold them;
* the ops replayed are not the recorded ones: they are the fewest ops that make the source's net change, in the
  order of the source's lists, with no `expect` guards.

Keys, finest first. A key clashes with the same key and with any key that contains it:
    (tab, feature, ["params", ...]), (tab, feature, ["name"]), (tab, feature, ["suppressed"]), (tab, feature);
    (tab, Assembly item); (tab, part, ["overrides", field]); (tab, folder); (tab, ["configs"]); (tab, ["name"]); (tab).
A sketch, or a change `set_param` cannot make, is the whole feature. Drawing and Variable Studio tabs, and tabs that a
restore or an import changed, are the whole tab. KEY_RULES names the key of every op of the engine contract. An op
that is not in it makes the tabs it changed whole-tab changes, so it cannot be lost.

The source's value goes in on a clash. Its value goes in at the source's own granularity: a source `set_param` against
a target restore sets that parameter in the restored tab, and a source restore against a target `set_param` writes the
whole tab. Changes to a tab that only followed another tab's edit (a Drawing of an edited part) are not changes.

Ids. Assembly items, folders and pre-hosting features and tabs have ids with no random suffix, so both sides can add
different things under one id. The source's gets a fresh suffixed id (F7-ab3c, or I3_ab3c for an Assembly item; worked
out from the heads, so planning again gives the same one) and the source's references to it are rewritten. Later merges
need to know: see "ids" below.

The plan
--------
    {"format": 1,
     "base", "source", "target": Microversion ids,
     "up_to_date": True when the target already contains the source (then everything below is empty),
     "document_name": the Document's new name, or None when the merge does not rename it,
     "manifest": the merged document.json (a dict), or None when the tab list and Document name do not change,
     "tabs": [tab entry], in the order to apply them,
     "changes": [{"tab", "tab_name", "feature", "feature_name", "key", "action", "value"}], what the merge will change,
     "clashes": [{"tab", "tab_name", "feature", "feature_name", "key", "base", "target", "source"}],
     "skips":   [{"tab", "tab_name", "feature", "feature_name", "key", "reason", "message"}],
     "rekeyed": [{"kind": "tab" | "feature" | "folder" | "item", "tab", "old", "new"}], new in this merge,
     "ids": {"tabs": {source id: target id}, "items": {target's tab id: {source id: target id}}},
     "hash": sha256 over all of the above}

In the three lists `tab` is the id in the target after the merge (None: the Document itself), `feature` a feature,
Assembly item, folder or part id (None: the whole tab), and `key` a list of keys, or None for the whole feature or tab.
A clash holds values; None is "absent", and a whole-tab clash holds content hashes. `action` is one of set, add, delete,
move, write. `reason` is "deleted" (the target deleted it), "linked" (a tab something in the target links to) or
"unsupported" (no edit can make the change there).

A tab entry has "tab", "name", "kind" and "action":
    "add"     a tab the source added: write the content, then it is in `manifest`;
    "write"   replace the tab's whole content;
              both carry "hash", "data" (the content as text when it is new, None when `load(hash)` has it) and
              "blobs_from": the tab id the content's blobs are recorded under when that is another tab, else None;
    "ops"     "ops": [edit, ...], engine edits to submit in order. Each `add_feature` and `add_item` carries its
              id and its index, each `make_folder` its folder id. If one is refused, list it and go on;
    "delete"  delete the tab.
A rename is only in `manifest` and `changes`. A tab both renamed and edited has an entry for the edits.

What the replay must record: the merge Microversion has `kind` "merge", parents [target head, source head], and ops
[{"op": "merge", "source", "base", "ids": plan["ids"]}, then each edit applied as {**edit, "tab": tab id}, and
{"op": "write_tab", "tab", "hash"} for each whole tab]. The next plan reads "ids" from that first op. Without it, a
second merge would take the source's I3 for the target's own I3.
"""
from __future__ import annotations

import base64
import bisect
import copy
import hashlib
import json
import re

PLAN_FORMAT = 1
EDIT, MERGE, RESTORE, IMPORT = "edit", "merge", "restore", "import"
WHOLE_TAB_KINDS = (RESTORE, IMPORT)                 # Microversion kinds whose changed tabs are whole-tab changes

_VIEW = "none: a view setting; the target keeps its own"
_DERIVED = "none: follows from the model; a feature's stored build goes in with the feature"
_STATE = "the keys of whatever it changed"
_ITEM = "(tab, item) of each item it changed"
_TAB = "(tab)"
KEY_RULES = {
    "studio": {
        "set_param": "(tab, feature, key path)",
        "replace_feature": "(tab, feature)",
        "add_feature": "(tab, feature): an addition",
        "delete_features": "(tab, feature): a delete of each",
        "set_suppressed": "(tab, feature, suppressed)",
        "set_rollback": _VIEW,
        "rename_feature": "(tab, feature, name)",
        "set_part_override": "(tab, part, name or color); hidden is a view setting",
        "set_features_hidden": _VIEW,
        "make_folder": "(tab, folder)", "ungroup_folder": "(tab, folder)", "remove_from_folder": "(tab, folder)",
        "rename_folder": "(tab, folder)",
        "set_folder_open": _VIEW,
        "set_folder_suppressed": "(tab, feature, suppressed) of each member",
        "set_configs": "(tab, configs)", "set_active_config": "(tab, configs)",
        "set_stored_build": _DERIVED,
        "undo": _STATE, "redo": _STATE,
        "save": "none: changes nothing",
    },
    "assembly": {**dict.fromkeys((
        "move_instance", "set_hidden", "set_fixed", "set_suppressed", "insert", "insert_step", "add_origin_connector",
        "insert_standard", "set_standard_params", "rename", "delete_instances", "delete_mates", "solve", "refresh",
        "move_begin", "move_to", "move_end", "add_relation", "replace_relation", "set_relation_suppressed",
        "delete_relation", "add_mate", "replace_mate", "undo", "redo", "add_item", "remove_items", "replace_item"),
        _ITEM), "set_value": _ITEM + "; with no item, (tab, explode)", "save": "none: changes nothing"},
    "drawing": dict.fromkeys((
        "set_source", "set_sheet", "add_base_view", "add_projected_view", "add_section_view", "add_detail_view",
        "move_view", "delete_items", "set_title", "set_view", "add_dimension", "set_dimension", "add_note",
        "add_balloon", "auto_balloons", "add_bom", "auto_layout", "refresh", "move_item", "set_value", "add_item",
        "remove_items", "undo", "redo", "save"), _TAB),
    "variables": dict.fromkeys(("add_row", "set_row", "remove_row", "save"), _TAB),
}
MARKERS = ("undo", "redo", MERGE)       # a hosted op of this name says what the Microversion is; its edits follow it
# Ops of the Document and its tab list: read from the manifests, not from the op.
TAB_LIST_OPS = ("create", "rename", "add_tab", "rename_tab", "delete_tab")

# A Part Studio's own keys: merged key by key, or left as the target has them. Any other key makes the change whole-tab.
_STUDIO_MERGED = {"features", "overrides", "folders", "configs"}
_STUDIO_KEPT = {"format", "version", "name", "uid", "_tab_id", "rollback", "hidden", "hidden_features", "part_aliases",
                "python_builds"}
ITEM_LISTS = ("instances", "mates", "groups", "relations", "connectors", "patterns")
_ASSEMBLY_KEPT = {"format", "version", "name", "uid", "_tab_id", "id_counter"}
_ITEM_DERIVED = ("_brep_blob", "part_name")        # instance keys the engine works out from the part it links to
_NO_EXPLODE = {"steps": [], "amount": 1.0}         # an Assembly with no "explode" key
_OWN = ("id", "name", "suppressed", "params", "folder")     # feature keys with a rule finer than the whole feature
_TEXT_KEYS = {"name", "text", "expr", "expression", "label", "code"}    # what a person typed, unless it is tagged
_KIND_ORDER = ("variables", "studio", "assembly", "drawing")            # a tab's sources before the tab
_ABSENT = object()


class PlanError(ValueError):
    """These rows cannot be planned: a Microversion is missing, or the two heads share no history."""


def plan_merge(rows, source_head, target_head, load):
    """The plan that merges `source_head` into `target_head` (see the module docstring)."""
    by_id = {r.id: r for r in map(_Row, rows)}
    source_head, target_head = str(source_head), str(target_head)
    anc_s, anc_t = ancestors(by_id, source_head), ancestors(by_id, target_head)
    base = _newest_common(by_id, anc_s & anc_t)
    return _Planner(by_id, base, source_head, target_head, anc_s, anc_t, load).plan()


def common_ancestor(rows, a, b):
    """The id of the Microversion a merge of heads `a` and `b` starts from."""
    by_id = {r.id: r for r in map(_Row, rows)}
    return _newest_common(by_id, ancestors(by_id, str(a)) & ancestors(by_id, str(b)))


def ancestors(by_id, head):
    """`head` and everything reachable from it through every parent."""
    seen, todo = set(), [head]
    while todo:
        i = todo.pop()
        if i in seen:
            continue
        if i not in by_id:
            raise PlanError(f"Microversion {i} is missing from the rows")
        seen.add(i)
        todo += by_id[i].parents
    return seen


def _newest_common(by_id, common):
    if not common:
        raise PlanError("the two Workspaces share no history")
    # `common` holds all its own ancestors, so one that is an ancestor of another is some member's parent
    below = {p for i in common for p in by_id[i].parents}
    return max(common - below, key=lambda i: (by_id[i].created, i))


def plan_hash(plan):
    """sha256 of the plan without its own "hash"."""
    return _sha(_canon({k: v for k, v in plan.items() if k != "hash"}).encode("utf-8"))


# =========================================================================== small helpers

def _sha(data):
    return hashlib.sha256(data).hexdigest()


def _canon(x):
    return json.dumps(x, sort_keys=True, separators=(",", ":"), default=str)


def _same(a, b):
    if a is _ABSENT or b is _ABSENT:
        return a is b
    return _canon(a) == _canon(b)


def _shown(x):
    return None if x is _ABSENT else copy.deepcopy(x)


def _by_id(items):
    return {x["id"]: x for x in items or []}


def _at(node, path):
    for k in path:
        if not isinstance(node, dict) or k not in node:
            return _ABSENT
        node = node[k]
    return node


def _within(a, b):
    """True when one of two key paths contains the other."""
    n = min(len(a), len(b))
    return a[:n] == b[:n]


def _plain_id(i):
    """True for an id with no random suffix: another Workspace can have made the same one."""
    return "-" not in i and "_" not in i


def _moved(old, new):
    """The ids of list `new` that are out of the order they have in `old` (both hold the same ids): all but a longest
    run already in order."""
    place = {x: i for i, x in enumerate(old)}
    tails, ends, back = [], [], {}
    for x in new:
        n = bisect.bisect_left(tails, place[x])
        back[x] = ends[n - 1] if n else None
        tails[n:n + 1], ends[n:n + 1] = [place[x]], [x]
    kept, x = set(), ends[-1] if ends else None
    while x is not None:
        kept.add(x)
        x = back[x]
    return set(new) - kept


def _index_after(order, item, present):
    """Where `item` of the list `order` goes in the list `present` (ids): after the nearest item before it in `order`
    that is there; at the start when it is the first of `order`; else at the end."""
    i = order.index(item)
    for prev in reversed(order[:i]):
        if prev in present:
            return present.index(prev) + 1
    return len(present) if i else 0


class _Row:
    """One Microversion row, from a dict or an object, with text ids."""

    def __init__(self, r):
        def get(name, default=None):
            v = r.get(name) if isinstance(r, dict) else getattr(r, name, None)
            return default if v is None else v
        self.id = str(get("id"))
        self.parents = [str(p) for p in get("parents", [])]
        self.created = get("created", 0)
        self.kind = get("kind", EDIT)
        self.ops = [o for o in get("ops", []) if isinstance(o, dict)]
        self.tabs = dict(get("tabs", {}))
        self.manifest_hash = get("manifest_hash")


# =========================================================================== rewriting ids

def _id_rewriter(ids, exact=False):
    """A function that rewrites the ids of `ids` ({old: new}) where a string names one: the id itself, a part id that
    starts with it ("F7/0", "F7/0.1") and the feature tag of an element name (";:HF7:4,E"). `exact`: only
    the id itself."""
    if not ids:
        return lambda s: s
    if exact:
        return lambda s: ids.get(s, s)
    alts = "|".join(sorted((re.escape(i) for i in ids), key=len, reverse=True))
    pattern = re.compile(rf"(?:^|(?<=;:H))({alts})(?=$|[/:.,])")
    return lambda s: pattern.sub(lambda m: ids[m.group(1)], s)


def _rewrite(node, fix, tabs, items):
    """A copy of tab JSON `node` with `fix` applied to its strings and dict keys, and each link to another tab of this
    Document ({"tab": id, no "document"}) moved to the id in `tabs`, with the ids it names of that tab rewritten by
    `items` ({tab id: {old: new}})."""
    if isinstance(node, list):
        return [_rewrite(v, fix, tabs, items) for v in node]
    if isinstance(node, str):
        return fix(node)
    if not isinstance(node, dict):
        return node
    link = node.get("tab")
    if isinstance(link, str) and not node.get("document"):
        link = tabs.get(link, link)
        fix = _id_rewriter(items.get(link))
        return {k: link if k == "tab" else v if _typed(k, v) else _rewrite(v, fix, tabs, items)
                for k, v in node.items()}
    return {fix(k): v if _typed(k, v) else _rewrite(v, fix, tabs, items) for k, v in node.items()}


def _typed(key, value):
    """True for text a person typed, where "F7" is not an id. An element reference has a "name" too: it holds tags."""
    return key in _TEXT_KEYS and isinstance(value, str) and ";:H" not in value


class _State:
    """The Document at one Microversion, its ids rewritten into the target's by `tabs` and `items`, the two maps of the
    plan's "ids"."""

    def __init__(self, row, load, tabs=None, items=None):
        self._load, self._tabs, self._items = load, tabs or {}, items or {}
        self._cache = {}
        self.manifest = {} if row.manifest_hash is None else self._read(row.manifest_hash)
        self._own = {self._tabs.get(t, t): t for t in row.tabs}       # target's tab id -> this side's
        self._hashes = {self._tabs.get(t, t): h for t, h in row.tabs.items()}
        listed = [dict(e, id=self._tabs.get(e["id"], e["id"])) for e in self.manifest.get("tabs") or []]
        self.entries = {e["id"]: e for e in listed}
        for t in self._hashes:                                        # a row with no manifest, or a tab not in it
            if t not in self.entries:
                self.entries[t] = {"id": t, "kind": self._guess_kind(t), "name": t}

    def _read(self, h):
        data = self._load(h)
        if isinstance(data, (bytes, bytearray, memoryview)):
            data = bytes(data).decode("utf-8")
        return json.loads(data) if isinstance(data, str) else data

    def _guess_kind(self, tab):
        data = self._read(self._hashes[tab])
        return next((kind for key, kind in (("features", "studio"), ("instances", "assembly"), ("rows", "variables"))
                     if key in data), "drawing")

    def _content(self, tab):
        """(data, hash, text or None): `text` only when rewriting ids made content `load` does not have."""
        if tab not in self._cache:
            h = self._hashes.get(tab)
            if h is None:
                self._cache[tab] = ({}, None, None)
            else:
                data, text = self._read(h), None
                if self._tabs or self._items:
                    new = self._rewritten(tab, data)
                    if "_tab_id" in new:
                        new["_tab_id"] = tab
                    if not _same(new, data):
                        data, text = new, json.dumps(new, indent=1)
                        h = _sha(text.encode("utf-8"))
                self._cache[tab] = (data, h, text)
        return self._cache[tab]

    def _rewritten(self, tab, data):
        kind, mine = self.entries[tab].get("kind"), self._items.get(tab)
        if kind == "drawing":                                 # its references name the one tab it draws
            link = (data.get("source") or {}).get("tab")
            mine = self._items.get(self._tabs.get(link, link))
        new = _rewrite(data, _id_rewriter(mine, kind == "assembly"), self._tabs, self._items)
        if kind == "assembly" and self._items:                # a mate's ends name elements of the part's own tab
            source = {i["id"]: (i.get("source") or {}).get("tab") for i in new.get("instances") or []}

            def ends(node):
                if isinstance(node, list):
                    return [ends(v) for v in node]
                if not isinstance(node, dict):
                    return node
                ids = self._items.get(source.get(node.get("inst"))) if isinstance(node.get("inst"), str) else None
                if ids:
                    return {**_rewrite(node, _id_rewriter(ids), {}, {}), "inst": node["inst"]}
                return {k: ends(v) for k, v in node.items()}
            new = {k: ends(v) if k in ("mates", "connectors") else v for k, v in new.items()}
        return new

    def data(self, tab):
        return self._content(tab)[0]

    def hash(self, tab):
        return self._content(tab)[1]

    def content(self, tab):
        """The fields of an "add" or "write" entry."""
        _, h, text = self._content(tab)
        own = self._own.get(tab, tab)
        return {"hash": h, "data": text, "blobs_from": own if own != tab else None}

    def name(self, tab):
        return (self.entries.get(tab) or {}).get("name")

    def kind(self, tab):
        return (self.entries.get(tab) or {}).get("kind")


# =========================================================================== what the recorded ops say

def _fits(kind, op):
    """Whether `op` is an edit of a tab of `kind`. Two op names mean different things in two kinds of tab."""
    name = op.get("op")
    if name == "set_suppressed":
        return (kind == "studio" and "feature" in op) or (kind == "assembly" and "mate" in op)
    return name in KEY_RULES.get(kind, {})


class _Touched:
    """How one side changed each tab since the base, from its Microversions: `edited` tabs (an op was made on them),
    the `whole` ones among them, and `coarse` {(tab, feature): key paths that were set as a whole}."""

    def __init__(self, by_id, ids, state, tabs, items):
        self.edited, self.whole, self.coarse = set(), set(), {}
        for i in ids:
            row = by_id[i]
            before = by_id[row.parents[0]].tabs if row.parents else {}
            changed = [t for t, h in row.tabs.items() if before.get(t) != h]
            self._read(row, [(tabs.get(t, t), t) for t in changed], state, items)

    def _read(self, row, changed, state, items):
        if row.kind in WHOLE_TAB_KINDS:
            self.whole.update(t for t, _ in changed)
            self.edited.update(t for t, _ in changed)
            return
        edits = [op for op in row.ops if op.get("op") not in MARKERS]
        if not edits:                                         # data changed and no op says how
            edits = [{"op": None}]
        for op in edits:
            name = op.get("op")
            if name in TAB_LIST_OPS and not (name == "rename" and "id" in op):
                continue
            labelled = row.kind == MERGE and "tab" in op
            on = [t for t, own in changed if (own == op["tab"] if labelled else _fits(state.kind(t), op))]
            if name == "write_tab" or not (labelled or on):   # a whole tab, or an op that fits no tab it changed
                on = on or [t for t, _ in changed]
                self.whole.update(on)
            self.edited.update(on)
            for t in on:
                fix = items.get(t, {})
                if name == "replace_feature":
                    fid = (op.get("feature") or {}).get("id")
                    self.coarse.setdefault((t, fix.get(fid, fid)), set()).add(())
                elif name == "set_param":
                    key, fid = op.get("key"), op.get("feature")
                    path = ("params", *key) if isinstance(key, (list, tuple)) else ("params", key)
                    self.coarse.setdefault((t, fix.get(fid, fid)), set()).add(path)


def _feature_paths(old, new, coarse=()):
    """The key paths at which feature `new` differs from `old`, as tuples into the feature dict; [()] when the whole
    feature is one change. `coarse` are paths that were set as a whole: a change inside one is a change of it."""
    op_, np_ = old.get("params") or {}, new.get("params") or {}
    if old.get("type") != new.get("type") or (new.get("type") == "sketch" and not _same(op_, np_)):
        return [()]
    if any(not _same(old.get(k, _ABSENT), new.get(k, _ABSENT)) for k in set(old) | set(new) if k not in _OWN):
        return [()]
    out = []
    if old.get("name") != new.get("name"):
        out.append(("name",))
    if bool(old.get("suppressed")) != bool(new.get("suppressed")):
        out.append(("suppressed",))

    def walk(o, n, path):
        if any(k not in n for k in o):
            return False                                      # set_param cannot take a key away
        for k, v in n.items():
            was = o.get(k, _ABSENT)
            if isinstance(was, dict) and isinstance(v, dict):
                if not walk(was, v, (*path, k)):
                    return False
            elif not _same(was, v):
                out.append((*path, k))
        return True

    if not walk(op_, np_, ("params",)):
        return [()]
    wide = [min((c for c in coarse if p[:len(c)] == c), key=len, default=p) for p in out]
    return list(dict.fromkeys(wide))


# =========================================================================== the planner

class _Planner:
    def __init__(self, by_id, base, source, target, anc_s, anc_t, load):
        self.by_id, self.load = by_id, load
        self.base_id, self.source_id, self.target_id = base, source, target
        self.anc_s, self.anc_t = anc_s, anc_t
        self.tabs, self.changes, self.clashes, self.skips, self.rekeyed = [], [], [], [], []
        self.ids = {"tabs": {}, "items": {}}
        self._clashed = set()

    def plan(self):
        out = {"format": PLAN_FORMAT, "base": self.base_id, "source": self.source_id, "target": self.target_id,
               "up_to_date": self.base_id == self.source_id, "document_name": None, "manifest": None}
        if not out["up_to_date"]:
            self._read_states()
            out["document_name"], out["manifest"] = self._tab_list()
        out.update(tabs=self.tabs, changes=self.changes, clashes=self.clashes, skips=self.skips, rekeyed=self.rekeyed,
                   ids=self.ids)
        out["hash"] = plan_hash(out)
        return out

    # ------------------------------------------------------------------ the three states, in the target's ids
    def _read_states(self):
        base_ids = ancestors(self.by_id, self.base_id)
        s_range, t_range = self.anc_s - base_ids, self.anc_t - base_ids
        base_maps = self._earlier_ids(s_range, t_range)
        row = self.by_id
        self.t = _State(row[self.target_id], self.load)
        self._find_rekeys(base_maps, s_range)
        self.b = _State(row[self.base_id], self.load, *base_maps)
        self.s = _State(row[self.source_id], self.load, self.ids["tabs"], self.ids["items"])
        self.ts = _Touched(row, s_range, self.s, self.ids["tabs"], self.ids["items"])
        self.tt = _Touched(row, t_range, self.t, {}, {})

    def _earlier_ids(self, s_range, t_range):
        """Fill `ids` from the merges already made between the two lines; returns the (tabs, items) maps the base's
        ids need: the same when the base is a state of the source's line, none when it is one of the target's."""
        tabs, items, of_source = self.ids["tabs"], self.ids["items"], False

        def merges(ids, other):
            found = [self.by_id[i] for i in ids if self.by_id[i].kind == MERGE and len(self.by_id[i].parents) > 1
                     and self.by_id[i].parents[1] in other]
            for m in sorted(found, key=lambda m: (m.created, m.id)):
                marker = next((o for o in m.ops if o.get("op") == MERGE), {}).get("ids") or {}
                yield m, marker.get("tabs") or {}, marker.get("items") or {}

        for m, m_tabs, m_items in merges(t_range, self.anc_s):        # the target took the source in
            tabs.update(m_tabs)
            for t, ids in m_items.items():
                items.setdefault(t, {}).update(ids)
            of_source = of_source or self.base_id not in ancestors(self.by_id, m.parents[0])
        for m, m_tabs, m_items in merges(s_range, self.anc_t):        # the source took the target in
            back = {new: old for old, new in m_tabs.items()}
            tabs.update(back)
            for t, ids in m_items.items():
                items.setdefault(back.get(t, t), {}).update({new: old for old, new in ids.items()})
        return (copy.deepcopy(tabs), copy.deepcopy(items)) if of_source else ({}, {})

    def _find_rekeys(self, base_maps, s_range):
        """Give every source tab, feature, folder and Assembly item a fresh id when the target has added another one
        under the same id."""
        row = self.by_id
        self._free_mapped_ids(_State(row[self.source_id], self.load))
        b = _State(row[self.base_id], self.load, *base_maps)
        s = _State(row[self.source_id], self.load, self.ids["tabs"], self.ids["items"])
        used = set(b.entries) | set(s.entries) | set(self.t.entries)
        own = {self.ids["tabs"].get(t, t): t for t in row[self.source_id].tabs}
        for t in list(s.entries):
            if t in b.entries or t not in self.t.entries or not _plain_id(t):
                continue
            if s.hash(t) == self.t.hash(t) and s.name(t) == self.t.name(t):
                continue
            new = self._fresh(t, used, "")
            self.ids["tabs"][own.get(t, t)] = new
            self.rekeyed.append({"kind": "tab", "tab": new, "old": t, "new": new})
        s = _State(row[self.source_id], self.load, self.ids["tabs"], self.ids["items"])
        whole = _Touched(row, s_range, s, self.ids["tabs"], self.ids["items"]).whole
        for t, e in s.entries.items():
            if t in self.t.entries and t not in whole and e.get("kind") in ("studio", "assembly"):
                self._rekey_items(t, e["kind"], b.data(t), s.data(t), self.t.data(t))

    def _free_mapped_ids(self, raw):
        """An earlier merge can say that the source's F7-ab3c is the target's F7 while the source has an F7 of its own,
        another feature: give that one a fresh id, or the two would become one. `raw` is the source in its own ids."""
        tabs = self.ids["tabs"]

        def free(what, have, ids, tab, sep="-"):
            taken, used = set(ids.values()), {*have, *ids.values()}
            for i in have:
                if i in taken and i not in ids:
                    there = self.t.data(tab) if tab else {}
                    used |= set(self.t.entries) if tab is None else set(_ids_of(there))
                    ids[i] = self._fresh(i, used, tab or "", sep)
                    self.rekeyed.append({"kind": what, "tab": tab or ids[i], "old": i, "new": ids[i]})

        free("tab", list(raw.entries), tabs, None)
        for own, e in raw.entries.items():
            tab = tabs.get(own, own)
            known = self.ids["items"].get(tab)
            if not known:
                continue
            data = raw.data(own)
            if e.get("kind") == "studio":
                free("feature", [f["id"] for f in data.get("features") or []], known, tab)
                free("folder", list(data.get("folders") or {}), known, tab)
            elif e.get("kind") == "assembly":
                free("item", _ids_of(data), known, tab, "_")

    def _rekey_items(self, tab, kind, b, s, t):
        if kind == "studio":
            groups = [("feature", *(_by_id(x.get("features")) for x in (b, s, t))),
                      ("folder", *(x.get("folders") or {} for x in (b, s, t)))]
        else:
            groups = [("item", *({i: v for lst in ITEM_LISTS for i, v in _by_id(x.get(lst)).items()}
                                 for x in (b, s, t)))]
        known = self.ids["items"].get(tab, {})
        back = {new: old for old, new in known.items()}
        for what, bs, ss, ts in groups:
            used = set(bs) | set(ss) | set(ts) | set(known)
            for i in ss:
                if i in bs or i not in ts or not _plain_id(i) or _same(ss[i], ts[i]):
                    continue
                new = self._fresh(i, used, tab, "_" if what == "item" else "-")
                # keyed by the id the source's own data has, which an earlier merge may already map to `i`
                self.ids["items"].setdefault(tab, {})[back.get(i, i)] = new
                self.rekeyed.append({"kind": what, "tab": tab, "old": i, "new": new})

    def _fresh(self, i, used, where, sep="-"):
        """A suffixed id for `i`, the same each time these heads are planned. An Assembly item's is joined with "_":
        a Context names its bodies after instance ids and refuses one with a "-" in it."""
        n = 0
        while True:
            digest = hashlib.sha256(_canon([self.source_id, self.target_id, where, i, n]).encode("utf-8")).digest()
            new = f"{i}{sep}{base64.b32encode(digest)[:4].decode().lower()}"
            if new not in used:
                used.add(new)
                return new
            n += 1

    # ------------------------------------------------------------------ the report
    def _name(self, tab):
        return next((n for n in (self.t.name(tab), self.s.name(tab), self.b.name(tab)) if n), tab)

    def _where(self, tab, feature, key, label):
        return {"tab": tab, "tab_name": None if tab is None else self._name(tab), "feature": feature,
                "feature_name": label, "key": None if key is None else list(key)}

    def _change(self, tab, action, value=None, feature=None, key=None, label=None):
        self.changes.append({**self._where(tab, feature, key, label), "action": action, "value": _shown(value)})

    def _clash(self, tab, base, target, source, feature=None, key=None, label=None):
        """List a clash, once per key."""
        k = (tab, feature, None if key is None else tuple(key))
        if k not in self._clashed:
            self._clashed.add(k)
            self.clashes.append({**self._where(tab, feature, key, label), "base": _shown(base),
                                 "target": _shown(target), "source": _shown(source)})

    def _tab_clash(self, tab):
        self._clash(tab, self.b.hash(tab), self.t.hash(tab), self.s.hash(tab))

    def _skip(self, tab, reason, message, feature=None, key=None, label=None):
        self.skips.append({**self._where(tab, feature, key, label), "reason": reason, "message": message})

    # ------------------------------------------------------------------ the tab list and each tab
    def _tab_list(self):
        b, s, t = self.b, self.s, self.t
        entries = [copy.deepcopy(e) for e in t.entries.values()]
        before = copy.deepcopy(entries)
        added, edited, deleted = [], [], []
        for tab, e in s.entries.items():
            if tab in t.entries:
                self._tab_fields(tab, next(x for x in entries if x["id"] == tab))
                edited.append(tab)
            elif tab not in b.entries:
                e = copy.deepcopy(e)
                if e.get("file"):
                    e["file"] = _free_file(e["file"], {x.get("file") for x in entries})
                entries.insert(_index_after(list(s.entries), tab, [x["id"] for x in entries]), e)
                added.append({"tab": tab, "name": e.get("name"), "kind": e.get("kind"), "action": "add",
                              **s.content(tab)})
                self._change(tab, "add", e.get("name"))
            elif tab in self.ts.edited or s.name(tab) != b.name(tab):
                self._skip(tab, "deleted", f"“{s.name(tab)}” was deleted in the target")
        for tab in b.entries:
            if tab in s.entries or tab not in t.entries:
                continue
            user = next((x for x in t.entries if x != tab and _links_to(t.data(x), tab)
                         and not _links_to(b.data(x), tab)), None)
            if user is not None:
                self._skip(tab, "linked", f"“{t.name(tab)}” was not deleted: “{t.name(user)}” links to it in the "
                                          "target")
                continue
            if t.name(tab) != b.name(tab) or (tab in self.tt.edited and t.hash(tab) != b.hash(tab)):
                self._clash(tab, b.hash(tab), t.hash(tab), None)
            entries = [x for x in entries if x["id"] != tab]
            deleted.append({"tab": tab, "name": t.name(tab), "kind": t.kind(tab), "action": "delete"})
            self._change(tab, "delete")

        def rank(tab):
            kind = t.kind(tab)
            return _KIND_ORDER.index(kind) if kind in _KIND_ORDER else len(_KIND_ORDER)
        self.tabs += added
        for tab in sorted(edited, key=rank):
            self._tab(tab, next(x for x in entries if x["id"] == tab).get("name"))
        self.tabs += deleted

        name, old, now = (x.manifest.get("name") for x in (s, b, t))
        renamed = name != old and name != now
        if renamed:
            if now != old:
                self._clash(None, old, now, name, key=["name"])
            self._change(None, "set", name, key=["name"])
        if entries == before and not renamed:
            return None, None
        manifest = {**copy.deepcopy(t.manifest), "tabs": entries}
        if renamed:
            manifest["name"] = name
        return (name if renamed else None), manifest

    def _tab_fields(self, tab, entry):
        """Merge a tab's manifest entry (its name) into `entry`. Its file name stays the target's."""
        b, s, t = (x.entries.get(tab) or {} for x in (self.b, self.s, self.t))
        for k in s:
            if k in ("id", "file", "kind") or _same(s[k], b.get(k, _ABSENT)) or _same(s[k], t.get(k, _ABSENT)):
                continue
            if not _same(t.get(k, _ABSENT), b.get(k, _ABSENT)):
                self._clash(tab, b.get(k), t.get(k), s[k], key=[k])
            entry[k] = copy.deepcopy(s[k])
            self._change(tab, "set", s[k], key=[k])

    def _tab(self, tab, name):
        b, s, t = self.b, self.s, self.t
        if tab not in self.ts.edited or s.hash(tab) in (b.hash(tab), t.hash(tab)):
            return
        entry = {"tab": tab, "name": name, "kind": t.kind(tab)}
        ops = None
        if tab not in self.ts.whole:
            if entry["kind"] == "studio" and not self._other_keys(tab, _STUDIO_MERGED | _STUDIO_KEPT):
                ops = _Studio(self, tab).ops
            elif entry["kind"] == "assembly" and not self._other_keys(tab, {*ITEM_LISTS, "explode"} | _ASSEMBLY_KEPT):
                ops = _Assembly(self, tab).ops
        if ops is None:
            if tab in self.tt.edited and t.hash(tab) != b.hash(tab):
                self._tab_clash(tab)
            self.tabs.append({**entry, "action": "write", **s.content(tab)})
            self._change(tab, "write")
        elif ops:
            self.tabs.append({**entry, "action": "ops", "ops": ops})

    def _other_keys(self, tab, known):
        """True when the source changed a key of the tab's data that no edit merges (a newer format's)."""
        b, s = self.b.data(tab), self.s.data(tab)
        return any(not _same(b.get(k, _ABSENT), s.get(k, _ABSENT)) for k in (set(b) | set(s)) - known)


def _ids_of(data):
    """The ids a Part Studio's features and folders, or an Assembly's items, have."""
    return [x["id"] for lst in ("features", *ITEM_LISTS) for x in data.get(lst) or []] + list(data.get("folders") or {})


def _free_file(file, used):
    """`file`, or "<stem> 2<ext>" and so on when the target has a file of that name."""
    stem, dot, ext = file.rpartition(".")
    name, n = file, 2
    while name in used:
        name = f"{stem} {n}.{ext}" if dot else f"{file} {n}"
        n += 1
    return name


def _links_to(node, tab):
    """True when tab JSON `node` holds a link to tab `tab` of this Document."""
    if isinstance(node, dict):
        return (node.get("tab") == tab and not node.get("document")) or any(_links_to(v, tab) for v in node.values())
    return isinstance(node, list) and any(_links_to(v, tab) for v in node)


# =========================================================================== Part Studio

class _Studio:
    """The edits that bring the source's changes of one Part Studio into the target's. `work` is the target's feature
    list as it stands after the edits so far, so that every index is right when its edit is applied."""

    def __init__(self, planner, tab):
        self.p, self.tab, self.ops = planner, tab, []
        self.b, self.s, self.t = (x.data(tab) for x in (planner.b, planner.s, planner.t))
        self.fb, self.fs, self.ft = (_by_id(x.get("features")) for x in (self.b, self.s, self.t))
        # every key of a tab the target restored counts as changed
        self.restored = tab in planner.tt.whole and planner.t.hash(tab) != planner.b.hash(tab)
        self.work = copy.deepcopy(self.t.get("features") or [])
        self._deletes()
        self._features()
        self._overrides()
        self._folders()
        self._configs()

    def _find(self, fid):
        return next((f for f in self.work if f["id"] == fid), None)

    def _clash(self, base, target, source, **where):
        if self.restored:
            self.p._tab_clash(self.tab)
        else:
            self.p._clash(self.tab, base, target, source, **where)

    def _target_paths(self, fid):
        """The key paths the target changed of a feature it still has."""
        if fid not in self.fb:
            return [()]
        return _feature_paths(self.fb[fid], self.ft[fid], self.p.tt.coarse.get((self.tab, fid), ()))

    def _deletes(self):
        gone = [i for i in self.fb if i not in self.fs and i in self.ft]
        for i in gone:
            if self.restored or self._target_paths(i):
                self._clash(self.fb[i], self.ft[i], None, feature=i, label=self.ft[i].get("name"))
            self.p._change(self.tab, "delete", feature=i, label=self.ft[i].get("name"))
        if gone:
            self.ops.append({"op": "delete_features", "ids": gone})
            self.work = [f for f in self.work if f["id"] not in gone]

    def _features(self):
        order = list(self.fs)
        both = [i for i in self.fb if i in self.fs]
        moved = _moved(both, [i for i in order if i in self.fb])
        for i, f in self.fs.items():
            if i in self.fb:
                paths = _feature_paths(self.fb[i], f, self.p.ts.coarse.get((self.tab, i), ()))
                if i not in self.ft:
                    for path in paths:
                        self._deleted(i, path, f.get("name"))
                    continue
                if i in moved:
                    self._move(i, order)
                for path in paths:
                    self._set(i, path)
            elif i not in self.ft:
                self._add(f, order)
            elif not _same(f, self.ft[i]):                    # one feature that reached both sides another way
                self._set(i, ())

    def _deleted(self, fid, path, label):
        self.p._skip(self.tab, "deleted", f"“{label}” was deleted in the target", feature=fid, key=path or None,
                     label=label)

    def _insert(self, feature, order):
        """Put `feature` into `work` and into the ops as an add_feature."""
        ids = [f["id"] for f in self.work]
        index = _index_after(order, feature["id"], ids)
        self.work.insert(index, feature)
        fo = feature.get("folder")
        if fo and (fo not in (self.t.get("folders") or {}) or not self._is_run(fo)):
            del feature["folder"]                             # a folder still to be made, or one it would split
        self.ops.append({"op": "add_feature", "feature": copy.deepcopy(feature), "index": index})

    def _add(self, f, order):
        self._build(f["id"])
        self._insert(copy.deepcopy(f), order)
        self.p._change(self.tab, "add", f, feature=f["id"], label=f.get("name"))

    def _move(self, fid, order):
        was = self._find(fid)
        target_order = [i for i in self.ft if i in self.fb]
        if self.restored or fid in _moved([i for i in self.fb if i in self.ft], target_order):
            self._clash(list(self.fb).index(fid), list(self.ft).index(fid), order.index(fid), feature=fid,
                        key=["position"], label=was.get("name"))
        self.ops.append({"op": "delete_features", "ids": [fid]})
        self.work.remove(was)
        self._insert(was, order)
        self.p._change(self.tab, "move", feature=fid, key=["position"], label=was.get("name"))

    def _set(self, fid, path):
        """Bring the source's value at `path` of feature `fid` in, listing a clash with what the target changed."""
        old, new, now = self.fb.get(fid, {}), self.fs[fid], self.ft[fid]
        value = _at(new, path)
        if path == ("suppressed",):
            same = bool(new.get("suppressed")) == bool(now.get("suppressed"))         # no flag is a false one
        elif path == ():
            same = _same({**new, "folder": None}, {**now, "folder": None})            # folders are keyed by themselves
        else:
            same = _same(value, _at(now, path))
        if same:
            return
        hits = [q for q in self._target_paths(fid) if _within(path, q)]
        if hits or self.restored:
            key = min([path, *hits], key=len)
            self._clash(_at(old, key) if old else None, _at(now, key), _at(new, key), feature=fid, key=key or None,
                        label=now.get("name"))
        while len(path) > 1 and not isinstance(_at(self._find(fid), path[:-1]), dict):
            path = path[:-1]                                  # the target has no such parent: set the parent
            value = _at(new, path)
        if path == ("params",):
            path, value = (), new
        f = self._find(fid)
        if path == ():
            folder = f.get("folder")
            self._build(fid)
            new = copy.deepcopy({k: v for k, v in new.items() if k != "folder"})
            if folder:
                new["folder"] = folder
            self.work[self.work.index(f)] = new
            self.ops.append({"op": "replace_feature", "feature": copy.deepcopy(new)})
        elif path == ("name",):
            f["name"] = value
            self.ops.append({"op": "rename_feature", "feature": fid, "name": value})
        elif path == ("suppressed",):
            value = f["suppressed"] = bool(new.get("suppressed"))
            self.ops.append({"op": "set_suppressed", "feature": fid, "value": value})
        else:
            _at(f, path[:-1])[path[-1]] = copy.deepcopy(value)
            key = path[1] if len(path) == 2 else list(path[1:])
            self.ops.append({"op": "set_param", "feature": fid, "key": key, "value": copy.deepcopy(value)})
        self.p._change(self.tab, "set", value, feature=fid, key=path or None, label=new.get("name"))

    def _build(self, fid):
        """The stored build of a feature goes in just before it, as an Import job does."""
        build = (self.s.get("python_builds") or {}).get(fid)
        if build is not None and not _same(build, (self.t.get("python_builds") or {}).get(fid)):
            self.ops.append({"op": "set_stored_build", "feature": fid, "build": copy.deepcopy(build)})

    def _overrides(self):
        b, s, t = (x.get("overrides") or {} for x in (self.b, self.s, self.t))
        for part in dict.fromkeys([*b, *s]):
            for k in dict.fromkeys([*b.get(part, {}), *s.get(part, {})]):
                was, value, now = (x.get(part, {}).get(k, _ABSENT) for x in (b, s, t))
                if _same(was, value) or _same(value, now):
                    continue
                key, fid = ["overrides", k], part.split("/")[0]
                if fid in self.fb and self._find(fid) is None:
                    if fid in self.fs:                        # else the source deleted the feature as well
                        self._deleted(part, key, self.fb[fid].get("name"))
                    continue
                if k not in ("name", "color"):
                    self.p._skip(self.tab, "unsupported", f"no edit sets a part's {k}", feature=part, key=key)
                    continue
                if self.restored or not _same(was, now):
                    self._clash(was, now, value, feature=part, key=key)
                self.ops.append({"op": "set_part_override", "part": part, k: _shown(value)})
                self.p._change(self.tab, "set", value, feature=part, key=key)

    def _configs(self):
        empty = {"rows": [], "active": 0}
        b, s, t = (x.get("configs") or empty for x in (self.b, self.s, self.t))
        if _same(b, s) or _same(s, t):
            return
        if self.restored or not _same(b, t):
            self._clash(b, t, s, key=["configs"])
        self.ops.append({"op": "set_configs", "rows": copy.deepcopy(s["rows"]), "active": s.get("active", 0)})
        self.p._change(self.tab, "set", s, key=["configs"])

    # -- folders, last: a folder is a run of features, so it needs the final list -----------------------------
    def _members(self, folder):
        return [f["id"] for f in self.work if f.get("folder") == folder]

    def _is_run(self, folder):
        idx = [i for i, f in enumerate(self.work) if f.get("folder") == folder]
        return idx[-1] - idx[0] + 1 == len(idx)

    def _folders(self):
        b, s, t = (x.get("folders") or {} for x in (self.b, self.s, self.t))

        def held(features, fo):
            return [i for i, f in features.items() if f.get("folder") == fo]
        for fo in b:
            if fo in s or fo not in t or not self._members(fo):
                continue                                      # an empty folder goes by itself
            if self.restored or t[fo].get("name") != b[fo].get("name") or held(self.ft, fo) != held(self.fb, fo):
                self._clash(b[fo].get("name"), t[fo].get("name"), None, feature=fo, label=t[fo].get("name"))
            self.ops.append({"op": "ungroup_folder", "folder": fo})
            for f in self.work:
                if f.get("folder") == fo:
                    del f["folder"]
            self.p._change(self.tab, "delete", feature=fo, label=t[fo].get("name"))
        for fo, folder in s.items():
            name = folder.get("name")
            want = [i for i in held(self.fs, fo) if self._find(i) is not None]
            if fo in b and name == b[fo].get("name") and held(self.fs, fo) == held(self.fb, fo):
                continue
            if fo not in t or not self._members(fo) and want:
                if fo in b and fo not in t:
                    self._deleted(fo, (), name)
                elif want:
                    self._make_folder(fo, name, want)
                continue
            if not self._members(fo):
                continue                                      # empty here: it goes by itself
            if name != t[fo].get("name") and name != b.get(fo, {}).get("name"):
                if self.restored or t[fo].get("name") != b.get(fo, {}).get("name"):
                    self._clash(b.get(fo, {}).get("name"), t[fo].get("name"), name, feature=fo, key=["name"],
                                label=name)
                self.ops.append({"op": "rename_folder", "folder": fo, "name": name})
                self.p._change(self.tab, "set", name, feature=fo, key=["name"], label=name)
            self._membership(fo, name, want)

    def _make_folder(self, fo, name, want):
        idx = [i for i, f in enumerate(self.work) if f["id"] in want]
        if idx[-1] - idx[0] + 1 != len(idx):
            self.p._skip(self.tab, "unsupported", f"the features of folder “{name}” are not next to each other in the "
                                                  "target", feature=fo, label=name)
            return
        for i in idx:
            self.work[i]["folder"] = fo
        self.ops.append({"op": "make_folder", "ids": want, "name": name, "folder": fo})
        self.p._change(self.tab, "add", want, feature=fo, label=name)

    def _membership(self, fo, name, want):
        """Move the features the source put in or took out of a folder both sides have."""
        for fid in [i for i in self.fs if self._find(i) is not None]:
            base = self.fb.get(fid, {}).get("folder")
            was, now = base == fo, fid in want
            f = self._find(fid)
            if was == now or (f.get("folder") == fo) == now:
                continue
            old = f.get("folder")
            if now:
                f["folder"] = fo
            else:
                f.pop("folder")
            if self._members(fo) and not self._is_run(fo):
                f.pop("folder", None)
                if old:
                    f["folder"] = old
                self.p._skip(self.tab, "unsupported", f"“{f.get('name')}” is not next to folder “{name}” in the target",
                             feature=fid, key=["folder"], label=f.get("name"))
                continue
            theirs = self.ft.get(fid, {}).get("folder")
            if self.restored or fid in self.fb and theirs != base:
                self._clash(base, theirs, fo if now else None, feature=fid, key=["folder"],
                            label=f.get("name"))
            self.ops.append({"op": "replace_feature", "feature": copy.deepcopy(f)})
            self.p._change(self.tab, "set", fo if now else None, feature=fid, key=["folder"], label=f.get("name"))


# =========================================================================== Assembly

def _item_key(lst, item):
    """An Assembly item as it is compared: without what the engine works out, numbers to 9 decimals (two solves of
    one Assembly differ in the last bits)."""
    def near(x):
        if isinstance(x, float):
            return round(x, 9) + 0.0
        if isinstance(x, list):
            return [near(v) for v in x]
        return {k: near(v) for k, v in x.items()} if isinstance(x, dict) else x
    if lst == "instances":
        item = {k: v for k, v in item.items() if k not in _ITEM_DERIVED}
    return _canon(near(item))


def _fit_item(lst, item, there):
    """`item` without what it names that `there` (a set of ids) lacks; None when it cannot be without it. As deleting
    an instance does: its mates and connectors go, a group needs two members, a pattern its seeds."""
    def end(side, key):
        named = (item.get(side) or {}).get(key)
        return named is None or named in there
    if lst == "mates":
        return item if end("a", "inst") and end("b", "inst") else None
    if lst == "relations":
        return item if end("a", "mate") and end("b", "mate") else None
    if lst == "connectors":
        return item if item.get("inst") in there else None
    if lst == "instances":
        return item if item.get("pattern") is None or item["pattern"] in there else None
    if lst == "groups":
        kept = [i for i in item.get("instances") or [] if i in there]
        return None if len(kept) < 2 else item if kept == item["instances"] else {**item, "instances": kept}
    if any(i not in there for i in item.get("seeds") or []):
        return None
    copies = [[c if c in there else None for c in row] for row in item.get("copies") or []]
    return item if copies == (item.get("copies") or []) else {**item, "copies": copies}


class _Assembly:
    """The edits that bring the source's changes of one Assembly into the target's: raw edits (add_item, replace_item,
    remove_items), which keep ids and take the data as given."""

    def __init__(self, planner, tab):
        self.p, self.tab, self.ops = planner, tab, []
        self.b, self.s, self.t = (x.data(tab) for x in (planner.b, planner.s, planner.t))
        self.edited = tab in planner.tt.edited                # else the target's tab only followed its parts
        self.restored = tab in planner.tt.whole and planner.t.hash(tab) != planner.b.hash(tab)
        self.lb, self.ls, self.lt = ({lst: _by_id(x.get(lst)) for lst in ITEM_LISTS} for x in (self.b, self.s, self.t))
        self.order = {lst: list(self.lt[lst]) for lst in ITEM_LISTS}      # the target's ids, as the edits leave them
        self.there = {i for ids in self.order.values() for i in ids}
        self.replaced = set()                                 # ids that now hold another version than the target's
        arriving = {i for lst in ITEM_LISTS for i in self.ls[lst] if i not in self.lb[lst]}
        self._removes(arriving)
        self._settle(arriving)
        for lst in ITEM_LISTS:
            self._items(lst)
        self._sweep()
        self._explode()
        if self.ops and self.edited:
            self.ops.append({"op": "solve"})                  # both sides moved things: no stored solve fits

    def _clash(self, base, target, source, **where):
        if self.restored:
            self.p._tab_clash(self.tab)
        else:
            self.p._clash(self.tab, base, target, source, **where)

    def _target_changed(self, lst, i):
        return self.restored or self.edited and (
            i not in self.lb[lst] or _item_key(lst, self.lb[lst][i]) != _item_key(lst, self.lt[lst][i]))

    def _source_sets(self, lst, i):
        """True when the source added or changed item `i`: `_items` brings its version in."""
        new, old = self.ls[lst].get(i), self.lb[lst].get(i)
        return new is not None and (old is None or _item_key(lst, old) != _item_key(lst, new))

    def _label(self, lst, i):
        return next((x[lst][i].get("name") for x in (self.lt, self.ls, self.lb) if i in x[lst]), None)

    def _removes(self, arriving):
        """Remove what the source deleted, and what the target has that cannot be without it."""
        gone = {lst: [i for i in self.lb[lst] if i not in self.ls[lst] and i in self.lt[lst]] for lst in ITEM_LISTS}
        removed = {i for ids in gone.values() for i in ids}
        for lst, ids in gone.items():
            for i in ids:
                if self._target_changed(lst, i):
                    self._clash(self.lb[lst][i], self.lt[lst][i], None, feature=i, label=self._label(lst, i))
        more = bool(removed)
        while more:
            more = False
            left = (self.there | arriving) - removed
            for lst in ITEM_LISTS:
                if lst == "relations":
                    continue                                  # one whose mate is deleted stays, without effect
                for i, item in self.lt[lst].items():
                    if i in removed or self._source_sets(lst, i) or _fit_item(lst, item, left) is not None:
                        continue
                    self._clash(self.lb[lst].get(i), item, None, feature=i, label=self._label(lst, i))
                    gone[lst].append(i)
                    removed.add(i)
                    more = True
        for lst in reversed(ITEM_LISTS):                      # what names an item goes before it
            if gone[lst]:
                self.ops.append({"op": "remove_items", "list": lst, "ids": gone[lst]})
                self.order[lst] = [i for i in self.order[lst] if i not in gone[lst]]
                for i in gone[lst]:
                    self.p._change(self.tab, "delete", feature=i, label=self._label(lst, i))
        self.there -= removed

    def _settle(self, arriving):
        """Take removed instances out of the target's own groups and patterns."""
        for lst in ("groups", "patterns"):
            for i in self.order[lst]:
                item = self.lt[lst][i]
                fitted = _fit_item(lst, item, self.there | arriving)
                if self._source_sets(lst, i) or fitted is None or fitted is item:
                    continue
                self._clash(self.lb[lst].get(i), item, fitted, feature=i, label=item.get("name"))
                self._replace(lst, fitted)

    def _sweep(self):
        """Remove a mate or connector of the target whose instance the source deleted, when the source's own version of
        it, which was to replace it, was skipped."""
        for lst in ("mates", "connectors"):
            for i in [i for i in self.order[lst] if i in self.lt[lst] and i not in self.replaced
                      and _fit_item(lst, self.lt[lst][i], self.there) is None]:
                self._clash(self.lb[lst].get(i), self.lt[lst][i], None, feature=i, label=self._label(lst, i))
                self.order[lst].remove(i)
                self.ops.append({"op": "remove_items", "list": lst, "ids": [i]})
                self.p._change(self.tab, "delete", feature=i, label=self._label(lst, i))

    def _replace(self, lst, item):
        self.replaced.add(item["id"])
        self.ops.append({"op": "replace_item", "list": lst, "item": copy.deepcopy(item)})
        self.p._change(self.tab, "set", item, feature=item["id"], label=item.get("name"))

    def _items(self, lst):
        source = self.ls[lst]
        # a pattern is added after its copies, which name it
        coming = self.there | {i for i in self.ls["patterns"] if i not in self.lb["patterns"]}
        for i, item in source.items():
            old, now = self.lb[lst].get(i), self.lt[lst].get(i)
            if old is not None and _item_key(lst, old) == _item_key(lst, item):
                continue
            label = item.get("name")
            fitted = _fit_item(lst, item, coming)
            if i not in self.there and old is not None or fitted is None:
                if now is None or _item_key(lst, now) != _item_key(lst, item):
                    self.p._skip(self.tab, "deleted", f"“{label}”, or a part it needs, was deleted in the target",
                                 feature=i, label=label)
                continue
            if now is None:
                index = _index_after(list(source), i, self.order[lst])
                self.order[lst].insert(index, i)
                self.there.add(i)
                coming.add(i)
                self.ops.append({"op": "add_item", "list": lst, "item": copy.deepcopy(fitted), "index": index})
                self.p._change(self.tab, "add", fitted, feature=i, label=label)
            elif _item_key(lst, now) != _item_key(lst, fitted):
                if self._target_changed(lst, i):
                    self._clash(old, now, fitted, feature=i, label=label)
                self._replace(lst, fitted)

    def _explode(self):
        b, s, t = (x.get("explode") or _NO_EXPLODE for x in (self.b, self.s, self.t))
        if _same(b, s) or _same(s, t):
            return
        if self.restored or self.edited and not _same(b, t):
            self._clash(b, t, s, key=["explode"])
        steps = [{**st, "ids": [i for i in st.get("ids") or [] if i in self.there]} for st in s.get("steps") or []]
        value = {**s, "steps": [st for st in steps if st["ids"]]}
        self.ops.append({"op": "set_value", "item": None, "key": ["explode"], "value": copy.deepcopy(value)})
        self.p._change(self.tab, "set", value, key=["explode"])
