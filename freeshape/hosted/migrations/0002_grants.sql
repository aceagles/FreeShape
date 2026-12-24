-- Hosted store, schema version 2 (I2.3): teams and the grants that share a Document.
-- The Document's owner is document.owner (0001); admins are emails in the hosted config, not rows.
-- "grant" is a reserved word in SQL, so the table name is always quoted.

CREATE TABLE team (
    id      uuid PRIMARY KEY,
    name    text NOT NULL,
    created timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE team_member (
    team   uuid NOT NULL REFERENCES team (id),
    person uuid NOT NULL REFERENCES person (id),
    PRIMARY KEY (team, person)
);
CREATE INDEX team_member_person ON team_member (person);

-- principal is a person id or a team id, as principal_kind says; it has no foreign key for that reason.
CREATE TABLE "grant" (
    document       uuid NOT NULL REFERENCES document (id),
    principal_kind text NOT NULL CHECK (principal_kind IN ('person', 'team')),
    principal      uuid NOT NULL,
    role           text NOT NULL CHECK (role IN ('view', 'edit')),
    granted_by     uuid NOT NULL REFERENCES person (id),
    created        timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (document, principal_kind, principal)
);
CREATE INDEX grant_principal ON "grant" (principal_kind, principal);
