"""Replay a merge plan (I3.2, ADR 0018) on the target Workspace, and take a merge back again.

For the merge routes (I3.3), with the `_Server` of `serve --hosted` and inside a request, whether or not the target is
open:

    await preview(server, document, source, target)  -> {"plan": the plan of merge_plan, "claimed": holders}
    await merge(server, document, source, target, expected_hash, person_id, client=None)  -> report

`source` and `target` are Workspace names. `merge` raises access.Invalid (400), access.NotFound (404), Stale (409)
and Claimed (409, `.holders`). The report is

    {"microversion" (None when the target was up to date), "up_to_date",
     "applied": [{"tab", "op", "feature"}], "clashes": the plan's,
     "skipped": the plan's skips and the edits refused here (reason "refused", with "op" and the error in "message"),
     "failed": [{"tab", "feature", "name", "error", "new"}] every feature in error after the rebuild; "new" is False
               for one that was in error in the target before}

Nothing of a replay is in the database until its one Microversion: whole tabs are staged in the store, edits go to the
engine, and any failure reopens the engine from the head (`_Batch`).

The inverse of a merge is not a list of edits: it covers several tabs. Its entries, told apart by "merge", are
    {"merge": "ops", "tab", "ops": the inverse ops of the tab}
    {"merge": "tab", "tab", "before": hash or None, "after": hash or None, "entry": manifest entry, "index"}
    {"merge": "name", "tab" (None: the Document), "before", "after"}
undo.py hands such a list to `revert`, which leaves alone what someone changed since and stores the same shape as the
inverse of the undo, so that redo works the same way.
"""
from __future__ import annotations

import functools
import hashlib
import json
import uuid
from concurrent.futures import TimeoutError as FutureTimeout

from ..session import DocumentSession, SessionError
from . import merge_plan as MP
from .access import Conflict, Invalid, NotFound
from .inverse import ITEM_LISTS, inverse_ops
from .microversions import INVERSE_KINDS, OP_FORMAT_VERSION
from .store_pg import HeadMoved, PostgresStore, content_hash

# ops whose effect inverse_ops does not see (inverse.RULES "none yet"): their tab is put back whole
_NO_INVERSE = {"set_part_override", "make_folder", "ungroup_folder", "remove_from_folder", "rename_folder",
               "set_configs", "set_active_config"}


class Stale(Conflict):
    """The target or source moved since the plan was made."""

    def __init__(self):
        super().__init__("stale")


class Claimed(Conflict):
    """Someone holds a Feature claim, an open sketch or a draft on a tab the merge changes."""

    def __init__(self, holders):
        super().__init__("claimed")
        self.holders = holders


# =========================================================================== the plan

_ROWS = """
WITH RECURSIVE line (id, parents) AS (
    SELECT id, parents FROM microversion WHERE id = ANY(%(heads)s) AND document = %(document)s
  UNION
    SELECT m.id, m.parents FROM line l JOIN microversion m ON m.id = ANY(l.parents) AND m.document = %(document)s
)
SELECT id, parents, created, kind, ops, tabs, manifest_hash FROM microversion WHERE id IN (SELECT id FROM line)
"""


def plan_for(connect, blobs, document, source, target):
    """The plan (merge_plan.plan_merge) that merges Workspace `source` of the Document into Workspace `target`."""
    if source == target:
        raise Invalid("source and target are the same Workspace")
    store = PostgresStore(connect, blobs, document, target)
    try:
        heads = []
        for name in (source, target):
            row = store.conn.execute("SELECT head FROM workspace WHERE document = %s AND name = %s "
                                     "AND deleted IS NULL", (store.document_id, name)).fetchone()
            if row is None or row[0] is None:
                raise Invalid(f"no Workspace {name!r}")
            heads.append(row[0])
        rows = [{"id": str(i), "parents": [str(p) for p in parents], "created": created, "kind": kind, "ops": ops,
                 "tabs": tabs, "manifest_hash": manifest}
                for i, parents, created, kind, ops, tabs, manifest in
                store.conn.execute(_ROWS, {"heads": heads, "document": store.document_id})]
        return MP.plan_merge(rows, heads[0], heads[1], lambda h: store._read_content(h, "merge"))
    finally:
        store.close()


def affected_tabs(session_or_store, plan):
    """The ids of the target's tabs the plan writes, edits, deletes or renames."""
    tabs = {e["tab"] for e in plan["tabs"]}
    if plan["manifest"] is not None:
        store = getattr(session_or_store, "store", session_or_store)
        before = {e["id"]: e for e in json.loads(bytes(store.read_manifest())).get("tabs", [])}
        after = {e["id"]: e for e in plan["manifest"].get("tabs", [])}
        tabs |= {t for t in set(before) | set(after) if before.get(t) != after.get(t)}
    return tabs


# =========================================================================== staged writes on a session

class _Batch:
    """Several tabs changed on a HostedSession and committed once. Used as a context: leaving it without `commit`
    (or with an exception) drops the staged writes and reopens what was touched from the head."""

    def __init__(self, session):
        self.s, self.store = session, session.store
        self.touched, self.consumed, self.whole = set(), set(), {}
        self.done = False

    def __enter__(self):
        self.s._need_alive()
        self.s.load_all()                                # a loading tab holds the old bytes
        self.before = self.store.tab_hashes()
        self.manifest = json.loads(bytes(self.store.read_manifest()))
        return self

    def __exit__(self, *exc):
        if not self.done:
            self.store.discard()
            if self.touched:
                self.s._reload(self.touched, self.consumed)

    def write(self, tabs=None, manifest=None, delete=()):
        """Stage whole tabs `tabs` ({id: bytes}), the manifest (a dict) and the removal of `delete`, and reload."""
        tabs = tabs or {}
        changed = set(tabs) | set(delete)
        if not changed and manifest is None:
            return
        self.consumed |= set(self.s.consumers(changed))
        self.touched |= changed
        for tid, data in tabs.items():
            self.store.write_tab(tid, data)
            self.whole[tid] = data
        for tid in delete:
            self.store.delete_tab(tid)
        if manifest is not None:
            self.store.write_manifest(json.dumps(manifest, indent=1).encode("utf-8"))
        self.s._reload(changed, self.consumed)

    def edit(self, tab, op):
        """One edit through the engine, not committed. SessionError when the tab refuses it; anything that leaves
        the tab in doubt (a timeout, a dead worker) is raised as RuntimeError, which ends the replay."""
        self.touched.add(tab)
        try:
            self.touched.update(DocumentSession.submit_edit(self.s, tab, op))
        except SessionError as e:
            if isinstance(e.__cause__, FutureTimeout) or self.s._tab_state(tab)[0] == "crashed":
                raise RuntimeError(str(e)) from e
            raise

    def data(self, tab):
        """The bytes of `tab` as it stands now, staged."""
        if tab not in self.whole and tab in self.touched and self.store.has_tab(tab) and tab not in self.s._failed:
            return self.s._tab_bytes(tab, self.store.blobs(tab))
        return bytes(self.store.read_tab(tab)) if self.store.has_tab(tab) else None

    def stage_edited(self):
        """Stage the data of every tab an edit rebuilt. A tab written whole keeps the bytes it was given."""
        for tid in sorted(self.touched - set(self.whole)):
            if not self.store.has_tab(tid):
                continue
            data = self.data(tid)
            if data != bytes(self.store.read_tab(tid)):
                self.store.write_tab(tid, data)

    def commit(self, ops, person, summary, inverse, kind="edit", extra_parents=()):
        mv = self.store.commit(ops, person, summary, OP_FORMAT_VERSION, inverse, kind, extra_parents)
        self.done = True
        for tid, h in self.store.tab_hashes().items():
            if tid in self.touched:
                self.s._base[tid] = h
                self.s._edited[tid] = 0
        self.s._manifest_base = hashlib.sha256(bytes(self.store.read_manifest())).hexdigest()
        for k in [k for k in self.s.set_values if k[0] in self.touched]:
            del self.s.set_values[k]
        self.s.pending_sets = []
        return mv

    def inverse(self, by_ops, by_whole=()):
        """The inverse (module docstring) of the staged state against the state on entry. `by_ops` are the tabs changed
        by edits the inverse ops cover, `by_whole` those changed by edits they do not."""
        whole = set(self.whole) | set(by_whole)
        after_manifest = json.loads(bytes(self.store.read_manifest()))
        old = {e["id"]: (i, e) for i, e in enumerate(self.manifest.get("tabs", []))}
        new = {e["id"]: (i, e) for i, e in enumerate(after_manifest.get("tabs", []))}
        staged = {t: self.store.read_tab(t) for t in self.store.list_tabs()}
        out = []
        for tid in sorted(set(old) | set(new)):
            was, now = self.before.get(tid), staged.get(tid)
            now_hash = None if now is None else content_hash(bytes(now))
            if tid not in old or tid not in new:
                i, entry = (old.get(tid) or new.get(tid))
                out.append({"merge": "tab", "tab": tid, "before": was, "after": now_hash, "entry": entry, "index": i})
                continue
            if old[tid][1].get("name") != new[tid][1].get("name"):
                out.append({"merge": "name", "tab": tid, "before": old[tid][1].get("name"),
                            "after": new[tid][1].get("name")})
            if was == now_hash or (tid not in by_ops and tid not in whole):
                continue                                   # unchanged, or only rebuilt after another tab
            if tid in by_ops and tid not in whole:
                ops = inverse_ops(json.loads(self.store._read_content(was, "merge")), json.loads(bytes(now)),
                                  new[tid][1]["kind"])
                if ops:
                    out.append({"merge": "ops", "tab": tid, "ops": ops})
            else:
                out.append({"merge": "tab", "tab": tid, "before": was, "after": now_hash, "entry": new[tid][1],
                            "index": new[tid][0]})
        if self.manifest.get("name") != after_manifest.get("name"):
            out.append({"merge": "name", "tab": None, "before": self.manifest.get("name"),
                        "after": after_manifest.get("name")})
        return out


# =========================================================================== the replay

def apply_plan(session, plan, person, source_name, target_name):
    """Apply `plan` to `session` (a HostedSession on the target Workspace) as one Microversion of kind merge by
    `person`, and return (report, ids of the tabs reopened or rebuilt). Raises Stale when the session's head is not
    the plan's target. An up-to-date plan writes nothing."""
    report = {"microversion": None, "up_to_date": plan["up_to_date"], "applied": [], "clashes": plan["clashes"],
              "skipped": list(plan["skips"]), "failed": []}
    if str(session.store.head) != plan["target"]:
        raise Stale()
    if plan["up_to_date"]:
        return report, []
    with _Batch(session) as batch:
        errors_before = _errors(session)
        entries = [e for e in plan["tabs"] if e["action"] in ("add", "write")]
        gone = [e["tab"] for e in plan["tabs"] if e["action"] == "delete"]
        _copy_blobs(batch.store, plan, entries)
        tabs = {e["tab"]: _content(batch.store, e) for e in entries}
        manifest = plan["manifest"]
        if manifest is not None and gone:             # deleted tabs stay until the edits that unlink them are in
            manifest = {**manifest, "tabs": manifest["tabs"] + [e for e in batch.manifest["tabs"] if e["id"] in gone]}
        batch.write(tabs, manifest)

        applied_ops, by_ops, uncovered = [], set(), set()
        for e in entries:
            report["applied"].append({"tab": e["tab"], "op": e["action"] + "_tab", "feature": None})
            applied_ops.append({"op": "write_tab", "tab": e["tab"], "hash": e["hash"]})
        for e in plan["tabs"]:
            if e["action"] != "ops":
                continue
            for op in e["ops"]:
                try:
                    batch.edit(e["tab"], op)
                except SessionError as ex:
                    report["skipped"].append(_refused(e, op, str(ex)))
                    continue
                by_ops.add(e["tab"])
                if op["op"] in _NO_INVERSE:
                    uncovered.add(e["tab"])
                applied_ops.append({**op, "tab": e["tab"]})
                report["applied"].append({"tab": e["tab"], "op": op["op"], "feature": _named(op)})
        if gone:
            batch.write(manifest=plan["manifest"], delete=gone)
            report["applied"] += [{"tab": t, "op": "delete_tab", "feature": None} for t in gone]
        batch.stage_edited()
        inverse = batch.inverse(by_ops, uncovered)
        report["applied"] += _renames(batch)

        report["failed"] = [{"tab": tab, "feature": fid, "name": name, "error": error,
                             "new": (tab, fid) not in errors_before}
                            for (tab, fid), (name, error) in _errors(session).items()]
        summary = "Merge {} into {}: {} applied, {} clashes, {} skipped, {} failed".format(
            source_name, target_name, len(report["applied"]), len(report["clashes"]), len(report["skipped"]),
            len(report["failed"]))
        marker = {"op": MP.MERGE, "source": plan["source"], "base": plan["base"], "ids": plan["ids"]}
        try:
            mv = batch.commit([marker, *applied_ops], person, summary, inverse, MP.MERGE,
                              [uuid.UUID(plan["source"])])
        except HeadMoved:                               # written behind this session's back: move to that head
            batch.store.discard()
            batch.store.refresh()
            batch.touched |= set(batch.store.tab_hashes())
            raise Stale() from None
    report["microversion"] = str(mv)
    return report, sorted(batch.touched | batch.consumed)


def _renames(batch):
    """The "applied" items of the names a replay changed: of tabs it kept, and of the Document."""
    after = json.loads(bytes(batch.store.read_manifest()))
    names = {e["id"]: e.get("name") for e in batch.manifest.get("tabs", [])}
    out = [{"tab": e["id"], "op": "rename_tab", "feature": None} for e in after.get("tabs", [])
           if e["id"] in names and names[e["id"]] != e.get("name")]
    if after.get("name") != batch.manifest.get("name"):
        out.append({"tab": None, "op": "rename", "feature": None})
    return out


def _content(store, entry):
    if entry["data"] is not None:
        return entry["data"].encode("utf-8")
    return store._read_content(entry["hash"], f"tab {entry['tab']!r}")


def _copy_blobs(store, plan, entries):
    """A tab whose id changed in the merge keeps its blobs: record them under the new id too. Blob refs are not part
    of a Microversion; one that ends up unused does no harm."""
    pairs = {(e["blobs_from"], e["tab"]) for e in entries if e.get("blobs_from")}
    pairs |= {(old, new) for old, new in plan["ids"]["tabs"].items()}
    for old, new in pairs:
        store.conn.execute("INSERT INTO blob_ref (document, tab, key) SELECT document, %s, key FROM blob_ref "
                           "WHERE document = %s AND tab = %s ON CONFLICT DO NOTHING", (new, store.document_id, old))


def _named(op):
    """The feature or item id an edit names (a list of them for a delete), or None."""
    target = op.get("feature", op.get("item", op.get("id", op.get("folder"))))
    if isinstance(target, dict):
        target = target.get("id")
    return target if target is not None else op.get("ids")


def _refused(entry, op, message):
    fid = _named(op)
    label = op.get("feature", {}).get("name") if isinstance(op.get("feature"), dict) else None
    return {"tab": entry["tab"], "tab_name": entry["name"], "feature": fid, "feature_name": label, "key": None,
            "reason": "refused", "op": op["op"], "message": message}


def _errors(session):
    """{(tab, feature or item id): (name, error)} of every tab as rebuilt now; a tab that did not open is (tab, None)."""
    out = {}
    for t in session.tabs():
        tid = t["id"]
        if t["state"] in ("failed", "crashed"):
            out[tid, None] = (t["name"], t["error"])
            continue
        errors = session._eng.state(tid)["errors"]
        if not errors:
            continue
        data = json.loads(session._tab_bytes(tid, session.store.blobs(tid)))
        names = {x.get("id"): x.get("name") for lst in ("features", *ITEM_LISTS) for x in data.get(lst) or []}
        for key, message in errors.items():
            out[tid, key] = (names.get(key) or key, message)
    return out


# =========================================================================== taking a merge back

def revert(session, inverse, person, marker, summary, changed_by):
    """Apply a merge's inverse (module docstring) as one Microversion whose ops start with `marker`. An entry that no
    longer fits is skipped. `changed_by(tab, probe)` names who changed what `probe(tab data)` reads. Returns
    (applied, skipped, ids of the tabs reopened or rebuilt), the items shaped as undo.py's."""
    from . import undo as U
    applied, skipped = [], []

    def skip(tab, reason, feature=None, key=None, probe=None):
        skipped.append({"tab": tab, "feature": feature, "key": key, "reason": reason,
                        "by": None if probe is None or tab is None else changed_by(tab, probe)})

    def took(tab, op, feature=None, key=None):
        applied.append({"tab": tab, "op": op, "feature": feature, "key": key})

    with _Batch(session) as batch:
        now = batch.before
        entries = [dict(e) for e in batch.manifest.get("tabs", [])]
        by_id = {e["id"]: e for e in entries}
        tabs, gone, marks = {}, [], []
        manifest = {**batch.manifest, "tabs": entries}
        for e in sorted((e for e in inverse if e["merge"] == "tab"), key=lambda e: e["index"]):
            tid = e["tab"]
            if e["before"] is None:                          # the merge added it
                if tid not in now:
                    skip(tid, "gone")
                elif now[tid] != e["after"]:
                    skip(tid, "changed", probe=lambda d: d)
                else:
                    gone.append(tid)
                continue
            if e["after"] is None:                           # the merge deleted it
                if tid in now:
                    skip(tid, "exists")
                    continue
                entries.insert(min(e["index"], len(entries)), dict(e["entry"]))
                took(tid, "add_tab")
            elif tid not in now:
                skip(tid, "gone")
                continue
            elif now[tid] != e["after"]:
                skip(tid, "changed", probe=lambda d: d)
                continue
            else:
                took(tid, "write_tab")
            tabs[tid] = batch.store._read_content(e["before"], f"tab {tid!r}")
            marks.append({"op": "write_tab", "tab": tid, "hash": e["before"]})
        for e in (e for e in inverse if e["merge"] == "name"):
            holder = manifest if e["tab"] is None else next((x for x in entries if x["id"] == e["tab"]), None)
            if holder is None or holder.get("name") != e["after"]:
                skip(e["tab"], "gone" if holder is None else "changed", key="name")
                continue
            holder["name"] = e["before"]
            took(e["tab"], "rename_tab" if e["tab"] else "rename", key="name")
        batch.write(tabs, manifest if manifest != batch.manifest else None)

        by_ops = set()
        for e in (e for e in inverse if e["merge"] == "ops"):
            tid = e["tab"]
            kind = session.tab_kind(tid)
            if kind not in INVERSE_KINDS or not batch.store.has_tab(tid):
                skip(tid, "gone")
                continue
            ops, refused = U._check(kind, e["ops"], json.loads(batch.data(tid)))
            for op, (feature, key, reason, probe) in refused:
                skip(tid, reason, feature, key, probe)
            for op in ops:
                feature, key = U._where(kind, op)
                try:
                    batch.edit(tid, op)
                except SessionError:
                    skip(tid, "refused", feature, key)
                    continue
                by_ops.add(tid)
                marks.append({**op, "tab": tid})
                took(tid, op["op"], feature, key)

        if gone:
            linked = [t for t in gone if any(MP._links_to(json.loads(batch.data(x)), t)
                                             for x in batch.store.list_tabs() if x != t and x not in gone)]
            for t in linked:
                skip(t, "linked")
            gone = [t for t in gone if t not in linked]
            for t in gone:
                took(t, "delete_tab")
            left = [e for e in manifest["tabs"] if e["id"] not in gone]
            if gone:
                batch.write(manifest={**manifest, "tabs": left}, delete=gone)
        batch.stage_edited()
        batch.commit([marker, *marks], person, summary, batch.inverse(by_ops))
    return applied, skipped, sorted((batch.touched | batch.consumed) & set(batch.store.tab_hashes()))


# =========================================================================== for the routes

def _key_of(server, document, workspace):
    from ..serve import session_key
    return session_key(document, workspace)


async def preview(server, document, source, target):
    """{"plan", "claimed"}: what a merge would do and who would block it. Writes nothing."""
    hosted = server.hosted
    plan = await server._off_loop(plan_for, hosted._connect, hosted._blobs, document, source, target)
    d = server.docs.get(_key_of(server, document, target))
    if d is not None:
        affected = await server._in_session(d, lambda: affected_tabs(d.session, plan))
    else:
        affected = await server._off_loop(_affected_closed, hosted, document, target, plan)
    return {"plan": plan, "claimed": await server._holders(document, target, affected) if affected else []}


def _affected_closed(hosted, document, target, plan):
    store = PostgresStore(hosted._connect, hosted._blobs, document, target)
    try:
        return affected_tabs(store, plan)
    finally:
        store.close()


async def merge(server, document, source, target, expected, person, client=None):
    """Plan again, refuse a plan whose hash is not `expected` or that a holder blocks, and replay it as `person` (a
    person id) on `target`, through its open session (whose clients get `changed` and `merged`) or one opened for
    this. Returns the report."""
    hosted = server.hosted
    key = _key_of(server, document, target)
    async with server._open_lock:                            # no open or close of the session meanwhile
        # plans first, so an unknown Workspace is refused before a lease or session is made for it
        plan = await server._off_loop(plan_for, hosted._connect, hosted._blobs, document, source, target)
        if plan["hash"] != expected:
            raise Stale()
        d = server.docs.get(key)
        if d is not None:
            return await _merge_open(server, d, plan, source, person, client)
        if plan["up_to_date"]:
            return {"microversion": None, "up_to_date": True, "applied": [], "clashes": [], "skipped": [],
                    "failed": []}
        if await server._off_loop(hosted.lease.take, document, target) is not None:
            raise Conflict("the Document is open on another host")
        try:
            session = await server._off_loop(functools.partial(
                hosted.session, document, workspace=target, spares=0, meshes=False))
            try:
                holders = await server._holders(document, target, affected_tabs(session, plan))
                if holders:
                    raise Claimed(holders)
                report, _ = await server._off_loop(apply_plan, session, plan, person, source, target)
                return report
            finally:
                await server._off_loop(session.close)
        finally:
            await server._off_loop(server._release_lease, key)


async def _merge_open(server, d, plan, source, person, client):
    def look():
        d.check_writable()
        return affected_tabs(d.session, plan)

    def work():
        d.check_writable()
        try:
            report, rebuilt = apply_plan(d.session, plan, person, source, d.workspace)
            if report["microversion"] is None:
                return report, [], []
            d.seq += 1
            d.refresh_tab_ids()
            rebuilt = [t for t in rebuilt if t in d.tab_ids]
            return report, rebuilt, server._tab_view(d, rebuilt)
        except BaseException:
            server._republish(d)
            raise

    affected = await server._in_session(d, look)
    holders = await server._holders(d.id, d.workspace, affected) if affected else []
    if holders:
        raise Claimed(holders)
    report, rebuilt, tabs = await server._in_session(d, work)
    if report["microversion"] is None:
        return report
    server._arm_burst(d)
    await server._announce(d, {"type": "changed", "document": d.id, "client": client, "base": None,
                               "rebuilt": rebuilt,
                               "revisions": {t["id"]: t["revision"] for t in tabs if t["id"] in rebuilt},
                               "saved": []}, tabs)
    await server._broadcast({"type": "merged", "document": d.id, "client": client, "source": source, **report}, d)
    return report
