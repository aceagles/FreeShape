"""Presence (I3.5, ADR 0019): who is in a Workspace, which tab each person has open and what they have selected.

One `Presence` holds the live sockets of every open session (Document and Workspace, keyed by the session key). It
sends `{"type": "presence", document, workspace, people: [...]}` to the session's sockets when a socket joins, leaves
or changes its tab or selection. A person with several sockets is one entry with `clients` set to their count; its
`tab` and `selection` are those of the socket that changed last. A client may change its state at most
`RATE` times a second: a change inside the window is held and the latest one is sent when the window ends.

The server module supplies the I/O: `send(key, message)` (a coroutine that reaches the session's sockets) and
`spawn(coroutine)`. Feature claims (I4.1) will add a `claims` field to each entry; nothing here builds them.
"""
from __future__ import annotations

import hashlib
import json
import time

RATE = 10                       # changes a second, per client
MIN_GAP = 1.0 / RATE
MAX_SELECTION = 500             # picks in one selection
MAX_SELECTION_BYTES = 32 * 1024
# Twelve colours (hex), told apart on a light and a dark canvas; a person's is fixed by a hash of their id.
PALETTE = ("#e6194b", "#3cb44b", "#4363d8", "#f58231", "#911eb4", "#008080",
           "#f032e6", "#9a6324", "#808000", "#000075", "#e6a800", "#469990")


class Invalid(ValueError):
    """A presence message the server will not take; the text goes back to the client."""


def colour(person_id):
    """The palette colour of the person with id `person_id`: the same every time, on every server."""
    digest = hashlib.sha256(str(person_id).encode()).digest()
    return PALETTE[int.from_bytes(digest[:4], "big") % len(PALETTE)]


def parse(msg):
    """(tab, selection) of a client's presence message; raises Invalid. `tab` is a tab id or None, `selection` a list
    of picks (JSON values the client defines; the server only bounds their size)."""
    tab = msg.get("tab")
    if tab is not None and not (isinstance(tab, str) and 0 < len(tab) <= 64):
        raise Invalid("tab: a tab id of at most 64 characters, or null")
    selection = msg.get("selection", [])
    if not isinstance(selection, list) or len(selection) > MAX_SELECTION:
        raise Invalid(f"selection: a list of at most {MAX_SELECTION} picks")
    if len(json.dumps(selection)) > MAX_SELECTION_BYTES:
        raise Invalid("selection: too large")
    return tab, selection


class _Entry:
    __slots__ = ("person", "client", "tab", "selection", "stamp", "next_ok", "timer")

    def __init__(self, person, client):
        self.person, self.client = person, client
        self.tab, self.selection = None, []
        self.stamp = 0                                       # when this socket last changed, for the person's entry
        self.next_ok = 0.0                                   # the clock time of the next change that may be sent
        self.timer = None


class Presence:
    def __init__(self, send, spawn, clock=time.monotonic):
        self._send, self._spawn, self._clock = send, spawn, clock
        self._sessions = {}                                  # session key -> {socket: _Entry}
        self._stamp = 0

    def people(self, key):
        """The people of session `key`, one entry per person, by name then id."""
        by_person = {}
        for entry in self._sessions.get(key, {}).values():
            by_person.setdefault(entry.person.id, []).append(entry)
        out = []
        for pid, entries in by_person.items():
            latest = max(entries, key=lambda e: e.stamp)
            who = latest.person
            out.append({"person": str(pid), "name": who.name, "colour": colour(pid), "clients": len(entries),
                        "tab": latest.tab, "selection": latest.selection})
        return sorted(out, key=lambda p: (p["name"], p["person"]))

    def join(self, key, ws, person, client):
        """Add socket `ws` to session `key` and tell the session. Joining twice changes nothing."""
        if ws in self._sessions.get(key, {}) or person is None:
            return
        self._sessions.setdefault(key, {})[ws] = _Entry(person, client)
        self._announce(key)

    def leave(self, key, ws):
        """Take socket `ws` out of session `key` and tell the rest."""
        entries = self._sessions.get(key)
        entry = entries.pop(ws, None) if entries else None
        if entry is None:
            return
        if entry.timer is not None:
            entry.timer.cancel()
        if not entries:
            del self._sessions[key]
        else:
            self._announce(key)

    def change(self, key, ws, tab, selection):
        """Record socket `ws`'s tab and selection; tell the session now, or when the client's window ends. False when
        `ws` is not in the session."""
        entry = self._sessions.get(key, {}).get(ws)
        if entry is None:
            return False
        self._stamp += 1
        entry.tab, entry.selection, entry.stamp = tab, selection, self._stamp
        if entry.timer is not None:                          # a send is already waiting: it will carry this
            return True
        now = self._clock()
        if now >= entry.next_ok:
            entry.next_ok = now + MIN_GAP
            self._announce(key)
        else:
            from asyncio import get_running_loop
            entry.timer = get_running_loop().call_later(entry.next_ok - now, self._flush, key, ws)
        return True

    def _flush(self, key, ws):
        entry = self._sessions.get(key, {}).get(ws)
        if entry is None:
            return
        entry.timer = None
        entry.next_ok = self._clock() + MIN_GAP
        self._announce(key)

    def _announce(self, key):
        self._spawn(self._send(key, {"type": "presence", "people": self.people(key)}))
