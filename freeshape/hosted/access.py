"""Who may do what to a hosted Document (I2.3, US-05/06/07/27): one `check` for every Document route and message.

A person's role on a Document is the highest of:

* "owner": `document.owner`, the person who created it;
* "admin": their email is in the hosted config's `admins`;
* "edit" or "view": a row of `"grant"` naming them (principal_kind 'person') or a team they are a member of
  (principal_kind 'team', through `team_member`).

The owner and admins may do every action; an edit grant gives view and edit; a view grant gives view. `check` raises
`NotFound` (answered 404) when the person may not view the Document, so its existence is not revealed, and
`Forbidden` (403) when they may view it but not do the action. A deleted Document, or an id that is not a UUID, is
`NotFound` for everyone.

The table is called "grant", a reserved word in SQL: every query quotes it.

I2.4 adds the sharing and team calls below `Access`: `shares` / `set_shares` read and replace a Document's grants, and
`list_teams`, `create_team`, `set_team_members` and `delete_team` manage teams. Sharing with an email nobody has used
yet makes its `person` row (the email in lower case, the name its local part), so the grant holds when that person
first signs in; `people.upsert` finds the same row by email.
"""
from __future__ import annotations

import uuid

from .people import is_admin

ACTIONS = ("view", "edit", "share", "delete")
ALLOWED = {"owner": frozenset(ACTIONS), "admin": frozenset(ACTIONS),
           "edit": frozenset(("view", "edit")), "view": frozenset(("view",))}


class Denied(Exception):
    """The person may not do the action; `status` is the HTTP answer."""
    status = 404


class NotFound(Denied):
    """No view: answered as if the Document did not exist."""
    status = 404

    def __init__(self):
        super().__init__("not found")


class Invalid(Denied):
    """The request names something that cannot be done (a bad grant, an unknown team): answered 400."""
    status = 400


class Conflict(Denied):
    """The request clashes with what is stored (a team name in use): answered 409."""
    status = 409


class Forbidden(Denied):
    """View, but not the action."""
    status = 403

    def __init__(self, action, role):
        super().__init__(f"you may not {action} this Document (your role is {role})")
        self.action, self.role = action, role


# The best grant of person %(p)s on document d: 2 for edit, 1 for view, NULL for none.
_GRANT_LEVEL = """(SELECT max(CASE g.role WHEN 'edit' THEN 2 ELSE 1 END) FROM "grant" g
    WHERE g.document = d.id
      AND ((g.principal_kind = 'person' AND g.principal = %(p)s)
           OR (g.principal_kind = 'team'
               AND g.principal IN (SELECT tm.team FROM team_member tm WHERE tm.person = %(p)s))))"""


def _role(owner, level, admin):
    if owner:
        return "owner"
    if admin:
        return "admin"
    return {2: "edit", 1: "view"}.get(level)


class Access:
    """`check` and `list_documents` on the hosted database. `connect` returns a new psycopg connection; `admins` are
    the config's admin emails (lower case)."""

    def __init__(self, connect, admins=()):
        self._connect = connect
        self.admins = frozenset(admins)

    def role(self, person, document_id):
        """The role of `person` (people.Person) on Document `document_id` (text): "owner", "admin", "edit", "view",
        or None when they may not view it or there is no such live Document."""
        if person is None:
            return None
        try:
            key = uuid.UUID(document_id)
        except (ValueError, AttributeError, TypeError):
            return None
        with self._connect() as conn:
            row = conn.execute(f"SELECT d.owner = %(p)s, {_GRANT_LEVEL} FROM document d "
                               "WHERE d.id = %(d)s AND d.deleted IS NULL", {"p": person.id, "d": key}).fetchone()
        if row is None:
            return None
        return _role(row[0], row[1], is_admin(person.email, self.admins))

    def check(self, person, action, document_id):
        """The role of `person` on `document_id` when it allows `action`; raises NotFound without view, Forbidden
        with view but not `action`. An unknown action is a ValueError (a programming error, never allowed)."""
        if action not in ACTIONS:
            raise ValueError(f"unknown action {action!r}")
        role = self.role(person, document_id)
        if role is None:
            raise NotFound()
        if action not in ALLOWED[role]:
            raise Forbidden(action, role)
        return role

    def list_documents(self, person):
        """[{"id", "name", "modified", "role", "owner": {"name", "email"}}] of the live Documents `person` may view, by
        name; `modified` in epoch seconds. An admin sees every Document."""
        if person is None:
            return []
        admin = is_admin(person.email, self.admins)
        with self._connect() as conn:
            rows = conn.execute(
                f"SELECT * FROM (SELECT d.id, d.name, EXTRACT(EPOCH FROM d.modified), d.owner = %(p)s AS mine, "
                f"{_GRANT_LEVEL} AS level, o.name AS owner_name, o.email AS owner_email FROM document d JOIN person o ON o.id = d.owner "
                "WHERE d.deleted IS NULL) AS x "
                "WHERE %(admin)s OR x.mine OR x.level IS NOT NULL ORDER BY x.name, x.id",
                {"p": person.id, "admin": admin}).fetchall()
        return [{"id": str(i), "name": n, "modified": float(m), "role": _role(mine, level, admin),
                 "owner": {"name": on, "email": oe}}
                for i, n, m, mine, level, on, oe in rows]


# --------------------------------------------------------------------------- sharing and teams (I2.4)

MAX_GRANTS = 200
MAX_TEAM_MEMBERS = 500
MAX_TEAM_NAME = 100
_GRANT_KEYS = {"person": frozenset(("kind", "role", "email")), "team": frozenset(("kind", "role", "id"))}


def _email(value, what):
    """`value` as a lower-case email address, or Invalid."""
    from .identity import IdentityError, _email as check
    try:
        return check(value).lower()
    except IdentityError:
        raise Invalid(f"{what}: not an email address") from None


def _person_id(conn, email):
    """The id of the person with `email` (any case), made when there is none."""
    row = conn.execute("SELECT id FROM person WHERE lower(email) = %s", (email,)).fetchone()
    if row is not None:
        return row[0]
    return conn.execute("INSERT INTO person (id, email, name) VALUES (%s, %s, %s) ON CONFLICT (email) "
                        "DO UPDATE SET email = EXCLUDED.email RETURNING id",
                        (uuid.uuid4(), email, email.rpartition("@")[0])).fetchone()[0]


def _team_key(value):
    try:
        return uuid.UUID(value) if isinstance(value, str) else None
    except ValueError:
        return None


def parse_grants(body):
    """The validated list of {"kind", "role", "email"|"id"} of a PUT /shares body {"grants": [...]}, or Invalid. A
    person is named by "email", a team by "id"; any other key, kind or role is refused."""
    if not isinstance(body, dict) or set(body) != {"grants"} or not isinstance(body["grants"], list):
        raise Invalid('the body is {"grants": [{"kind", "role", "email" or "id"}, ...]}')
    if len(body["grants"]) > MAX_GRANTS:
        raise Invalid(f"at most {MAX_GRANTS} grants")
    out, seen = [], set()
    for i, g in enumerate(body["grants"]):
        what = f"grants[{i}]"
        if not isinstance(g, dict) or g.get("kind") not in _GRANT_KEYS:
            raise Invalid(f"{what}: kind is 'person' or 'team'")
        if set(g) != _GRANT_KEYS[g["kind"]]:
            raise Invalid(f"{what}: a {g['kind']} grant has exactly " + ", ".join(sorted(_GRANT_KEYS[g["kind"]])))
        if g["role"] not in ("view", "edit"):
            raise Invalid(f"{what}: role is 'view' or 'edit'")
        if g["kind"] == "person":
            who = _email(g["email"], what)
        else:
            who = _team_key(g["id"])
            if who is None:
                raise Invalid(f"{what}: id is a team id")
        if (g["kind"], who) in seen:
            raise Invalid(f"{what}: the same {g['kind']} twice")
        seen.add((g["kind"], who))
        out.append({"kind": g["kind"], "role": g["role"], "who": who})
    return out


def _shares(conn, key):
    owner = conn.execute("SELECT p.id, p.name, p.email FROM document d JOIN person p ON p.id = d.owner "
                         "WHERE d.id = %s AND d.deleted IS NULL", (key,)).fetchone()
    if owner is None:
        raise NotFound()
    rows = conn.execute(
        'SELECT g.principal_kind, g.principal, g.role, coalesce(p.name, t.name), p.email FROM "grant" g '
        "LEFT JOIN person p ON g.principal_kind = 'person' AND p.id = g.principal "
        "LEFT JOIN team t ON g.principal_kind = 'team' AND t.id = g.principal "
        "WHERE g.document = %s ORDER BY g.principal_kind, lower(coalesce(p.name, t.name)), g.principal", (key,)).fetchall()
    return {"owner": {"id": str(owner[0]), "name": owner[1], "email": owner[2]},
            "grants": [{"kind": k, "id": str(i), "name": n, "email": e, "role": r} for k, i, r, n, e in rows]}


def shares(connect, document_id):
    """{"owner": {id, name, email}, "grants": [{kind, id, name, email, role}]} of a Document; NotFound when there is
    no live one. A team grant has `email` None."""
    try:
        key = uuid.UUID(document_id)
    except (ValueError, AttributeError, TypeError):
        raise NotFound() from None
    with connect() as conn:
        return _shares(conn, key)


def set_shares(connect, actor, document_id, body):
    """Replace the grants of a Document with those of `body` ({"grants": [...]}, see `parse_grants`), in one
    transaction; `actor` (a Person) is `granted_by` of the new ones. Returns `shares`. The owner is never granted:
    their email is Invalid. An unknown email makes a person; an unknown team id is Invalid."""
    grants = parse_grants(body)
    try:
        key = uuid.UUID(document_id)
    except (ValueError, AttributeError, TypeError):
        raise NotFound() from None
    with connect() as conn:
        owner = conn.execute("SELECT d.owner, p.email FROM document d JOIN person p ON p.id = d.owner "
                             "WHERE d.id = %s AND d.deleted IS NULL FOR UPDATE OF d", (key,)).fetchone()
        if owner is None:
            raise NotFound()
        keep = []
        for g in grants:
            if g["kind"] == "person":
                who = _person_id(conn, g["who"])
                if who == owner[0]:
                    raise Invalid("the owner cannot be granted: they own the Document")
            else:
                who = g["who"]
                if conn.execute("SELECT 1 FROM team WHERE id = %s", (who,)).fetchone() is None:
                    raise Invalid(f"no team {who}")
            keep.append((g["kind"], who))
            conn.execute('INSERT INTO "grant" (document, principal_kind, principal, role, granted_by) '
                         "VALUES (%s, %s, %s, %s, %s) ON CONFLICT (document, principal_kind, principal) "
                         "DO UPDATE SET role = EXCLUDED.role", (key, g["kind"], who, g["role"], actor.id))
        conn.execute('DELETE FROM "grant" WHERE document = %s AND NOT ((principal_kind, principal) IN '
                     "(SELECT * FROM unnest(%s::text[], %s::uuid[])))",
                     (key, [k for k, _ in keep], [w for _, w in keep]))
        out = _shares(conn, key)
        conn.commit()
    return out


def _team(conn, key):
    row = conn.execute("SELECT id, name FROM team WHERE id = %s", (key,)).fetchone()
    if row is None:
        raise NotFound()
    members = conn.execute("SELECT p.id, p.name, p.email FROM team_member m JOIN person p ON p.id = m.person "
                           "WHERE m.team = %s ORDER BY lower(p.email)", (key,)).fetchall()
    return {"id": str(row[0]), "name": row[1],
            "members": [{"id": str(i), "name": n, "email": e} for i, n, e in members]}


def _team_id(value):
    key = _team_key(value)
    if key is None:
        raise NotFound()
    return key


def list_teams(connect):
    """[{"id", "name", "members": [{id, name, email}]}] of every team, by name."""
    with connect() as conn:
        ids = [r[0] for r in conn.execute("SELECT id FROM team ORDER BY lower(name), id").fetchall()]
        return [_team(conn, i) for i in ids]


def create_team(connect, name):
    """A new empty team called `name` (1..100 characters, no control characters; unique ignoring case); its dict."""
    if not isinstance(name, str) or not name.strip() or len(name.strip()) > MAX_TEAM_NAME \
            or any(ord(c) < 32 or ord(c) == 127 for c in name):
        raise Invalid(f"name: 1..{MAX_TEAM_NAME} characters")
    name = name.strip()
    with connect() as conn:
        conn.execute("LOCK TABLE team IN SHARE ROW EXCLUSIVE MODE")
        if conn.execute("SELECT 1 FROM team WHERE lower(name) = %s", (name.lower(),)).fetchone() is not None:
            raise Conflict("a team with that name exists")
        key = uuid.uuid4()
        conn.execute("INSERT INTO team (id, name) VALUES (%s, %s)", (key, name))
        out = _team(conn, key)
        conn.commit()
    return out


def set_team_members(connect, team_id, body):
    """Make the people with the emails of `body` ({"emails": [...]}) the team's members, no more and no fewer; an
    unknown email makes a person. Returns the team's dict; NotFound for an unknown team."""
    if not isinstance(body, dict) or set(body) != {"emails"} or not isinstance(body["emails"], list):
        raise Invalid('the body is {"emails": [...]}')
    if len(body["emails"]) > MAX_TEAM_MEMBERS:
        raise Invalid(f"at most {MAX_TEAM_MEMBERS} members")
    emails = sorted({_email(e, f"emails[{i}]") for i, e in enumerate(body["emails"])})
    key = _team_id(team_id)
    with connect() as conn:
        if conn.execute("SELECT 1 FROM team WHERE id = %s FOR UPDATE", (key,)).fetchone() is None:
            raise NotFound()
        people = [_person_id(conn, e) for e in emails]
        conn.execute("DELETE FROM team_member WHERE team = %s AND person <> ALL(%s::uuid[])", (key, people))
        for who in people:
            conn.execute("INSERT INTO team_member (team, person) VALUES (%s, %s) ON CONFLICT DO NOTHING", (key, who))
        out = _team(conn, key)
        conn.commit()
    return out


def delete_team(connect, team_id):
    """Delete the team, its memberships and every grant to it; NotFound for an unknown team."""
    key = _team_id(team_id)
    with connect() as conn:
        if conn.execute("SELECT 1 FROM team WHERE id = %s FOR UPDATE", (key,)).fetchone() is None:
            raise NotFound()
        conn.execute('DELETE FROM "grant" WHERE principal_kind = \'team\' AND principal = %s', (key,))
        conn.execute("DELETE FROM team_member WHERE team = %s", (key,))
        conn.execute("DELETE FROM team WHERE id = %s", (key,))
        conn.commit()
