"""Reading files saved by upstream FreeShape (richiewillmott/FreeShape, 2.1 and later) into this fork's model.

Both projects call their Part Studio format "version 2", but they mean different things: this fork's version 2
gives parts ids "<feature id>/<n>" ("F4/1"), upstream's gives them "<feature id>:p<n>" ("F4:p1"). Both count n
over the feature's own parts, and both name the extra pieces of a split body "<id>.<i>", so one id maps to the
other one to one. The version number cannot tell the two apart, so a file is recognised by its shape instead:

* upstream's Part Studio writer always saves "versions" and "version_blobs" (its in-file version history), which
  this fork never writes (Versions are git tags of the Document, ADR 0001). "plugin_copies" and "derived_copies"
  are not enough on their own: upstream 2.0 files, which are version 1, carry them too, and so do upstream's
  scripts (script.py);
* or it is at upstream's format number (2, which a script still stamps, and no file this fork saves has had since
  its version 3) and names a part "F4:p1", an id this fork never makes;
* or it is at that number and holds a "mate_connector" feature with upstream's fields ("on").

The last two count only at upstream's number because this fork keeps an adopted connector in upstream's form
(features.adopt_upstream_connector) and makes connectors of that form itself: a file this fork saved (version 3 or
later) holding one is the fork's, and adopting it again would send it back through the chain from version 2.

`adopt_document` turns such a file into this fork's version 2 shape, so the ordinary migrations chain
(migrations.py, the steps registered in document.py) takes it from there. Upstream's version 1 files are the
format both projects shared before they parted (355fc85) and need nothing here.

Two things inside the file change with the ids:

* a face or edge reference that carries upstream's name (its "name" has no ";", the separator every name of
  this fork's element map holds, naming.PREFIX) loses that name and becomes a legacy reference, found by
  position (docs/reference/element-naming.md, section 6) -- the two naming grammars share the key "name";
* a "mate_connector" feature saved with upstream's fields (it has "on" where this fork has "ref") is converted
  by features.adopt_upstream_connector.

`part_id` is the same id rewrite for a single id, for Assemblies, Drawings and links that name a part of an
upstream Part Studio.
"""
from __future__ import annotations

import re

# an upstream part id: feature id, ":p", the part's number in that feature, and ".i" for the pieces of a split body
_UPSTREAM_PART_ID = re.compile(r"^([A-Za-z_]+\d+):p(\d+)((?:\.\d+)*)$")

# keys upstream's Part Studio writer always saves (since before the two parted) and this fork's never does
UPSTREAM_ONLY_KEYS = ("versions", "version_blobs")

# the fork's document version an adopted upstream file is handed on at: part ids already per feature, imports
# still inline (the 2 -> 3 step moves them to blobs), upstream feature types as upstream saved them
ADOPTED_VERSION = 2

# upstream's own number for its Part Studio format (document.FILE_VERSION): the only version at which a part id
# or a connector in upstream's form says whose file it is
UPSTREAM_VERSION = 2

_NAME_SEP = ";"     # naming.PREFIX: every name this fork's element map makes holds it; upstream's never do


def part_id(pid):
    """An upstream part id ("F4:p1", "F4:p1.2") as this fork writes it ("F4/1", "F4/1.2"); anything else as it is."""
    if not isinstance(pid, str):
        return pid
    m = _UPSTREAM_PART_ID.match(pid)
    return f"{m.group(1)}/{m.group(2)}{m.group(3)}" if m else pid


def is_upstream_part_id(pid) -> bool:
    return isinstance(pid, str) and _UPSTREAM_PART_ID.match(pid) is not None


def _has_upstream_ids(x) -> bool:
    if isinstance(x, str):
        return is_upstream_part_id(x)
    if isinstance(x, dict):
        return any(is_upstream_part_id(k) or _has_upstream_ids(v) for k, v in x.items())
    if isinstance(x, list):
        return any(_has_upstream_ids(v) for v in x)
    return False


def rewrite_part_ids(x):
    """`x` with every upstream part id in it (a dict key or a string value, at any depth) rewritten; a new object."""
    if isinstance(x, str):
        return part_id(x)
    if isinstance(x, dict):
        return {part_id(k): rewrite_part_ids(v) for k, v in x.items()}
    if isinstance(x, list):
        return [rewrite_part_ids(v) for v in x]
    return x


def _is_ref(x) -> bool:
    return isinstance(x, dict) and "part" in x and "kind" in x and isinstance(x.get("name"), str)


def strip_upstream_names(x):
    """`x` with upstream's face / edge names taken off its references (they become legacy references); in place."""
    if isinstance(x, dict):
        if _is_ref(x) and _NAME_SEP not in x["name"]:
            del x["name"]
        for v in x.values():
            strip_upstream_names(v)
    elif isinstance(x, list):
        for v in x:
            strip_upstream_names(v)
    return x


def _upstream_connector(f) -> bool:
    return isinstance(f, dict) and f.get("type") == "mate_connector" and isinstance(f.get("params"), dict) \
        and "on" in f["params"]


def is_upstream_document(data) -> bool:
    """Was this Part Studio file dict saved by upstream FreeShape after the two parted (its version 2 or later)?
    Upstream's version 1 is the format both shared, read by the ordinary chain: never this."""
    if not isinstance(data, dict):
        return False
    try:
        version = int(data.get("version", 1) or 1)
    except (TypeError, ValueError):
        return False                        # not a version at all: the ordinary loader says so
    if version < 2:
        return False
    if all(k in data for k in UPSTREAM_ONLY_KEYS):
        return True
    if version != UPSTREAM_VERSION:
        return False                        # a file this fork saved: its "on" connectors are its own
    feats = data.get("features")
    if isinstance(feats, list) and any(_upstream_connector(f) for f in feats):
        return True
    return _has_upstream_ids({k: data.get(k) for k in ("features", "overrides", "hidden", "part_aliases")})


def adopt_document(data):
    """An upstream Part Studio file dict in this fork's version 2 shape (see the module docstring); any other
    file dict unchanged. Upstream's own keys that this fork reads (folders, configs, plugin_copies, plane_sizes,
    named_views, units, simulation) are kept; "derived_copies", "versions" and "version_blobs" are left for
    from_data to ignore, as before."""
    if not is_upstream_document(data):
        return data
    out = dict(data)
    for key in ("features", "overrides", "hidden", "simulation", "plugin_copies", "derived_copies"):
        if key in out:
            out[key] = rewrite_part_ids(out[key])
    # upstream's own table of pre-2.1 ids ("F4:2") -> the id the part has now: now this fork's id
    aliases = out.get("part_aliases")
    if isinstance(aliases, dict):
        out["part_aliases"] = {k: part_id(v) for k, v in aliases.items()}
    feats = out.get("features")
    if isinstance(feats, list):
        strip_upstream_names(feats)
        if isinstance(out.get("simulation"), dict):
            strip_upstream_names(out["simulation"])
        for f in feats:
            # upstream says Add or New for a surface with `surface_op`, and a surface saved before it had that key
            # is New whatever its `op`; here a surface without the key goes by `op` (features._fork_curves)
            p = f.get("params") if isinstance(f, dict) else None
            if (isinstance(p, dict) and f.get("type") in ("extrude", "revolve", "sweep")
                    and p.get("creation") == "surface" and "surface_op" not in p):
                p["surface_op"] = "new"
        connectors = [f for f in feats if _upstream_connector(f)]
        if connectors:
            from .features import adopt_upstream_connector
            for f in connectors:
                f["params"] = adopt_upstream_connector(f["params"])
    out["version"] = ADOPTED_VERSION
    return out


def adopt_ids(data):
    """An Assembly or Drawing file dict with every upstream part id in it rewritten (and upstream reference names
    stripped when there were any): files of those kinds carry no other upstream-only shape. Unchanged otherwise."""
    if not _has_upstream_ids(data):
        return data
    return strip_upstream_names(rewrite_part_ids(data))
