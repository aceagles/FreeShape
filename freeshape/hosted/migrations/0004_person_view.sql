-- Hosted store, schema version 4 (I5.5): what one person sees of a tab, apart from the shared model. The eye of a
-- part, the eye of a sketch / plane / axis, and the open or closed state of a folder are a person's own view
-- setting: they make no Microversion and reach nobody else. Each jsonb column is an object {id: bool} that is laid
-- over the shared value as the tab's outputs are sent (hidden_*: true hides, false shows; folders_open: true opens).
-- An id absent from a column leaves the shared value as it is. `workspace` is the Workspace name, as in the session
-- key. `rollback` is the person's own rollback bar (I5.7): null means the shared one.

CREATE TABLE person_view (
    person        uuid NOT NULL REFERENCES person (id),
    document      uuid NOT NULL REFERENCES document (id),
    workspace     text NOT NULL,
    tab           text NOT NULL,
    hidden_parts    jsonb NOT NULL DEFAULT '{}'::jsonb,
    hidden_features jsonb NOT NULL DEFAULT '{}'::jsonb,
    folders_open    jsonb NOT NULL DEFAULT '{}'::jsonb,
    rollback      integer,
    PRIMARY KEY (person, document, workspace, tab)
);
