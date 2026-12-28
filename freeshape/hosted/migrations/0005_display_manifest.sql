-- Hosted store, schema version 5 (I3.3): the display manifest of a tab, kept with the Microversion it was built for.
-- `manifest_key` names the manifest bytes in the object store (the `display/` prefix, key = sha256 of the bytes).
-- Serve writes a row when it builds a tab's display for the Workspace's head, and deletes the Workspace's earlier
-- rows for that tab in the same transaction, unless `pinned` (display.pin: a Named Version keeps its display).

CREATE TABLE display_manifest (
    workspace    uuid NOT NULL REFERENCES workspace (id),
    tab          text NOT NULL,
    microversion uuid NOT NULL REFERENCES microversion (id),
    manifest_key text NOT NULL,
    pinned       boolean NOT NULL DEFAULT false,
    created      timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (workspace, tab, microversion)
);
CREATE INDEX display_manifest_microversion ON display_manifest (microversion);
