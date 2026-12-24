"""The placement lease (I7.1): which `serve --hosted` host has a (Document, Workspace) open.

A host takes the lease when it opens the session, renews it every `HEARTBEAT_SECONDS`, and deletes it on close. A
lease nobody renewed for `LEASE_SECONDS` may be taken by any host, so a host that died does not hold a Document
for ever. Expiry is judged by the database's `now()`, so hosts with skewed clocks agree. Every method is a short
transaction on its own connection (run it off the event loop).

`clock` is for tests: a callable returning a timezone-aware datetime that stands in for `now()` in every statement.
"""
from __future__ import annotations

HEARTBEAT_SECONDS = 10.0        # between renewals
LEASE_SECONDS = 30.0            # how far a take or a renewal pushes `expires` past now

_NOW = "coalesce(%(now)s::timestamptz, now())"
_TAKE = f"""
INSERT INTO document_lease (document, workspace, host, expires)
VALUES (%(document)s, %(workspace)s, %(host)s, {_NOW} + %(ttl)s * interval '1 second')
ON CONFLICT (document, workspace) DO UPDATE
   SET host = EXCLUDED.host, expires = EXCLUDED.expires
 WHERE document_lease.expires < {_NOW} OR document_lease.host = EXCLUDED.host
RETURNING host
"""
_RENEW = f"""
UPDATE document_lease SET expires = {_NOW} + %(ttl)s * interval '1 second'
 WHERE document = %(document)s AND workspace = %(workspace)s AND host = %(host)s
RETURNING host
"""


class Lease:
    """The leases taken by one host, `host`, in the database `connect()` opens."""

    def __init__(self, connect, host, clock=None, heartbeat=HEARTBEAT_SECONDS, ttl=LEASE_SECONDS):
        self._connect = connect
        self.host = host
        self.heartbeat = heartbeat
        self.ttl = ttl
        self._clock = clock

    def _args(self, document, workspace):
        return {"document": str(document), "workspace": workspace, "host": self.host, "ttl": self.ttl,
                "now": self._clock() if self._clock is not None else None}

    def take(self, document, workspace):
        """Take the lease in one statement: None when it is now this host's, else the name of the host that holds it."""
        args = self._args(document, workspace)
        with self._connect() as conn:
            for _ in range(2):                           # the holder may delete its row between our two statements
                if conn.execute(_TAKE, args).fetchone() is not None:
                    conn.commit()
                    return None
                row = conn.execute("SELECT host FROM document_lease WHERE document = %s AND workspace = %s",
                                   (args["document"], workspace)).fetchone()
                conn.commit()
                if row is not None:
                    return row[0]
        return "unknown"

    def renew(self, document, workspace):
        """Extend this host's lease to now + `ttl`. False when it is gone or another host holds it."""
        with self._connect() as conn:
            ok = conn.execute(_RENEW, self._args(document, workspace)).fetchone() is not None
            conn.commit()
            return ok

    def release(self, document, workspace):
        """Delete this host's lease (one another host holds is left alone)."""
        with self._connect() as conn:
            conn.execute("DELETE FROM document_lease WHERE document = %s AND workspace = %s AND host = %s",
                         (str(document), workspace, self.host))
            conn.commit()
