-- Hosted store, schema version 6 (I4.3): the Import job queue. One row per Import job of a Document's tab.
-- `state` is queued, running, done, failed or cancelled; `stage`, `done` and `total` are the job's last reported
-- progress; `reason` says why a job failed or was cancelled. `blob` is the uploaded file (a Document-level blob, kept
-- so a retry needs no new upload). `queued` orders the queue (a retry goes to its back). `host` names the serve host
-- that is running, or last ran, the job: at start-up a host fails only its own running jobs. `result` is what a done
-- job produced (the stored build entry, mesh keys, model diagonal and the blob keys the job wrote), kept for the
-- step that applies it to the tab.

CREATE TABLE import_job (
    id       uuid PRIMARY KEY,
    document uuid NOT NULL REFERENCES document (id) ON DELETE CASCADE,
    tab      text NOT NULL,
    person   text NOT NULL,
    name     text NOT NULL,
    blob     text NOT NULL,
    state    text NOT NULL DEFAULT 'queued'
             CHECK (state IN ('queued', 'running', 'done', 'failed', 'cancelled')),
    stage    text NOT NULL DEFAULT '',
    done     integer NOT NULL DEFAULT 0,
    total    integer NOT NULL DEFAULT 0,
    reason   text NOT NULL DEFAULT '',
    created  timestamptz NOT NULL DEFAULT now(),
    queued   timestamptz NOT NULL DEFAULT now(),
    started  timestamptz,
    ended    timestamptz,
    host     text,
    result   jsonb
);
CREATE INDEX import_job_queue ON import_job (queued, id) WHERE state = 'queued';
CREATE INDEX import_job_document ON import_job (document, created);
