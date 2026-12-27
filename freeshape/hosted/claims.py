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
"""
from __future__ import annotations

import time

LAPSE = 30.0                    # seconds a claim outlives its holder's last socket


class Claim:
    """One held claim. `holds` counts the opens of the holding client (a sketch and a dialog on one feature); the
    claim stays until each is closed. `lapse_at` is the clock time the claim lapses at, or None while the client
    has a socket. `watchers` and `request` are for I4.2 and I4.3; nothing here fills them."""
    __slots__ = ("key", "person", "client", "since", "holds", "lapse_at", "watchers", "request")

    def __init__(self, key, person, client, since):
        self.key, self.person, self.client, self.since = key, person, client, since
        self.holds = 1
        self.lapse_at = None
        self.watchers = set()
        self.request = None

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
    def __init__(self, on_release=None, clock=time.monotonic, wall=time.time):
        self.on_release = on_release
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

    def _end(self, c, reason):
        if self.held.get(c.key) is c:
            del self.held[c.key]
        if self.on_release is not None:
            self.on_release(c, reason)
        return c
