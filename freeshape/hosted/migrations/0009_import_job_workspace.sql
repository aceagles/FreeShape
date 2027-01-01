-- Hosted store, schema version 9 (hosted-versions I2.2): the Workspace an Import job lands in, the one it was
-- started in. NULL (a job queued before this) means main.

ALTER TABLE import_job ADD COLUMN workspace uuid REFERENCES workspace (id) ON DELETE CASCADE;
