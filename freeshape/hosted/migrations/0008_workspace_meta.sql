-- Hosted store, schema version 8 (hosted-versions I2.1): Workspaces made and deleted over HTTP. `person` made the
-- Workspace and `from_microversion` is the state it was branched from; both are null for main and imported ones.
-- A delete only sets `deleted`: Versions and Microversions name the row and outlive it. Names are unique among the
-- live Workspaces, so a deleted one's name can be used again.

ALTER TABLE workspace ADD COLUMN person uuid REFERENCES person (id);
ALTER TABLE workspace ADD COLUMN from_microversion uuid;
ALTER TABLE workspace ADD COLUMN deleted timestamptz;
ALTER TABLE workspace DROP CONSTRAINT workspace_document_name_key;
CREATE UNIQUE INDEX workspace_live_name ON workspace (document, name) WHERE deleted IS NULL;
