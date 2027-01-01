"""HostedSession: a DocumentSession on a PostgresStore that records one Microversion per edit (I1.7, US-02).

After an edit the engine accepts, the session fetches each changed tab's data from its worker (the path `save()`
uses), stages it on the store and commits one Microversion: `ops` the edit dicts, `op_format` OP_FORMAT_VERSION,
a short summary such as "set_param Extrude 1 depth", `inverse` the ops that undo it (I5.2, below) and the tab hash
map of the whole Document (the store builds it from its base head plus the staged tabs). One edit, one transaction.

`inverse` is inverse.inverse_ops of the edited Part Studio, Assembly, Variable Studio or Drawing tab (INVERSE_KINDS), its head data before the edit against its data after ([] when the edit left the tab's data as it was). It is
None for a tab of another kind, and for a tab the head does not hold yet.

An edit the engine refuses writes nothing. When a batch (`submit_edits`) fails part way, or the commit itself
fails, the tabs the batch touched are reopened in the engine from the store's head data and nothing is staged, so
the engine never holds an edit the database does not.

An imported file is never put in a Microversion: `keep_import_blob` writes it to the object store as a blob of the
tab first, and the import edit names its key (an "import" feature's `params.blob`, `insert_step`'s `blob`), so
`ops` and `inverse` stay small (ADR 0018); an edit that carries the base64 is refused (I4.7). Rows written before
this hold it inline; the tab data they name held the blob key already, so they reopen the same way. Every edit
waits `edit_timeout`; a Part Studio import is an Import job (freeshape/importjob.py), not an edit that waits.

Every edit is committed as it lands, so `save()` has nothing to write: it returns [] and the server answers
{"saved": []}. The server does not commit open sketches on save for a hosted session (`hosted` is True); drafts
hold them (I4.4).

Each Microversion records the values its ops set (I3.4): `set_values` maps (tab, feature, key path) to the SetValue
of the latest `set_param` on it (the person, the value and, once the server stamps it, the tab revision it made),
and `pending_sets` lists what the latest commit set, each beside the SetValue it replaced. An op that names a feature
and may change it in other ways (replace_feature, delete_feature, ...) drops that feature's records, since they no
longer say who set its values. hosted/notices.py turns them into `overwritten` notices.

A restore (and a merge) writes whole tabs and a manifest instead of edits: `write_whole`.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass

from .. import document as D
from ..session import DocumentSession, SessionError
from .inverse import inverse_ops
from .store_pg import content_hash

INVERSE_KINDS = ("studio", "assembly", "variables", "drawing")     # the tab kinds inverse_ops covers
OP_FORMAT_VERSION = 1           # microversion.op_format: the shape of the edit dicts in `ops`
KEEPS_VALUES = ("set_param", "rename_feature", "set_suppressed")     # ops that leave a feature's other values alone


@dataclass
class SetValue:
    """Who set a (tab, feature, key path) to `value`; `revision` is the edited tab's revision after that
    Microversion (None until the server stamps it, or when the tab had none)."""
    person: object
    value: object
    revision: int | None = None


def key_path(key):
    """The key path of a set_param `key`: a tuple of str (a str is one level, a list the keys down to a nested value),
    or None for a key of any other shape."""
    if isinstance(key, str):
        return (key,)
    if isinstance(key, list) and key and all(isinstance(k, str) for k in key):
        return tuple(key)
    return None


def has_inline_import(edit) -> bool:
    """True for an import edit that carries the file's bytes in the edit (the pre-ADR-0018 form): add_feature of an
    "import" feature with `params.data`, or insert_step with `data`. The write path refuses it; the reader still
    opens Microversions that hold one."""
    if not isinstance(edit, dict):
        return False
    if edit.get("op") == "insert_step":
        return "data" in edit
    f = edit.get("feature")
    return (edit.get("op") == "add_feature" and isinstance(f, dict) and f.get("type") == "import"
            and isinstance(f.get("params"), dict) and "data" in f["params"])


def write_whole(store, tabs, manifest, *, ops, person, summary, kind, extra_parents=(), inverse=None):
    """One Microversion of kind `kind` on `store`'s head that holds whole tabs: `tabs` maps tab id to its new data, or
    None to remove it (a tab not named stays), and `manifest` is the new manifest's bytes. `extra_parents` are parents
    besides the head. Returns its id. A refused commit (HeadMoved) leaves nothing staged. A session open on `store`
    uses `HostedSession.write_whole`, which also reloads its engine."""
    for tid, data in tabs.items():
        if data is None:
            store.delete_tab(tid)
        else:
            store.write_tab(tid, data)
    store.write_manifest(manifest)
    try:
        return store.commit(ops, person, summary, OP_FORMAT_VERSION, inverse, kind, extra_parents)
    except BaseException:
        store.discard()
        raise


class HostedSession(DocumentSession):
    """A DocumentSession over `store` (a PostgresStore) whose edits are committed as Microversions. `person` is the
    default author of each Microversion (None: no person); an edit names its own through `person` (the id of a
    people.Person, I2.2); the other arguments go to DocumentSession. Workers mint ids with the "hosted" policy (I1.6)."""

    hosted = True

    def __init__(self, store, person=None, **kw):
        kw.setdefault("id_policy", "hosted")
        self.person = person
        self.set_values = {}            # (tab, feature, key path) -> SetValue of the latest set_param on it (I3.4)
        self.pending_sets = []          # [((tab, feature, key path), new SetValue, replaced SetValue or None)]
        self._gone = {}                 # tab id -> its revision when it was removed, for one that comes back
        super().__init__(store, **kw)

    def keep_import_blob(self, tab, data):
        """Write an imported file's bytes `data` to the object store as a blob of `tab` (a blob_ref row) and return
        its key, for the import edit to name. Nothing is committed: a blob no Microversion names is unused."""
        self._need_open(tab)
        return self.store.write_blob(data, tab)

    # ------------------------------------------------------------------ edits
    def submit_edit(self, tab, edit, person=None):
        """DocumentSession.submit_edit, then one Microversion holding `edit`, authored by `person`. Returns the rebuilt tab
        ids."""
        return self.submit_edits(tab, [edit], person)

    def submit_edits(self, tab, edits, person=None, *, prefix=None, summary=None):
        """Apply every edit of `edits` to `tab`, in order, and record one Microversion whose ops are all of them.
        Returns the rebuilt tab ids (`tab` first, then the consumers, each once). Raises SessionError when any edit
        is refused; then no edit of the batch stays applied and nothing is committed. `prefix` (ops the engine never
        sees, such as undo.py's {"op": "undo", "of": id}) goes before the edits in `ops`; `summary` replaces the
        summary made from the edits."""
        return self.submit_tab_edits([(tab, edits)], person, prefix=prefix, summary=summary)

    def submit_tab_edits(self, batches, person=None, *, prefix=None, summary=None):
        """submit_edits over several tabs: `batches` is [(tab, edits)] and the one Microversion holds all their ops.
        With more than one tab each op also names its "tab" and there is no inverse (undo records it and skips it)."""
        batches = [(tab, list(edits)) for tab, edits in batches]
        edits = [e for _, es in batches for e in es]
        if not edits:
            raise SessionError("submit_edits needs at least one edit")
        if any(has_inline_import(e) for e in edits):
            raise SessionError("an import edit names its file by blob key; the bytes are not put in an edit "
                               "(upload the file and queue an Import job)")
        rebuilt = []
        try:
            for tab, es in batches:
                for edit in es:
                    for t in DocumentSession.submit_edit(self, tab, edit):
                        if t not in rebuilt:
                            rebuilt.append(t)
        except BaseException:
            self._roll_back(rebuilt + [t for t, _ in batches if t not in rebuilt])
            raise
        try:
            self._commit(batches, rebuilt, self.person if person is None else person, prefix, summary)
        except BaseException:
            self._roll_back(rebuilt)
            raise
        return rebuilt

    def commit_marker(self, ops, person, summary):
        """One Microversion whose `ops` change no tab (undo.py marks an edit with no inverse undone this way); its
        inverse is []. Returns its id."""
        self._need_alive()
        return self.store.commit(list(ops), person, summary, OP_FORMAT_VERSION, [])

    def set_document_name(self, name):
        """The Document was renamed (I2.2): show `name`, and write it with the next manifest."""
        self.name = self._fd.name = name

    def tab_kind(self, tab):
        """The kind of tab `tab` ("studio", "assembly", ...), or None for a tab the session does not have."""
        return next((e["kind"] for e in self._entries if e["id"] == tab), None)

    def _commit(self, batches, rebuilt, person, prefix=None, summary=None):
        changed = {}
        for tid in rebuilt:
            if tid in self._failed:
                continue
            data = self._tab_bytes(tid, self.store.blobs(tid))
            if not self.store.has_tab(tid) or bytes(self.store.read_tab(tid)) != data:
                changed[tid] = data
        heads = {t: bytes(self.store.read_tab(t)) if self.store.has_tab(t) else None for t, _ in batches}
        inverse = None
        if len(batches) == 1:
            tab = batches[0][0]
            inverse = self._inverse(tab, heads[tab], changed.get(tab, heads[tab]))
        for tid, data in changed.items():
            self.store.write_tab(tid, data)
        if summary is None:
            summary = "; ".join(self._summary(t, e, changed.get(t) or heads[t]) for t, es in batches for e in es)
        ops = [e if len(batches) == 1 else {**e, "tab": t} for t, es in batches for e in es]
        self.store.commit(list(prefix or []) + ops, person, summary, OP_FORMAT_VERSION, inverse)
        self.pending_sets = [s for t, es in batches for s in self._record_sets(t, es, person)]
        for tid in rebuilt:
            self._edited[tid] = 0
        for tid, data in changed.items():
            self._base[tid] = hashlib.sha256(data).hexdigest()

    def _record_sets(self, tab, edits, person):
        """Record in `set_values` what `edits` (one Microversion's, on `tab`) set, in order; returns the
        pending_sets of that Microversion."""
        out = []
        for e in edits:
            fid = e.get("feature") if isinstance(e, dict) else None
            if isinstance(fid, dict):                        # replace_feature, add_feature: the whole feature
                fid = fid.get("id")
            if not isinstance(fid, str):
                continue
            if e.get("op") == "set_param":
                path = key_path(e.get("key"))
                if path is None:
                    continue
                k = (tab, fid, path)
                new = SetValue(person, e.get("value"))
                out.append((k, new, self.set_values.get(k)))
                self.set_values[k] = new
            elif e.get("op") not in KEEPS_VALUES:
                for k in [k for k in self.set_values if k[0] == tab and k[1] == fid]:
                    del self.set_values[k]
        return out

    def _inverse(self, tab, before, after):
        """inverse_ops of tab `tab` from its data `before` the edit to its data `after`; None for a kind of tab not in
        INVERSE_KINDS or no `before`."""
        entry = next((e for e in self._entries if e["id"] == tab), None)
        if entry is None or entry["kind"] not in INVERSE_KINDS or before is None:
            return None
        if after == before:
            return []
        return inverse_ops(json.loads(before.decode("utf-8")), json.loads(after.decode("utf-8")), entry["kind"])

    def _roll_back(self, tabs):
        """Reopen `tabs` in the engine from the store's head data, dropping edits not committed. A tab that cannot
        be reopened is marked failed, as a tab that did not open."""
        for tid in tabs:
            entry = next((e for e in self._entries if e["id"] == tid), None)
            if entry is None or tid in self._failed or tid in self._pending or not self.store.has_tab(tid):
                continue
            try:
                raw = bytes(self.store.read_tab(tid))
                self._eng.close_tab(tid)
                self._eng.open_tab_data(entry["kind"], raw, tid, entry["name"], blobs=self.store.blobs(tid))
            except Exception as ex:          # noqa: BLE001 -- that tab's failure, reported by tabs()
                self._failed[tid] = f"{type(ex).__name__}: {ex}"
                continue
            self._edited[tid] = 0
        for tid in tabs:
            self._refresh_state(tid)

    @staticmethod
    def _summary(tab, edit, data):
        """"<op> <feature name> <key>": the parts the edit has, the feature named as the tab data names it."""
        parts = [str(edit.get("op", "edit"))]
        fid = edit.get("feature")
        if isinstance(fid, str):
            parts.append(_feature_name(data, fid) or fid)
        if isinstance(edit.get("key"), str):
            parts.append(edit["key"])
        return " ".join(parts)

    # ------------------------------------------------------------------ the tab list
    def add_tab(self, kind, name=None):
        """DocumentSession.add_tab, then one Microversion with the op `add_tab` {tab, kind, name, manifest}: the new
        tab's data and the manifest are committed. Returns the tab id."""
        old = D._id_policy                           # the manifest folder mints the tab id in this process
        D.set_id_policy("hosted")                    # (the workers' policy is their own): T<n>-<4 base32>
        try:
            tid = DocumentSession.add_tab(self, kind, name)
        finally:
            D._id_policy = old
        entry = next(e for e in self._entries if e["id"] == tid)
        self._commit_tab_list("add_tab", {"tab": tid, "kind": kind, "name": entry["name"]}, f"add_tab {entry['name']}", tid)
        return tid

    def rename_tab(self, tab, name):
        """DocumentSession.rename_tab, then one Microversion with the op `rename_tab` {tab, name, manifest}."""
        DocumentSession.rename_tab(self, tab, name)
        new = next(e["name"] for e in self._entries if e["id"] == tab)
        self._commit_tab_list("rename_tab", {"tab": tab, "name": new}, f"rename_tab {new}", tab)

    def delete_tab(self, tab):
        """DocumentSession.delete_tab (refused with TabLinked while another tab links to it), then one Microversion
        with the op `delete_tab` {tab, name, manifest}."""
        entry = next((e for e in self._entries if e["id"] == tab), None)
        revision = self._revision_of(tab)
        DocumentSession.delete_tab(self, tab)
        self._gone[tab] = revision
        self._commit_tab_list("delete_tab", {"tab": tab, "name": entry["name"]}, f"delete_tab {entry['name']}", tab,
                              delete=True)

    def _commit_tab_list(self, op, fields, summary, tab, delete=False):
        """Stage the manifest (and the data of `tab`, or its delete) and commit one Microversion. A tab-list change
        has no inverse (None): the inverse rules cover the contract ops of a tab's data."""
        if delete:
            self.store.delete_tab(tab)
            self._base.pop(tab, None)
        elif tab not in self._failed:
            data = self._tab_bytes(tab, self.store.blobs(tab))
            self.store.write_tab(tab, data)
            self._base[tab] = hashlib.sha256(data).hexdigest()
        for t in self._fd.tabs:                      # the manifest's name of each tab is the session's
            t.name = next(e["name"] for e in self._entries if e["id"] == t.id)
        self._fd.save()                              # no tab has a document: this writes the manifest only
        manifest = bytes(self.store.read_manifest())
        self.store.commit([{"op": op, **fields, "manifest": content_hash(manifest)}], self.person, summary,
                          OP_FORMAT_VERSION, None)
        self._manifest_base = hashlib.sha256(manifest).hexdigest()
        self._manifest_dirty = False
        self._added.clear()
        self._deleted.clear()
        if delete:
            self._edited.pop(tab, None)
        else:
            self._edited[tab] = 0

    # ------------------------------------------------------------------ whole tabs
    def write_whole(self, tabs, manifest, **commit):
        """`write_whole` on this session's store, then the engine reloads what changed. Returns (the Microversion's
        id, the ids of the tabs reopened: those changed, added or renamed and those that consume them)."""
        self._need_alive()
        self.load_all()                                  # a loading tab holds the old bytes
        consumers = set(self.consumers(tabs))
        mv = write_whole(self.store, tabs, manifest, **commit)
        return mv, self._reload(set(tabs), consumers)

    def _revision_of(self, tab):
        """The revision of tab `tab` in the engine, or 0 when it has none."""
        try:
            return self._eng.state(tab)["revision"]
        except Exception:                                # noqa: BLE001  (not open: never opened, or failed)
            return 0

    def _reload(self, changed, consumers):
        """Bring the tab list and the engine in step with the store's head: `changed` are the tab ids whose data was
        written or removed, `consumers` the tabs that read them. A reopened tab's revision goes on from its old one,
        so a client takes it as newer."""
        before = {e["id"]: e for e in self._entries}
        manifest = self._read_manifest()
        after = [{"id": e["id"], "kind": e.get("kind"), "file": e.get("file"),
                  "name": e.get("name") or e.get("kind") or ""} for e in manifest.get("tabs", [])]
        ids = {e["id"] for e in after}
        self.name = manifest.get("name", "")
        self._entries, self._fd = after, self._manifest_folder(manifest)

        raw = {}
        for e in after:
            tid = e["id"]
            try:
                self.store.place_tab(tid, e["file"])
                raw[tid] = bytes(self.store.read_tab(tid))
            except Exception as ex:                      # noqa: BLE001 -- that tab's failure
                self._failed[tid] = f"{type(ex).__name__}: {ex}"
        order = self._order(raw)                         # also says what each tab consumes, as it now is
        reopen = (changed | consumers | {e["id"] for e in after if before.get(e["id"]) != e}) & ids
        for e in order:                                  # upstream first, so this reaches their consumers
            if reopen.intersection(self._ups.get(e["id"], ())):
                reopen.add(e["id"])

        open_now = {t[0] for t in self._eng.tabs()}
        revisions = {}
        for tid in reopen | (set(before) - ids):
            if tid in open_now:
                revisions[tid] = self._revision_of(tid)
                self._eng.close_tab(tid)
        for tid in set(before) - ids:
            self._gone[tid] = revisions.get(tid, 0)
            for table in (self._failed, self._state, self._edited, self._base, self._ups):
                table.pop(tid, None)
            self._outside.discard(tid)
            self._renamed.discard(tid)
        for e in order:
            tid = e["id"]
            if tid not in reopen or tid not in raw:
                continue
            self._failed.pop(tid, None)
            self._renamed.discard(tid)
            revision = revisions.get(tid, self._gone.pop(tid, None))
            try:
                self._eng.open_tab_data(e["kind"], raw[tid], tid, e["name"], blobs=self.store.blobs(tid),
                                        revision=0 if revision is None else revision + 1)
            except Exception as ex:                      # noqa: BLE001
                self._failed[tid] = f"{type(ex).__name__}: {ex}"
                continue
            self._base[tid] = hashlib.sha256(raw[tid]).hexdigest()
            self._edited[tid] = 0
        for tid in reopen:
            self._refresh_state(tid)
        for k in [k for k in self.set_values if k[0] in changed]:
            del self.set_values[k]
        self.pending_sets = []
        return [e["id"] for e in order if e["id"] in reopen]

    # ------------------------------------------------------------------ save
    def save(self):
        """Nothing to write: every edit is a Microversion already. Returns []."""
        self._need_alive()
        return []

    def has_unsaved(self):
        """Nothing: edits and tab-list changes are committed as they land."""
        return False


def _feature_name(data, fid):
    if data is None:
        return None
    try:
        features = json.loads(bytes(data).decode("utf-8")).get("features") or []
    except (ValueError, AttributeError):
        return None
    return next((f.get("name") for f in features if isinstance(f, dict) and f.get("id") == fid and f.get("name")),
                None)
