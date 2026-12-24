"""dialog_edits (I3.3): the single-value edits a hosted dialog accept sends in place of replace_feature.

`dialog_edits(fid, before, after)` compares a feature as it was when its dialog opened (`before`) with the accepted
one (`after`) and returns the edits that turn one into the other, in an order a Microversion records:

  * one `set_param` per changed leaf of `params`, its `key` the params key (a str) or, for a nested value, the list
    of keys down to it. A value that is not a dict (a list, a number, a string) is one leaf; two dicts are compared
    key by key. A key the dialog added is a leaf too; its parent must exist in `before`.
  * `rename_feature` when `name` changed, `set_suppressed` when `suppressed` changed (a missing flag is False).

Only what the person changed is sent, so a key another client changed while the dialog was open stays as it is.
It returns None when the change cannot be said with those edits: a changed `type`, a changed `id`, any other
top-level key that changed, a params key the dialog removed, or a new nested key under a parent that was not a dict.
The caller then falls back to replace_feature. [] means nothing changed.
"""
from __future__ import annotations

_HANDLED = ("id", "type", "name", "suppressed", "params")
_MISSING = object()


def dialog_edits(fid, before, after):
    """The edits turning feature `before` into feature `after` (both dicts of one feature `fid`), or None."""
    if not isinstance(before, dict) or not isinstance(after, dict):
        return None
    for k in set(before) | set(after):
        if k not in _HANDLED and before.get(k, _MISSING) != after.get(k, _MISSING):
            return None
    if before.get("id", fid) != after.get("id", fid) or before.get("type") != after.get("type"):
        return None
    b_params, a_params = before.get("params", {}), after.get("params", {})
    if not isinstance(b_params, dict) or not isinstance(a_params, dict):
        return None
    leaves = []
    if not _walk(b_params, a_params, [], leaves):
        return None
    edits = [{"op": "set_param", "feature": fid, "key": path[0] if len(path) == 1 else path, "value": value}
             for path, value in leaves]
    if before.get("name") != after.get("name"):
        edits.append({"op": "rename_feature", "feature": fid, "name": after.get("name")})
    if bool(before.get("suppressed")) != bool(after.get("suppressed")):
        edits.append({"op": "set_suppressed", "feature": fid, "value": bool(after.get("suppressed"))})
    return edits


def _walk(before, after, path, out):
    """Append (path, value) of each changed leaf to `out`; False when a change cannot be a set_param."""
    for key in before:
        if key not in after:
            return False                                    # set_param cannot remove a key
    for key, value in after.items():
        old = before.get(key, _MISSING)
        if old is _MISSING:
            out.append(([*path, key], value))
        elif isinstance(old, dict) and isinstance(value, dict):
            if not _walk(old, value, [*path, key], out):
                return False
        elif old != value or type(old) is not type(value):
            out.append(([*path, key], value))
    return True


def opened_feature(dialog):
    """What an untouched `dialog` would accept: its feature as the accept builds it (`dialog.result()`), its params
    run through the same fields-to-params step an edit of any field runs, so a key that step always writes (an empty
    `scope`) is in the baseline and a later accept does not report it as a change."""
    import copy

    from .. import dialog_schema as DSC
    clone = copy.copy(dialog)                            # result() reads self.feature, self.params, self.type only
    clone.params = copy.deepcopy(dialog.params)
    clone.feature = {**dialog.feature, "params": clone.params}
    try:
        DSC.fields_to_params(dialog.type, dialog._field_dict(), clone.params)
    except Exception:                                    # noqa: BLE001  (a type with no such step: keep the plain copy)
        pass
    return copy.deepcopy(clone.result())
