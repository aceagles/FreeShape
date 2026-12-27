"""Feature claims (I4.1, ADR 0019): one holder at a time edits a feature.

A claim is keyed by (Document, Workspace, tab, feature). The tab is part of the key because imported feature ids are
unique only within a tab. Under `serve --hosted`, `sketch.open` of an existing sketch and opening the dialog of an
existing feature take the claim for the opener's client; a new sketch on a plane and a new-feature dialog claim
nothing. A second client that opens the feature is refused with the claim's message:

    {"type": "claimed", document, workspace, tab, feature, holder: {person, name}, since}

on the socket (with the request's `id` and `for`), or as the body of a 409 over HTTP (with an `error` text).
`since` is when the claim was taken, ISO 8601 UTC.

A claim ends when its holder closes the sketch or dialog (`release`), when the holder's client expires or its
Document closes, or `LAPSE` seconds after the holder's last socket closes (`lapse_after_disconnect`) unless the same
client id reconnects first (`reconnect`). Deadlines are read from `clock`, an injectable monotonic clock; an overdue
claim is dropped on the next `claim` or `holder`, or by `sweep`, which the server also runs on a timer.

Every end goes through the registry and calls `on_release(claim, reason)`, reason one of "closed", "lapsed",
"expired" or "document closed", so the server can act on it (I4.4 commits the holder's open sketch there). A `Claim`
is an object, not a tuple, so later cards can hang watchers (I4.2) and take-over requests (I4.3) on it. Folder mode
makes no registry. Event-loop thread only.

Watching (I4.2): a client refused with `claimed`, or that sends `watch`, is a watcher of the claim until it sends
`unwatch`, its last socket on the Document closes, or the claim ends. `Claim.watchers` holds client ids. The server
`offer`s the holder's solved sketch (`sketch`: sketch.changed and sketch.drag.moved, the later wins; `frame`:
sketch.frame) and the dialog's newest preview (`preview`). The registry keeps the latest message of each slot and
hands them to `deliver(claim, watchers, messages)` at most `WATCH_RATE` times a second per claim: the first at once,
later ones when the window ends (one timer per claim). Offering solves and builds nothing; the server offers only
while a claim has watchers.
"""
from __future__ import annotations

import time

LAPSE = 30.0                    # seconds a claim outlives its holder's last socket
WATCH_RATE = 20                 # sends a second to a claim's watchers
WATCH_GAP = 1.0 / WATCH_RATE


class Claim:
    """One held claim. `holds` counts the opens of the holding client (a sketch and a dialog on one feature); the
    claim stays until each is closed. `lapse_at` is the clock time the claim lapses at, or None while the client
    has a socket. `watchers` is a set of client ids (I4.2); `request` is for I4.3, nothing here fills it."""
    __slots__ = ("key", "person", "client", "since", "holds", "lapse_at", "watchers", "request",
                 "pending", "next_ok", "timer")

    def __init__(self, key, person, client, since):
        self.key, self.person, self.client, self.since = key, person, client, since
        self.holds = 1
        self.lapse_at = None
        self.watchers = set()
        self.request = None
        self.pending = {}                                    # slot -> the latest message waiting for the window
        self.next_ok = 0.0                                   # the tick time of the next send to the watchers
        self.timer = None

    def holder(self):
        """{person, name} of the holder; both None for a client with no person (not under --hosted)."""
        p = self.person
        return {"person": None if p is None else str(p.id), "name": None if p is None else p.name}

    def message(self):
        """The `claimed` message a refused opener gets."""
        document, workspace, tab, feature = self.key
        return {"type": "claimed", "document": document, "workspace": workspace, "tab": tab, "feature": feature,
                "holder": self.holder(),
                "since": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(self.since))}


class Claimed(Exception):
    """Another client holds the claim: `claim` is theirs."""

    def __init__(self, claim):
        self.claim = claim
        name = claim.person.name if claim.person is not None else "another client"
        super().__init__(f"feature {claim.key[3]} is being edited by {name}")

    def message(self):
        return self.claim.message()


class ClaimRegistry:
    def __init__(self, on_release=None, clock=time.monotonic, wall=time.time, deliver=None, tick=time.monotonic):
        self.on_release = on_release
        self.deliver = deliver                               # (claim, watchers, messages): send them; may not block
        self.tick = tick                                     # the watcher rate window; not `clock`, which tests move
        self.clock = clock                                   # deadlines; tests swap in a fake one
        self.wall = wall                                     # `since`
        self.held = {}                                       # key -> Claim

    def claim(self, key, person, client):
        """Take the claim on `key` (document, workspace, tab, feature) for `client`, a person's client id. The
        holding client taking it again adds a hold. Raises Claimed when another client holds it."""
        self.sweep()
        c = self.held.get(key)
        if c is None:
            c = self.held[key] = Claim(key, person, client, self.wall())
        elif c.client == client:
            c.holds += 1
        else:
            raise Claimed(c)
        return c

    def release(self, key, client, reason="closed"):
        """One hold of `client` on `key` is closed; the claim ends with its last hold. A client that does not hold
        `key` (its claim lapsed and another took it) changes nothing. The ended Claim, or None."""
        c = self.held.get(key)
        if c is None or c.client != client:
            return None
        c.holds -= 1
        if c.holds > 0:
            return None
        return self._end(c, reason)

    def holder(self, key):
        """The Claim on `key`, or None."""
        self.sweep()
        return self.held.get(key)

    def lapse_after_disconnect(self, client, seconds=LAPSE):
        """`client`'s last socket closed: each of its claims lapses `seconds` from now. The number of claims."""
        at = self.clock() + seconds
        mine = [c for c in self.held.values() if c.client == client]
        for c in mine:
            c.lapse_at = at
        return len(mine)

    def reconnect(self, client):
        """`client` has a socket again: its claims no longer lapse."""
        for c in self.held.values():
            if c.client == client:
                c.lapse_at = None

    def release_client(self, client, reason="expired"):
        """End every claim of `client` (its registry entry expired)."""
        for c in [c for c in self.held.values() if c.client == client]:
            self._end(c, reason)

    def release_session(self, document, workspace, reason="document closed"):
        """End every claim on the session (`document`, `workspace`) (it closed)."""
        for c in [c for c in self.held.values() if c.key[:2] == (document, workspace)]:
            self._end(c, reason)

    def sweep(self):
        """End the claims whose lapse time has come; the list of them."""
        now = self.clock()
        due = [c for c in self.held.values() if c.lapse_at is not None and c.lapse_at <= now]
        for c in due:
            self._end(c, "lapsed")
        return due

    # ------------------------------------------------------------------ watchers (I4.2)
    def watch(self, key, client):
        """`client` watches the claim on `key`. The Claim, or None when nobody holds `key` or `client` is the
        holder. Watching twice changes nothing."""
        c = self.holder(key)
        if c is None or c.client == client:
            return None
        c.watchers.add(client)
        return c

    def unwatch(self, key, client):
        """`client` stops watching `key`: whether it was."""
        c = self.held.get(key)
        if c is None or client not in c.watchers:
            return False
        c.watchers.discard(client)
        return True

    def unwatch_client(self, client, session=None):
        """`client` watches nothing any more: on every claim, or only those of `session` (document, workspace)."""
        for c in self.held.values():
            if session is None or c.key[:2] == session:
                c.watchers.discard(client)

    def offer(self, c, slot, message):
        """The holder's newest `message` for `slot` ("sketch", "frame" or "preview"). It replaces an older one still
        waiting; it goes to the watchers now, or when the claim's window ends."""
        if not c.watchers or self.deliver is None:
            return
        c.pending[slot] = message
        if c.timer is not None:                              # a send is already waiting: it will carry this
            return
        now = self.tick()
        if now >= c.next_ok:
            self._flush(c)
        else:
            from asyncio import get_running_loop
            c.timer = get_running_loop().call_later(c.next_ok - now, self._flush, c)

    def _flush(self, c):
        c.timer = None
        messages, c.pending = list(c.pending.values()), {}
        c.next_ok = self.tick() + WATCH_GAP
        if messages and c.watchers:
            self.deliver(c, set(c.watchers), messages)

    def _end(self, c, reason):
        if self.held.get(c.key) is c:
            del self.held[c.key]
        if c.timer is not None:
            c.timer.cancel()
            c.timer = None
        c.watchers.clear()
        c.pending.clear()
        if self.on_release is not None:
            self.on_release(c, reason)
        return c
