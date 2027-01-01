"""The Import job queue in the hosted database (I4.3): the `import_job` table behind the job-store calls the runner
and serve use (see "the queue" in freeshape/importjob.py).

`claim` takes the host's advisory lock before it takes a job: a session-level Postgres advisory lock, named by this
host, held on a connection of its own until `release` (the runner calls it when the job ends). Two serve processes
with one host id therefore never run two imports at once, and a process that dies lets go of the lock with its
connection. The job it takes is the oldest queued one of any Document (`FOR UPDATE SKIP LOCKED`).

`fail_running` is the start-up rule: a job this host left `running` was running when serve died, so it becomes
`failed` with the restart reason (jobs another host is running are not touched). Its upload blob is still a blob of
the Document, so `retry` runs it again with no new upload.

Every other method is one short transaction on its own connection (call them off the event loop).
"""
from __future__ import annotations

import json
import uuid

from ..importjob import DONE, JOB_FIELDS

LOCK_CLASS = 0x494A4F42                     # "IJOB": the first half of the advisory lock key; the host names the second

_COLS = ("id::text, document::text, tab, person, name, blob, state, stage, done, total, reason, "
         "extract(epoch FROM created)::float8, extract(epoch FROM started)::float8, extract(epoch FROM ended)::float8")


def _job(row):
    return dict(zip(JOB_FIELDS, row)) if row is not None else None


class PgJobStore:
    """The jobs of the database `connect()` opens, run by the host named `host`."""

    def __init__(self, connect, host):
        self._connect = connect
        self.host = host
        self._lock_conn = None              # the connection that holds this host's advisory lock while a job runs

    def add(self, document, tab, person, name, blob, workspace=None):
        """Queue a job; `workspace` is the id of the Workspace it lands in (None: main)."""
        with self._connect() as conn:
            row = conn.execute(
                f"INSERT INTO import_job (id, document, tab, person, name, blob, workspace) "
                f"VALUES (%s, %s, %s, %s, %s, %s, %s) RETURNING {_COLS}",
                (uuid.uuid4(), str(document), tab, person, name, blob, workspace)).fetchone()
            conn.commit()
        return _job(row)

    def workspace_of(self, job_id):
        """The name now of the Workspace job `job_id` lands in ("main" for a job that names none); None when that
        Workspace was deleted."""
        with self._connect() as conn:
            name, deleted = conn.execute(
                "SELECT COALESCE(w.name, 'main'), w.deleted FROM import_job j LEFT JOIN workspace w "
                "ON w.id = j.workspace WHERE j.id = %s", (uuid.UUID(str(job_id)),)).fetchone()
            conn.commit()
        return None if deleted is not None else name

    def get(self, job_id):
        try:
            key = uuid.UUID(str(job_id))
        except ValueError:
            return None
        with self._connect() as conn:
            row = conn.execute(f"SELECT {_COLS} FROM import_job WHERE id = %s", (key,)).fetchone()
            conn.commit()
        return _job(row)

    def list(self, document):
        with self._connect() as conn:
            rows = conn.execute(f"SELECT {_COLS} FROM import_job WHERE document = %s ORDER BY created, id",
                                (str(document),)).fetchall()
            conn.commit()
        return [_job(r) for r in rows]

    def claim(self):
        """The oldest queued job, now running on this host; None when nothing is queued or this host is busy."""
        conn = self._connect()
        try:
            if not conn.execute("SELECT pg_try_advisory_lock(%s, hashtext(%s))", (LOCK_CLASS, self.host)).fetchone()[0]:
                conn.rollback()
                conn.close()
                return None
            row = conn.execute(
                f"UPDATE import_job SET state = 'running', started = now(), ended = NULL, stage = '', done = 0, "
                f"total = 0, reason = '', host = %s "
                f"WHERE id = (SELECT id FROM import_job WHERE state = 'queued' ORDER BY queued, id "
                f"FOR UPDATE SKIP LOCKED LIMIT 1) AND state = 'queued' RETURNING {_COLS}", (self.host,)).fetchone()
            conn.commit()
        except BaseException:
            conn.close()
            raise
        if row is None:
            self._unlock(conn)
            return None
        self._lock_conn = conn
        return _job(row)

    def _unlock(self, conn):
        try:
            conn.execute("SELECT pg_advisory_unlock(%s, hashtext(%s))", (LOCK_CLASS, self.host))
            conn.commit()
        finally:
            conn.close()

    def release(self):
        conn, self._lock_conn = self._lock_conn, None
        if conn is not None:
            self._unlock(conn)

    def progress(self, job_id, stage, done, total):
        try:
            key = uuid.UUID(str(job_id))
        except ValueError:
            return None
        with self._connect() as conn:
            row = conn.execute(f"UPDATE import_job SET stage = %s, done = %s, total = %s WHERE id = %s "
                               f"AND state = 'running' RETURNING {_COLS}", (stage, int(done), int(total), key)).fetchone()
            conn.commit()
        return _job(row)

    def finish(self, job_id, state, reason="", result=None):
        try:
            key = uuid.UUID(str(job_id))
        except ValueError:
            return None
        with self._connect() as conn:
            row = conn.execute(
                f"UPDATE import_job SET state = %s, reason = %s, ended = now(), result = %s::jsonb, "
                f"stage = CASE WHEN %s THEN 'done' ELSE stage END, "
                f"done = CASE WHEN %s THEN greatest(total, done) ELSE done END, "
                f"total = CASE WHEN %s THEN greatest(total, done) ELSE total END "
                f"WHERE id = %s AND state = 'running' RETURNING {_COLS}",
                (state, reason, json.dumps(result) if result is not None else None, state == DONE, state == DONE,
                 state == DONE, key)).fetchone()
            conn.commit()
        return _job(row)

    def cancel(self, job_id):
        try:
            key = uuid.UUID(str(job_id))
        except ValueError:
            return None
        with self._connect() as conn:
            row = conn.execute(
                f"UPDATE import_job SET state = 'cancelled', reason = 'the import was cancelled', ended = now() "
                f"WHERE id = %s AND state IN ('queued', 'running', 'failed') RETURNING {_COLS}", (key,)).fetchone()
            if row is None:
                row = conn.execute(f"SELECT {_COLS} FROM import_job WHERE id = %s", (key,)).fetchone()
            conn.commit()
        return _job(row)

    def retry(self, job_id):
        try:
            key = uuid.UUID(str(job_id))
        except ValueError:
            return None
        with self._connect() as conn:
            row = conn.execute(
                f"UPDATE import_job SET state = 'queued', stage = '', done = 0, total = 0, reason = '', "
                f"started = NULL, ended = NULL, queued = now(), result = NULL, host = NULL "
                f"WHERE id = %s AND state IN ('failed', 'cancelled') RETURNING {_COLS}", (key,)).fetchone()
            if row is None:
                row = conn.execute(f"SELECT {_COLS} FROM import_job WHERE id = %s", (key,)).fetchone()
            conn.commit()
        return _job(row)

    def fail_running(self, reason):
        with self._connect() as conn:
            rows = conn.execute(
                f"UPDATE import_job SET state = 'failed', reason = %s, ended = now() "
                f"WHERE state = 'running' AND host = %s RETURNING {_COLS}", (reason, self.host)).fetchall()
            conn.commit()
        return [_job(r) for r in rows]

    def result(self, job_id):
        try:
            key = uuid.UUID(str(job_id))
        except ValueError:
            return None
        with self._connect() as conn:
            row = conn.execute("SELECT result FROM import_job WHERE id = %s", (key,)).fetchone()
            conn.commit()
        return row[0] if row else None
