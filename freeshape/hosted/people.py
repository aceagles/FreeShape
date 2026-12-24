"""People (I2.2, US-04): the `person` row behind each request, found or made by email.

`upsert` is the one door: the first request by an email inserts a row, a later one inserts nothing, and a changed
display name is written over the old one. `Person.id` is a UUID: the key of `document.owner` and
`microversion.person`. `PeopleCache` skips the database for a (email, name) pair it has already stored.
"""
from __future__ import annotations

import threading
import uuid
from dataclasses import dataclass


@dataclass(frozen=True)
class Person:
    """A row of `person`: `id` (UUID), `email` and `name`."""
    id: uuid.UUID
    email: str
    name: str

    def public(self):
        """The {id, name, email} the WebSocket hello carries."""
        return {"id": str(self.id), "name": self.name, "email": self.email}


def upsert(connect, email, name):
    """The Person with `email`: made on first sight, its name updated when `name` differs. `connect` returns a new
    psycopg connection. The email is stored stripped and lower-case, so one row serves every spelling of it."""
    email = email.strip().lower()
    with connect() as conn:
        row = conn.execute(
            "INSERT INTO person (id, email, name) VALUES (%s, %s, %s) "
            "ON CONFLICT (email) DO UPDATE SET name = EXCLUDED.name WHERE person.name IS DISTINCT FROM EXCLUDED.name "
            "RETURNING id, email, name", (uuid.uuid4(), email, name)).fetchone()
        if row is None:                                      # the row exists with this name: nothing to write
            row = conn.execute("SELECT id, email, name FROM person WHERE email = %s", (email,)).fetchone()
        conn.commit()
    return Person(row[0], row[1], row[2])


def is_admin(email, admins):
    """True when `email` is in `admins` (lower-case emails, as the hosted config holds them)."""
    return email.strip().lower() in admins


class PeopleCache:
    """`upsert` that remembers each (email, name) it has stored, so a busy person costs one query, not one a request."""

    def __init__(self, connect):
        self._connect = connect
        self._seen = {}
        self._lock = threading.Lock()

    def person(self, identity):
        """The Person of an identity.Identity."""
        key = (identity.email, identity.name)
        with self._lock:
            hit = self._seen.get(key)
        if hit is not None:
            return hit
        found = upsert(self._connect, identity.email, identity.name)
        with self._lock:
            self._seen = {k: v for k, v in self._seen.items() if k[0] != identity.email}   # one name per email
            self._seen[key] = found
        return found
