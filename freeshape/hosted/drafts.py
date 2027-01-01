"""Sketch drafts (I4.4): what an open hosted sketch shows, kept in the `sketch_draft` table so a restart loses nothing.

A draft row is keyed (document, workspace, tab, feature). `workspace` is the Workspace's id; callers name it, as the
server does, and every statement finds the id from (document, name). `data` is JSON: {"name", "plane", "sketch"},
the session's sketch and its params as sketch.state shows them. `person` is who drew it; `updated` is when it was
last written (the database's now()).

`feature` is the sketch's feature id. A new sketch has none yet, so its draft is keyed `new_key(plane, client)`:
"new:<plane hash>:<client id>", the plane hash being the first 32 hex digits of the SHA-256 of the plane reference
as canonical JSON. Two clients drafting new sketches on one plane keep a row each; a later new sketch on that plane,
by anyone, is offered the newest of them (`read_new`) and takes it over (`move`), so it is restored once.

`DraftTimer` decides when the server writes: `BURST` seconds after the last of a burst of changes, and at least every
`INTERVAL` seconds while changes keep coming. It runs on the event loop; the writes themselves go off it (each method
of `Drafts` is one short transaction on its own connection).
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import time
from datetime import timezone

INTERVAL = 5.0          # seconds: a sketch that keeps changing is written at least this often
BURST = 1.0             # seconds after the last change of a burst

_WS = "(SELECT id FROM workspace WHERE document = %(document)s AND name = %(workspace)s AND deleted IS NULL)"
_WRITE = f"""
INSERT INTO sketch_draft (document, workspace, tab, feature, person, data, updated)
SELECT %(document)s, w.id, %(tab)s, %(feature)s, %(person)s, %(data)s, now()
  FROM workspace w WHERE w.document = %(document)s AND w.name = %(workspace)s AND w.deleted IS NULL
ON CONFLICT (document, workspace, tab, feature) DO UPDATE
   SET person = EXCLUDED.person, data = EXCLUDED.data, updated = EXCLUDED.updated
"""
_READ = f"""
SELECT d.feature, d.data, d.person, p.name, d.updated
  FROM sketch_draft d LEFT JOIN person p ON p.id = d.person
 WHERE d.document = %(document)s AND d.workspace = {_WS} AND d.tab = %(tab)s AND d.feature {{match}}
 ORDER BY d.updated DESC LIMIT 1
"""


def plane_hash(plane):
    """The part of a new sketch's draft key that names its plane reference."""
    text = json.dumps(plane, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:32]


def new_key(plane, client):
    """The `feature` of the draft of a new sketch on `plane`, drawn by `client`."""
    return f"new:{plane_hash(plane)}:{client}"


class Draft:
    """One row as read: `key` (its feature column), `data` (the dict), `person` (id or None), `name` (the person's
    name or None) and `updated` (a timezone-aware datetime)."""
    __slots__ = ("key", "data", "person", "name", "updated")

    def __init__(self, key, data, person, name, updated):
        self.key, self.data, self.person, self.name, self.updated = key, data, person, name, updated

    def restored(self):
        """The `restored` field of the sketch.opened reply: {by: {person, name}, updated: ISO 8601 UTC}."""
        return {"by": {"person": None if self.person is None else str(self.person), "name": self.name},
                "updated": self.updated.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}


class Drafts:
    """The sketch_draft rows of the database `connect()` opens."""

    def __init__(self, connect):
        self._connect = connect

    @staticmethod
    def _args(document, workspace, tab, feature=None, **more):
        return {"document": str(document), "workspace": workspace, "tab": tab, "feature": feature, **more}

    def write(self, document, workspace, tab, feature, person, data):
        """Upsert the draft (`data` a dict, `person` an id or None)."""
        with self._connect() as conn:
            conn.execute(_WRITE, self._args(document, workspace, tab, feature,
                                            person=None if person is None else str(person),
                                            data=json.dumps(data)))
            conn.commit()

    def _one(self, match, args):
        with self._connect() as conn:
            row = conn.execute(_READ.format(match=match), args).fetchone()
            conn.commit()
        if row is None:
            return None
        try:
            data = json.loads(row[1])
        except ValueError:
            return None
        return Draft(row[0], data, row[2], row[3], row[4]) if isinstance(data, dict) else None

    def read(self, document, workspace, tab, feature):
        """The draft of feature `feature`, or None."""
        return self._one("= %(feature)s", self._args(document, workspace, tab, feature))

    def read_new(self, document, workspace, tab, plane):
        """The newest draft of a new sketch on `plane` (any client's), or None."""
        return self._one("LIKE %(feature)s", self._args(document, workspace, tab, f"new:{plane_hash(plane)}:%"))

    def move(self, document, workspace, tab, old, new):
        """Re-key draft `old` as `new` (a new sketch took over another client's draft); one it replaces is dropped."""
        args = self._args(document, workspace, tab, old, new=new)
        with self._connect() as conn:
            if old != new:
                conn.execute(f"DELETE FROM sketch_draft WHERE document = %(document)s AND workspace = {_WS} "
                             "AND tab = %(tab)s AND feature = %(new)s", args)
                conn.execute(f"UPDATE sketch_draft SET feature = %(new)s WHERE document = %(document)s "
                             f"AND workspace = {_WS} AND tab = %(tab)s AND feature = %(feature)s", args)
            conn.commit()

    def holders(self, document, workspace, tabs):
        """[{"person", "name"}] of the people with a draft in one of `tabs`."""
        with self._connect() as conn:
            rows = conn.execute(
                f"SELECT DISTINCT d.person, p.name FROM sketch_draft d LEFT JOIN person p ON p.id = d.person "
                f"WHERE d.document = %(document)s AND d.workspace = {_WS} AND d.tab = ANY(%(tabs)s)",
                {"document": str(document), "workspace": workspace, "tabs": list(tabs)}).fetchall()
            conn.commit()
        return [{"person": None if person is None else str(person), "name": name} for person, name in rows]

    def delete(self, document, workspace, tab, feature):
        """Remove the draft, if there is one."""
        with self._connect() as conn:
            conn.execute(f"DELETE FROM sketch_draft WHERE document = %(document)s AND workspace = {_WS} "
                         "AND tab = %(tab)s AND feature = %(feature)s", self._args(document, workspace, tab, feature))
            conn.commit()


class DraftTimer:
    """When to write one sketch's draft. `touch()` after each change; `fire()` is called (on the event loop)
    `burst` seconds after the last touch, or `interval` seconds after the first touch since the last fire, whichever
    comes first. `cancel()` stops it."""

    def __init__(self, fire, interval=INTERVAL, burst=BURST, clock=time.monotonic):
        self.fire, self.interval, self.burst, self.clock = fire, interval, burst, clock
        self.first = None                                    # clock time of the first change not yet written
        self.handle = None

    def touch(self):
        now = self.clock()
        if self.first is None:
            self.first = now
        if self.handle is not None:
            self.handle.cancel()
        at = min(now + self.burst, self.first + self.interval)
        self.handle = asyncio.get_running_loop().call_later(max(0.0, at - now), self._fire)

    def _fire(self):
        self.first = self.handle = None
        self.fire()

    def cancel(self):
        if self.handle is not None:
            self.handle.cancel()
        self.first = self.handle = None

