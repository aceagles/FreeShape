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
        """[{"id", "name", "modified", "role"}] of the live Documents `person` may view, by name; `modified` in epoch
        seconds. An admin sees every Document."""
        if person is None:
            return []
        admin = is_admin(person.email, self.admins)
        with self._connect() as conn:
            rows = conn.execute(
                f"SELECT * FROM (SELECT d.id, d.name, EXTRACT(EPOCH FROM d.modified), d.owner = %(p)s AS mine, "
                f"{_GRANT_LEVEL} AS level FROM document d WHERE d.deleted IS NULL) AS x "
                "WHERE %(admin)s OR x.mine OR x.level IS NOT NULL ORDER BY x.name, x.id",
                {"p": person.id, "admin": admin}).fetchall()
        return [{"id": str(i), "name": n, "modified": float(m), "role": _role(mine, level, admin)}
                for i, n, m, mine, level in rows]
