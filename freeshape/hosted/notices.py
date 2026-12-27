"""Overwrite notices (I3.4, ADR 0019): tell a person when someone who had not seen their value replaced it.

Every set_param is applied: the last writer wins. After an edit commits, the server calls `overwritten` with the
edit's base revision (the edited tab's revision the sender last saw) and the tab's revision after the edit. It
stamps that revision on what the Microversion set (HostedSession.pending_sets) and returns one notice for each key
whose replaced value another person set in a Microversion the sender had not seen: one whose revision is above the
base. The server sends each to that person's sockets on the session:

    {"type": "overwritten", document, workspace, tab, feature, key, by: {person, name}, value, was}

`key` is the set_param key as a str, or a list for a nested key; `value` is the new value, `was` the replaced one.
An edit with no base is taken as made on the current state: no notice. Nor is there one when a person replaces
their own value, or when the replaced value has no person or no revision.
"""
from __future__ import annotations


def overwritten(session, base, revision, by):
    """[(person id, message without document and workspace)] for the latest commit of `session` (a HostedSession),
    made by `by` (a people.Person, or None) on base revision `base` (int or None) and leaving the tab at `revision`.
    Takes the session's pending_sets, so a second call for the same commit returns []."""
    pending, session.pending_sets = session.pending_sets, []
    for _, new, _ in pending:
        new.revision = revision
    if base is None or by is None:
        return []
    out = []
    for (tab, feature, path), new, old in pending:
        if old is None or old.person is None or old.person == new.person:
            continue
        if old.revision is None or old.revision <= base:
            continue
        out.append((old.person, {"type": "overwritten", "tab": tab, "feature": feature,
                                 "key": path[0] if len(path) == 1 else list(path),
                                 "by": {"person": str(by.id), "name": by.name},
                                 "value": new.value, "was": old.value}))
    return out
