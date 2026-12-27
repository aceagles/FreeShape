"""Per-person view settings (I5.5, US-10): the eye of a part, the eye of a sketch / plane / axis and the open state of
a feature-list folder belong to the person who set them. Under `serve --hosted` the edits that set them
(`set_features_hidden`, `set_part_override` with only `hidden`, `set_folder_open`) write the person's `person_view`
row and nothing else: no Microversion, no `changed` for anyone. The outputs and mesh JSON sent to that person carry
the row's settings laid over the shared ones (`apply`).

A row holds, per (person, Document, Workspace, tab), three objects {id: bool}: `hidden_parts`, `hidden_features`
and `folders_open`. An id a person never set keeps the shared value, so a part the model hides stays hidden until the
person shows it, and false is a setting too.

I5.7: the row's `rollback` is the person's own rollback bar. `set_rollback` is a view edit too: it writes the column
(null: no rollback of their own, the whole feature list) and leaves the shared model's bar where it is. A person with
a rollback is sent `outputs_at(tab, rollback)` (`session_outputs_at`), with their hidden items laid over it, from a
cache keyed by (tab, revision, index) (`AtCache`); everyone else reads the shared outputs.
"""
from __future__ import annotations

import dataclasses
import json
import threading
import uuid
from collections import OrderedDict
from dataclasses import dataclass, field

from ..session import SessionError

FEATURE_EYE_TYPES = ("sketch", "plane", "axis", "context")      # the feature types that have an eye (as the executor)
STANDARD_PLANES = ("Top", "Front", "Right")


@dataclass
class View:
    """One person's settings for one tab."""
    hidden_parts: dict = field(default_factory=dict)
    hidden_features: dict = field(default_factory=dict)
    folders_open: dict = field(default_factory=dict)
    rollback: int | None = None      # I5.7: the person's rollback bar (features[:rollback] build); None: no bar of theirs

    def empty(self):
        """True when nothing is laid over the outputs (`apply`); `rollback` is not an overlay and is not counted."""
        return not (self.hidden_parts or self.hidden_features or self.folders_open)

    def key(self):
        """A string that is equal for equal overlays (a cache key for `apply`'s result; `rollback` is not in it)."""
        return json.dumps([self.hidden_parts, self.hidden_features, self.folders_open], sort_keys=True)


def is_view_edit(edit):
    """True for an edit dict that sets only view settings (the three ops above, and I5.7's `set_rollback`)."""
    if not isinstance(edit, dict):
        return False
    op = edit.get("op")
    if op in ("set_features_hidden", "set_folder_open", "set_rollback"):
        return True
    return op == "set_part_override" and "colors" not in edit and "hidden" in edit \
        and not any(k in edit for k in ("name", "color", "material"))


def load(connect, person, document, workspace, tab):
    """The View of `person` on a tab: the stored row, or an empty View."""
    with connect() as conn:
        row = conn.execute("SELECT hidden_parts, hidden_features, folders_open, rollback FROM person_view "
                           "WHERE person = %s AND document = %s AND workspace = %s AND tab = %s",
                           (person, uuid.UUID(str(document)), workspace, tab)).fetchone()
        conn.rollback()
    return View() if row is None else View(dict(row[0]), dict(row[1]), dict(row[2]), row[3])


def save(connect, person, document, workspace, tab, view):
    """Write `view` as the person's row for the tab."""
    with connect() as conn:
        conn.execute(
            "INSERT INTO person_view (person, document, workspace, tab, hidden_parts, hidden_features, folders_open, "
            "rollback) VALUES (%s, %s, %s, %s, %s::jsonb, %s::jsonb, %s::jsonb, %s) "
            "ON CONFLICT (person, document, workspace, tab) DO UPDATE SET hidden_parts = EXCLUDED.hidden_parts, "
            "hidden_features = EXCLUDED.hidden_features, folders_open = EXCLUDED.folders_open, "
            "rollback = EXCLUDED.rollback",
            (person, uuid.UUID(str(document)), workspace, tab, json.dumps(view.hidden_parts),
             json.dumps(view.hidden_features), json.dumps(view.folders_open), view.rollback))
        conn.commit()


def change(view, out, edit):
    """`view` with `edit` (a view edit, see `is_view_edit`) laid in, checked against the tab's shared outputs `out`.
    Raises SessionError for an id the tab does not have or an edit of the wrong shape."""
    from ..engine import contract as C
    if not isinstance(out, C.StudioOutputs):
        raise SessionError(f"{edit.get('op')}: only a Part Studio has these view settings")
    new = View(dict(view.hidden_parts), dict(view.hidden_features), dict(view.folders_open), view.rollback)
    op = edit["op"]
    if op == "set_rollback":
        index = edit.get("index")
        if index is not None and (isinstance(index, bool) or not isinstance(index, int) or index < 0):
            raise SessionError("set_rollback: index is a whole number from 0, or null for every feature")
        # as Document.set_rollback: at or past the end is no bar, so features added later build for this person
        new.rollback = None if index is None or index >= len(out.features) else index
    elif op == "set_part_override":
        part, hidden = edit.get("part"), edit.get("hidden")
        if not isinstance(hidden, bool):
            raise SessionError("set_part_override: hidden is true or false")
        if part not in {p.id for p in out.parts}:
            raise SessionError(f"no part {part!r} in this tab")
        new.hidden_parts[part] = hidden
    elif op == "set_features_hidden":
        ids, value = edit.get("ids"), edit.get("value")
        if not isinstance(value, bool) or not isinstance(ids, (list, tuple)):
            raise SessionError("set_features_hidden: ids is a list, value is true or false")
        known = {f.id: f for f in out.features}
        for i in ids:
            f = known.get(i)
            if f is None and i not in STANDARD_PLANES:
                raise SessionError(f"no feature {i!r} in this tab")
            if f is not None and f.type not in FEATURE_EYE_TYPES:
                raise SessionError(f"feature {i!r} has no eye (it is a {f.type})")
        for i in ids:
            new.hidden_features[i] = value
    else:
        folder, value = edit.get("folder"), edit.get("value")
        if folder not in {fo.id for fo in out.folders}:
            raise SessionError(f"no folder {folder!r} in this tab")
        if not isinstance(value, bool):
            raise SessionError("set_folder_open: value is true or false")
        new.folders_open[folder] = value
    return new


def apply(out, view):
    """`out` (a tab's shared outputs) with `view` laid over it; `out` itself when there is nothing to lay. Only the
    objects whose value differs are copied; meshes are shared, not copied."""
    from ..engine import contract as C
    if view is None or view.empty() or not isinstance(out, C.StudioOutputs):
        return out
    parts = [dataclasses.replace(p, hidden=view.hidden_parts[p.id]) if p.id in view.hidden_parts else p
             for p in out.parts]
    features = [dataclasses.replace(f, hidden=view.hidden_features[f.id]) if f.id in view.hidden_features else f
                for f in out.features]
    folders = [dataclasses.replace(fo, open=view.folders_open[fo.id]) if fo.id in view.folders_open else fo
               for fo in out.folders]
    canvases = [dataclasses.replace(c, hidden=view.hidden_features[c.id]) if c.id in view.hidden_features else c
                for c in out.canvases]
    return dataclasses.replace(out, parts=parts, features=features, folders=folders, canvases=canvases)


def session_outputs_at(session, tab, index):
    """The tab's Part Studio built from features[:index] (contract.Engine.outputs_at), asked of `session` (a
    DocumentSession) the way its `outputs` asks: a dead worker is restarted once, an EngineError is a SessionError.
    Session lock held."""
    from ..engine.contract import EngineError
    session._need_open(tab)
    try:
        return session._retry(tab, lambda: session._eng.outputs_at(tab, index))
    except EngineError as e:
        raise SessionError(f"tab {tab!r}: {e}") from e


class AtCache:
    """The rollback reads of one open Document: (tab, revision, index) -> what was made from `outputs_at` (serve.py
    keeps a _Published there). A new revision is a new key, so nothing is ever stale; the oldest of more than `size`
    entries is dropped. Safe to use from several threads."""

    def __init__(self, size=16):
        self.size = size
        self._lock = threading.Lock()
        self._items = OrderedDict()

    def get(self, tab, revision, index):
        if revision is None:
            return None
        with self._lock:
            hit = self._items.get((tab, revision, index))
            if hit is not None:
                self._items.move_to_end((tab, revision, index))
            return hit

    def put(self, tab, revision, index, value):
        if revision is None:                 # a tab that cannot say its revision is not cached
            return
        with self._lock:
            self._items[(tab, revision, index)] = value
            while len(self._items) > self.size:
                self._items.popitem(last=False)
