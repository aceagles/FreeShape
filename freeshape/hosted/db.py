"""Hosted store database access: connect, and apply the numbered SQL migrations in ``migrations/``."""
from __future__ import annotations

import re
from pathlib import Path

import psycopg

MIGRATIONS_DIR = Path(__file__).with_name("migrations")
_NAME = re.compile(r"^(\d{4})_[\w-]+\.sql$")
_LOCK_KEY = 0x46535F4D4947  # "FS_MIG": serialises concurrent migrate calls


class SchemaTooNew(Exception):
    """The database holds a schema version newer than this code knows."""

    def __init__(self, found: int, supported: int):
        super().__init__(f"database schema version {found} is newer than the newest migration ({supported})")
        self.found = found
        self.supported = supported


def connect(dsn: str) -> psycopg.Connection:
    """Open a connection. Transactions are explicit: callers commit."""
    return psycopg.connect(dsn)


def _migrations() -> list[tuple[int, Path]]:
    found = []
    for path in MIGRATIONS_DIR.iterdir():
        m = _NAME.match(path.name)
        if m:
            found.append((int(m.group(1)), path))
    found.sort()
    return found


def schema_version(conn: psycopg.Connection) -> int:
    """The newest applied migration number, or 0 when none has been applied."""
    try:
        row = conn.execute("SELECT max(version) FROM schema_version").fetchone()
    except psycopg.errors.UndefinedTable:
        conn.rollback()
        return 0
    conn.rollback()  # end the read-only transaction this opened
    return row[0] or 0


def migrate(conn: psycopg.Connection) -> int:
    """Apply every migration newer than the database's version, each in its own transaction.

    Returns the resulting version. Raises SchemaTooNew, changing nothing, when the database is newer than the files.
    """
    files = _migrations()
    newest = files[-1][0] if files else 0
    conn.rollback()
    conn.execute("SELECT pg_advisory_lock(%s)", (_LOCK_KEY,))
    try:
        current = schema_version(conn)
        if current > newest:
            raise SchemaTooNew(current, newest)
        for number, path in files:
            if number <= current:
                continue
            with conn.transaction():
                conn.execute("CREATE TABLE IF NOT EXISTS schema_version "
                             "(version integer PRIMARY KEY, applied_at timestamptz NOT NULL DEFAULT now())")
                conn.execute(path.read_text(encoding="utf-8"))
                conn.execute("INSERT INTO schema_version (version) VALUES (%s)", (number,))
        conn.commit()
        return max(current, newest)
    finally:
        conn.rollback()
        conn.execute("SELECT pg_advisory_unlock(%s)", (_LOCK_KEY,))
        conn.commit()
