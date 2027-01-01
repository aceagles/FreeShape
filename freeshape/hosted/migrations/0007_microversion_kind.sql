-- Hosted store, schema version 7 (history and restore): what sort of change each Microversion is. `edit` is one edit or
-- tab-list change, `merge` a merged Workspace (two parents), `restore` an earlier state written back, `import` a git
-- commit brought in by the importer. Rows the importer wrote before this are told apart by their op, which names a
-- commit and has no person.
ALTER TABLE microversion ADD COLUMN kind text NOT NULL DEFAULT 'edit'
    CHECK (kind IN ('edit', 'merge', 'restore', 'import'));

UPDATE microversion SET kind = 'import'
 WHERE person IS NULL AND ops -> 0 ->> 'op' = 'import' AND ops -> 0 ->> 'commit' IS NOT NULL;
