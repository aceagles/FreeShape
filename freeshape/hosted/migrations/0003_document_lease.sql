-- Hosted store, schema version 3 (I7.1): the placement lease. One serve host at a time holds an open
-- (Document, Workspace); it renews the lease while the session is open and deletes it on close. A lease whose
-- `expires` has passed (its host died or stopped renewing) may be taken by any host. `workspace` is the
-- Workspace name, as in the session key; times are the database's, so hosts with skewed clocks agree.

CREATE TABLE document_lease (
    document  uuid NOT NULL REFERENCES document (id),
    workspace text NOT NULL,
    host      text NOT NULL,
    expires   timestamptz NOT NULL,
    PRIMARY KEY (document, workspace)
);
