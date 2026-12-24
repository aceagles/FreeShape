-- Hosted store, schema version 1.

CREATE TABLE person (
    id      uuid PRIMARY KEY,
    email   text NOT NULL UNIQUE,
    name    text NOT NULL,
    created timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE document (
    id       uuid PRIMARY KEY,
    name     text NOT NULL,
    owner    uuid NOT NULL REFERENCES person (id),
    created  timestamptz NOT NULL DEFAULT now(),
    modified timestamptz NOT NULL DEFAULT now(),
    deleted  timestamptz
);

-- head is not a foreign key: workspace and microversion reference each other.
CREATE TABLE workspace (
    id       uuid PRIMARY KEY,
    document uuid NOT NULL REFERENCES document (id),
    name     text NOT NULL,
    head     uuid,
    created  timestamptz NOT NULL DEFAULT now(),
    UNIQUE (document, name)
);

-- tabs maps tab id to tab_content hash: the whole Document at this microversion.
CREATE TABLE microversion (
    id            uuid PRIMARY KEY,
    document      uuid NOT NULL REFERENCES document (id),
    workspace     uuid NOT NULL REFERENCES workspace (id),
    parents       uuid[] NOT NULL DEFAULT '{}',
    person        uuid REFERENCES person (id),
    created       timestamptz NOT NULL DEFAULT now(),
    ops           jsonb NOT NULL,
    inverse       jsonb,
    summary       text NOT NULL DEFAULT '',
    op_format     integer NOT NULL,
    tabs          jsonb NOT NULL,
    manifest_hash text NOT NULL
);
CREATE INDEX microversion_workspace ON microversion (workspace, created);

-- data is text, not jsonb: jsonb would reorder keys, and the bytes must round-trip.
CREATE TABLE tab_content (
    hash text PRIMARY KEY,
    data text NOT NULL
);

CREATE TABLE version (
    id           uuid PRIMARY KEY,
    document     uuid NOT NULL REFERENCES document (id),
    workspace    uuid NOT NULL REFERENCES workspace (id),
    name         text NOT NULL,
    note         text NOT NULL DEFAULT '',
    microversion uuid NOT NULL REFERENCES microversion (id),
    person       uuid REFERENCES person (id),
    created      timestamptz NOT NULL DEFAULT now(),
    UNIQUE (document, name)
);

CREATE TABLE sketch_draft (
    document  uuid NOT NULL REFERENCES document (id),
    workspace uuid NOT NULL REFERENCES workspace (id),
    tab       text NOT NULL,
    feature   text NOT NULL,
    person    uuid REFERENCES person (id),
    data      text NOT NULL,
    updated   timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (document, workspace, tab, feature)
);

-- Side data (area/key blobs of bytes) per workspace.
CREATE TABLE side_file (
    document  uuid NOT NULL REFERENCES document (id),
    workspace uuid NOT NULL REFERENCES workspace (id),
    area      text NOT NULL,
    key       text NOT NULL,
    data      bytea NOT NULL,
    PRIMARY KEY (document, workspace, area, key)
);

-- Which blobs a Document's tabs wrote: the input to blob garbage collection.
CREATE TABLE blob_ref (
    document uuid NOT NULL REFERENCES document (id),
    tab      text NOT NULL,
    key      text NOT NULL,
    PRIMARY KEY (document, tab, key)
);
