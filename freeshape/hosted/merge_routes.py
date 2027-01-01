"""The merge routes (I3.3): POST /documents/<id>/merge/preview and POST /documents/<id>/merge.

merge_apply plans and replays; this reads the body and shapes the reply. A preview carries the rows a dialog draws,
not the rest of the plan: the tab data and ops a replay needs stay on the server, and the apply plans again. A row's
values (a change's "value", a clash's "base", "target" and "source") are cut down to what can be put in words (`_short`).

serve checks `view` (preview) or `edit` (merge) on the Document first.
"""
from __future__ import annotations

from . import merge_apply as MA
from .access import Denied, Invalid

MAX_TEXT = 200                      # characters of a text value in a row


async def handle(server, route, document, body, person, client=None):
    """(status, reply) of `route` ("merge/preview" or "merge") on Document `document`, asked by person id `person`."""
    try:
        if route == "merge/preview":
            return 200, _preview(await MA.preview(server, document, *_read(body, "source", "target")))
        source, target, expected = _read(body, "source", "target", "plan")
        report = await MA.merge(server, document, source, target, expected, person, client)
        return 200, {"microversion": report["microversion"], "applied": report["applied"],
                     "clashes": _clashes(report), "skipped": report["skipped"], "failed": report["failed"]}
    except MA.Claimed as e:
        return 409, {"error": "claimed", "holders": e.holders}
    except Denied as e:                                      # MA.Stale is a 409 "stale"
        return e.status, {"error": str(e)}


def _read(body, *keys):
    """The values of `keys`, which `body` holds and nothing else, each a non-empty text; `source` and `target` are
    Workspace names."""
    from ..serve import _WORKSPACE
    if set(body) != set(keys) or not all(isinstance(body[k], str) and body[k] for k in keys):
        raise Invalid("body must be {" + ", ".join(keys) + "}, each a text")
    for k in ("source", "target"):
        if _WORKSPACE.fullmatch(body[k]) is None:
            raise Invalid(f"{k}: not a Workspace name")
    return [body[k] for k in keys]


def _preview(got):
    plan = got["plan"]
    return {"base": plan["base"], "up_to_date": plan["up_to_date"],
            "changes": [{**c, "value": _short(c["value"])} for c in plan["changes"]],
            "clashes": _clashes(plan), "skips": plan["skips"], "rekeyed": plan["rekeyed"],
            "claimed": got["claimed"], "plan": plan["hash"]}


def _clashes(of):
    return [{**c, **{k: _short(c[k]) for k in ("base", "target", "source")}} for c in of["clashes"]]


def _short(v):
    """A stand-in for a plan value that reads the same in the client's showValue (web/src/versions/mergeText.ts): None
    stays None ("not there") and nothing else becomes None. A list keeps its length (and its numbers when it is short,
    a colour). A feature or item keeps its plain settings, or its number of sketch curves or configurations."""
    if isinstance(v, str):
        return v[:MAX_TEXT]
    if isinstance(v, list):
        return v if len(v) <= 4 and all(isinstance(x, (int, float)) for x in v) else [0] * len(v)
    if not isinstance(v, dict):
        return v
    if v.get("kind") == "std" and isinstance(v.get("name"), str):
        return {"kind": "std", "name": v["name"][:MAX_TEXT]}
    if isinstance(v.get("rows"), list):
        return {"rows": [0] * len(v["rows"])}
    params = v["params"] if isinstance(v.get("params"), dict) else v
    sketch = params.get("sketch")
    if isinstance(sketch, dict) and isinstance(sketch.get("entities"), dict):
        return {"params": {"sketch": {"entities": dict.fromkeys(sketch["entities"], 0)}}}
    return {"params": {k: _short(x) for k, x in params.items()
                       if not k.startswith("_") and isinstance(x, (bool, int, float, str))}}
