"""HostedSession: a DocumentSession on a PostgresStore that records one Microversion per edit (I1.7, US-02).

After an edit the engine accepts, the session fetches each changed tab's data from its worker (the path `save()`
uses), stages it on the store and commits one Microversion: `ops` the edit dicts, `op_format` OP_FORMAT_VERSION,
a short summary such as "set_param Extrude 1 depth", `inverse` the ops that undo it (I5.2, below) and the tab hash
map of the whole Document (the store builds it from its base head plus the staged tabs). One edit, one transaction.

`inverse` is inverse.inverse_ops of the edited Part Studio, Assembly or Variable Studio tab (INVERSE_KINDS, I5.2 and
I5.3), its head data before the edit against its data after ([] when the edit left the tab's data as it was). It is
None for a tab of another kind (a Drawing), and for a tab the head does not hold yet.

An edit the engine refuses writes nothing. When a batch (`submit_edits`) fails part way, or the commit itself
fails, the tabs the batch touched are reopened in the engine from the store's head data and nothing is staged, so
the engine never holds an edit the database does not.

Every edit is committed as it lands, so `save()` has nothing to write: it returns [] and the server answers
{"saved": []}. The server does not commit open sketches on save for a hosted session (`hosted` is True); drafts
hold them (I4.4).

Each Microversion records the values its ops set (I3.4): `set_values` maps (tab, feature, key path) to the SetValue
of the latest `set_param` on it (the person, the value and, once the server stamps it, the tab revision it made),
and `pending_sets` lists what the latest commit set, each beside the SetValue it replaced. An op that names a feature
and may change it in other ways (replace_feature, delete_feature, ...) drops that feature's records, since they no
longer say who set its values. hosted/notices.py turns them into `overwritten` notices.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass

from ..session import DocumentSession, SessionError
from .inverse import inverse_ops

INVERSE_KINDS = ("studio", "assembly", "variables")     # the tab kinds inverse_ops covers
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


class HostedSession(DocumentSession):
    """A DocumentSession over `store` (a PostgresStore) whose edits are committed as Microversions. `person` is the
    default author of each Microversion (None: no person); an edit names its own through `person` (the id of a
    people.Person, I2.2); the other arguments go to DocumentSession. Workers mint ids with the
    "hosted" policy (I1.6)."""

    hosted = True

    def __init__(self, store, person=None, **kw):
        kw.setdefault("id_policy", "hosted")
        self.person = person
        self.set_values = {}            # (tab, feature, key path) -> SetValue of the latest set_param on it (I3.4)
        self.pending_sets = []          # [((tab, feature, key path), new SetValue, replaced SetValue or None)]
        super().__init__(store, **kw)

    # ------------------------------------------------------------------ edits
    def submit_edit(self, tab, edit, person=None):
        """DocumentSession.submit_edit, then one Microversion holding `edit`, authored by `person`. Returns the rebuilt tab
        ids."""
        return self.submit_edits(tab, [edit], person)

    def submit_edits(self, tab, edits, person=None):
        """Apply every edit of `edits` to `tab`, in order, and record one Microversion whose ops are all of them.
        Returns the rebuilt tab ids (`tab` first, then the consumers, each once). Raises SessionError when any edit
        is refused; then no edit of the batch stays applied and nothing is committed."""
        edits = list(edits)
        if not edits:
            raise SessionError("submit_edits needs at least one edit")
        rebuilt = []
        try:
            for edit in edits:
                for t in DocumentSession.submit_edit(self, tab, edit):
                    if t not in rebuilt:
                        rebuilt.append(t)
        except BaseException:
            self._roll_back(rebuilt or [tab])
            raise
        try:
            self._commit(tab, edits, rebuilt, self.person if person is None else person)
        except BaseException:
            self._roll_back(rebuilt)
            raise
        return rebuilt

    def _commit(self, tab, edits, rebuilt, person):
        changed = {}
        for tid in rebuilt:
            if tid in self._failed:
                continue
            data = self._tab_bytes(tid, self.store.blobs(tid))
            if not self.store.has_tab(tid) or bytes(self.store.read_tab(tid)) != data:
                changed[tid] = data
        head = bytes(self.store.read_tab(tab)) if self.store.has_tab(tab) else None
        inverse = self._inverse(tab, head, changed.get(tab, head))
        for tid, data in changed.items():
            self.store.write_tab(tid, data)
        named = changed.get(tab) or head
        summary = "; ".join(self._summary(tab, e, named) for e in edits)
        self.store.commit(list(edits), person, summary, OP_FORMAT_VERSION, inverse)
        self.pending_sets = self._record_sets(tab, edits, person)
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
            if entry is None or tid in self._failed or not self.store.has_tab(tid):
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

    # ------------------------------------------------------------------ save
    def save(self):
        """Nothing to write: every edit is a Microversion already. Returns []."""
        self._need_alive()
        return []

    def has_unsaved(self):
        """Only a tab-list change (not committed by this card) is unsaved; edits are committed as they land."""
        return self._manifest_dirty


def _feature_name(data, fid):
    if data is None:
        return None
    try:
        features = json.loads(bytes(data).decode("utf-8")).get("features") or []
    except (ValueError, AttributeError):
        return None
    return next((f.get("name") for f in features if isinstance(f, dict) and f.get("id") == fid and f.get("name")),
                None)
