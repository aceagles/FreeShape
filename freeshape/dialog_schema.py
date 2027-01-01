"""The feature dialogs' schema, without Qt: SCHEMAS (the rows of each feature's dialog), the builders that make them
and the conversion between a feature's params and its selection fields. `freeshape.ui.dialogs` draws these rows with
Qt; the Browser client gets them from `describe`, as plain data. Moved out of the Qt module unchanged (I5.1).

Upstream v3.4's schema (connectors made inside a dialog, Transform types, second ends, curve and point patterns,
Measure value, Helix, Frames ...) was ported here in the v3.4 merge: its Qt pieces (_flip_look, _translated,
_SegmentRow) stay in ui/dialogs.py. Text shown to the user goes through i18n.tr, which needs Qt only when the
interface is in another language than English."""
from __future__ import annotations

import sys

import numpy as np

from types import SimpleNamespace
from typing import NamedTuple

from . import assembly as AS
from . import features as F
from . import kernel as K
from .i18n import N_, tr
from .picking import make_item
from .expr import fmt

OP_LABELS = [("new", "New"), ("add", "Add"), ("remove", "Remove"), ("intersect", "Intersect")]
SURFACE_OP_LABELS = OP_LABELS[:2]        # Remove and Intersect are not available for surfaces
CREATE_LABELS = [("solid", "Solid"), ("surface", "Surface")]
THIN_CREATE_LABELS = CREATE_LABELS + [("thin", "Thin")]            # Extrude, Revolve and Sweep

def _fork_thin_form(p):
    """A Thin body in the fork's form (Thickness 1 / 2, Mid plane, Flip wall) rather than upstream's (Thickness, Wall
    goes, Second thickness): the runner's own test (features._fork_thin). The dialog writes the fork's form; a file
    saved by upstream keeps its own rows."""
    return F._fork_thin(p)


def _fork_curves_form(p):
    """A Surface the fork's curve code builds (features._fork_curves): its operation is `op`; upstream's surfaces
    (region outlines, region edges) use `surface_op`."""
    return F._fork_curves(p)


def _thin_fields(what):
    """The Thin rows of Extrude, Revolve and Sweep, named as in Onshape. Thickness 2 and Flip wall go when Mid plane
    splits Thickness 1 half each side. An upstream-form Thin (no thickness1, mid_plane or flip_wall) shows upstream's
    rows instead: Thickness, Wall goes, and Thickness 2 for a wall on both sides."""
    thin = lambda p: p.get("creation") == "thin"
    mine = lambda p: thin(p) and _fork_thin_form(p)
    theirs = lambda p: thin(p) and not _fork_thin_form(p)
    return [
        _check("mid_plane", "Mid plane", visible=mine),
        _num("thickness1", "Thickness 1", minimum=0, visible=mine),
        _num("thickness", "Thickness", minimum=1e-6, visible=theirs),
        _choice("thin_side", "Wall goes", _thin_sides(), visible=theirs),
        _num("thickness2", "Thickness 2", minimum=0,
             visible=lambda p: (mine(p) and not p.get("mid_plane")) or (theirs(p) and p.get("thin_side") == "two")),
        _check("flip_wall", "Flip wall", visible=lambda p: mine(p) and not p.get("mid_plane")),
    ]


def _body_rows(what, profiles, curves):
    """Operation, Creation, the profiles and curves boxes and the Thin rows of Extrude, Revolve and Sweep: the fork's
    rows with upstream's Separate (one part per area) and, for an upstream-form surface, its own operation row."""
    surface = lambda p: p.get("creation") == "surface"
    solid = lambda p: p.get("creation", "solid") == "solid"
    return [
        {"t": "ops", "key": "op", "options": OP_LABELS, "visible": lambda p: not surface(p)},
        {"t": "ops", "key": "op", "options": SURFACE_OP_LABELS,
         "visible": lambda p: surface(p) and _fork_curves_form(p)},
        {**_segments("surface_op", SURFACE_OPS, "new"), "visible": lambda p: surface(p) and not _fork_curves_form(p)},
        {"t": "ops", "key": "creation", "options": THIN_CREATE_LABELS, "default": "solid"},
        _sel("profiles", profiles, {"region", "face"}, visible=lambda p: not surface(p)),
        _check("separate", "Separate: one part per area", visible=solid),
        _check("separate_colors", "Colour each part differently", visible=lambda p: solid(p) and p.get("separate")),
        _sel("curves", curves, {"path"}, visible=lambda p: p.get("creation") in ("surface", "thin")),
        *_thin_fields(what),
    ]


def _fill_item(e):
    """The selection item of one Fill edge: a model edge, or the chain of sketch curves a picked curve belongs to."""
    ref = e.get("ref") or {}
    return ("edge", ref["edge"]) if ref.get("kind") == "edge" else ("path", ref)


def _fill_edge(k, r, prev=None):
    """One Fill edge from a selection item; Position unless `prev` (the same edge before) says otherwise."""
    return {"ref": {"kind": "edge", "edge": r} if k == "edge" else r,
            "continuity": prev.get("continuity", "position") if prev else "position",
            "faces": list(prev.get("faces") or []) if prev else []}


def _split_item(tool):
    """The selection item a Split tool shows as: a surface tool is a part pick."""
    return ("part" if tool["kind"] == "surface" else tool["kind"], tool["ref"])


def _same(a, b):
    if a[0] != b[0]:
        return False
    ra, rb = a[1], b[1]
    if isinstance(ra, str) or isinstance(rb, str):
        return ra == rb
    if "c" in ra and "c" in rb:
        if "part" in ra and "part" in rb and ra["part"] != rb["part"]:
            return False                 # the same place on two parts that touch: two picks (#112)
        return np.linalg.norm(np.array(ra["c"]) - np.array(rb["c"])) < 1e-6 and ra.get("sketch") == rb.get("sketch")
    return ra == rb


# ---------------------------------------------------------------------- schemas

def _isnum(v):
    try:
        return abs(float(v)) > 1e-12
    except (TypeError, ValueError):
        return True if isinstance(v, str) and v.strip() else False


def _plane_info(p):
    """What the plane dialog says about the current selection."""
    items = F.plane_items(p)
    typ = F.plane_type(p)
    if typ is None:
        return "⚠ " + tr("That selection doesn't fit a plane type. Try a plane or face, an edge, or vertices.")
    name = F.PLANE_TYPE_NAMES.get(typ, typ)
    if (p.get("type") or "auto") == "auto":
        if not items:
            return tr("Select a plane or face, an edge, or vertices — the plane type is picked from what you select.")
        return tr("Type: {name}").format(name=tr(name))
    return ""


def _axis_info(p):
    """What the axis dialog says about the current selection."""
    items = F.axis_items(p)
    typ = F.axis_type(p)
    if not items:
        return tr("Select an edge, a round or flat face, two points or two planes. The axis type is picked from "
                  "what you select.")
    if typ is None:
        return "⚠ " + tr("That selection doesn't fit an axis type. Try an edge, a round or flat face, two points, "
                         "two planes, or a point and a face.")
    if (p.get("type") or "auto") == "auto":
        return tr("Type: {name}").format(name=tr(F.AXIS_TYPE_NAMES.get(typ, typ)))
    return ""


def _canvas_info(p):
    """The Canvas dialog's first row: the image's file name."""
    return str(p.get("filename") or "") or tr("No image: upload one first")


def _own(p):
    """Counterbore / countersink sizes come from the boxes (custom holes, or 'Own … size' ticked)."""
    return p.get("standard") in ("custom", "sketch") or bool(p.get("own_dims"))


def _nut(p):
    return p.get("nut", "none") in ("hex", "square")


def _nut_own(p):
    return p.get("standard") in ("custom", "sketch") or bool(p.get("nut_own"))


def _hole_info(p):
    if not p.get("sketch") and not p.get("points"):
        return ""                        # (the dialog's error line already says what to pick)
    if p.get("standard") == "sketch":
        t = tr("Each hole is the size of the circle you drew")
    else:
        try:
            d, cb, cs, label = F.hole_dims(p)
        except Exception:
            return ""
        t = tr("{size}: drill Ø{d}").format(size=tr(label), d=fmt(d))
        if cb:
            t += tr(", counterbore Ø{d} × {depth} deep").format(d=fmt(cb[0]), depth=fmt(cb[1]))
        if cs:
            t += tr(", countersink Ø{d} × {angle}°").format(
                d=fmt(cs), angle=fmt(float(p.get("countersink_angle", 90) or 90)))
    try:
        nut = F.nut_dims(p)
    except Exception:
        nut = None
    if nut:
        t += (tr("; hex nut pocket {w} across × {h}") if nut[0] == "hex" else
              tr("; square nut pocket {w} across × {h}")).format(w=fmt(nut[1]), h=fmt(nut[2]))
    return t


def _num(key, label, unit="mm", visible=None, minimum=None, signed=False, maximum=None):
    """signed: a negative value is allowed and means the other way (the runner flips); only zero is rejected.
    maximum: set only by a row that has an upper bound (a Canvas's opacity); the spec then carries a "max" key."""
    spec = {"t": "num", "key": key, "label": label, "unit": unit, "visible": visible, "min": minimum,
            "signed": signed}
    if maximum is not None:
        spec["max"] = maximum
    return spec


def _choice(key, label, options, visible=None):
    return {"t": "choice", "key": key, "label": label, "options": options, "visible": visible}


def _check(key, label, visible=None):
    return {"t": "check", "key": key, "label": label, "visible": visible}


def _flip(key, label, inline=None, visible=None):
    """An Onshape-style direction arrow button (instead of an "Opposite direction" tick box). inline: the key of
    the row it sits at the right of (the end type, the distance …); without one it gets a row of its own. The
    Browser client is told it is a tick box (`describe`)."""
    return {"t": "flip", "key": key, "label": label, "inline": inline, "visible": visible}


def _sel(key, label, want, multi=True, visible=None, number=False, tip=None):
    return {"t": "sel", "key": key, "label": label, "want": want, "multi": multi, "visible": visible,
            "number": number, "tip": tip}


def _sel_list(key, label, want, visible=None, tip=None):
    """A list field where one pick is one entry (GuideListField)."""
    return {**_sel(key, label, want, True, visible, False, tip), "list": True}


SCOPE_OPS = ("add", "remove", "intersect")
SCOPE_FEATURES = ("extrude", "revolve", "sweep", "loft")


SWEEP_CONTROLS = [("", "None"), ("keep", "Keep profile orientation"), ("lock", "Lock profile direction")]
# the Profile control choice: upstream's controls (kernel.SWEEP_CONTROLS, "none" for none) and the fork's Lock to a
# picked direction ("lock" + lock_dir); features.run_sweep takes either form
SWEEP_CHOICES = [("none", "Normal to the path"), ("keep", "Keep profile orientation"),
                 ("lock", "Lock to a picked direction"), ("lock_direction", "Lock to a world axis"),
                 ("lock_faces", "Lock to faces"), ("guide", "Follow a guide curve")]
LOFT_CONDITIONS = [("", "None"), ("normal", "Normal to profile"), ("tangent", "Tangent to profile")]
LOFT_END_CHOICES = LOFT_CONDITIONS + [("match_tangent", "Match tangent")]     # I7.5: with Adjacent faces


_LOFT_GUIDES_WHY = ("Guides, end conditions, a closed loft and a point profile cannot be combined yet: "
                    "untick Guides and continuity, Closed, or take the point out first")


_LOFT_SURFACE_WHY = "A surface loft takes no end conditions: choose Solid to set them"


_BOUNDARY_TIP = ("A surface through curves in a U direction and, optionally, a V direction. It does not match "
                 "tangent or curvature to neighbouring faces (use Fill for a patch with tangency), and has no "
                 "magnitude, isocurve display or trimming. V curves need OpenCascade 8.0.")


def _loft_surface(p):
    """True when a loft is made as a surface (Create = Surface, I7.8)."""
    return p.get("creation") == "surface"


def _loft_point(p):
    """True when a loft's profile list has a point (a vertex or a sketch point) in it (I7.7)."""
    return any(isinstance(it, dict) and it.get("kind") in ("vertex", "sketch") for it in p.get("profiles") or [])


def _loft_plain(p):
    """True when nothing in a loft's params rules out end conditions and guides: no Closed, no point profile."""
    return not (p.get("closed") or _loft_point(p))


def _loft_cond(p, end):
    """A loft end's condition as the dialog holds it: "" for none (upstream saves "none")."""
    c = p.get(f"{end}_cond") or ""
    return "" if c == "none" else c


def _loft_profile_surface(p):
    """An upstream-form surface loft: made from picked profiles, not the fork's `curves` (features._loft_upstream)."""
    return _loft_surface(p) and bool(p.get("profiles")) and not p.get("curves")


def _loft_upstream_shape(p):
    """A loft only upstream's runner builds whatever its conditions (a curve profile, a path, an upstream thin wall,
    a surface from profiles): it reads its end conditions flat (start_cond, start_mag), so they stay flat."""
    return bool(any(isinstance(it, dict) and it.get("kind") == "path" for it in p.get("profiles") or [])
                or p.get("path") or (p.get("creation") == "thin" and not _fork_thin_form(p))
                or _loft_profile_surface(p))


def _loft_unfold(p):
    """The dialog edits a loft's `start` and `end` ({cond, mag, faces}) as flat fields start_cond, start_mag,
    start_faces, ... A loft saved by upstream has the flat fields already (no `start` / `end`): they are kept,
    "none" read as no condition."""
    for end in ("start", "end"):
        if isinstance(p.get(end), dict):
            c = p[end]
            p[f"{end}_cond"] = c.get("cond") or ""
            p[f"{end}_mag"] = c.get("mag", 1.0)
            p[f"{end}_faces"] = list(c.get("faces") or [])
        else:
            p[f"{end}_cond"] = _loft_cond(p, end)
            p[f"{end}_mag"] = p.get(f"{end}_mag", 1.0)
            p[f"{end}_faces"] = list(p.get(f"{end}_faces") or [])
    p["guides_on"] = any(g for g in p.get("guides") or [])


def _loft_fold(p, strip=False):
    """The flat dialog fields back into `start` and `end`. No condition (or a ruled loft, which hides
    them) leaves no key, so an old loft keeps the legacy route; strip=True drops the flat fields.
    `guides` goes the same way: no tick, a ruled loft or no entries leaves no key. `closed` (I7.7) is
    kept only when ticked, and a closed loft or a point profile (which grey the conditions and guides
    out) leaves none of them."""
    plain = _loft_plain(p)
    if p.get("front") and any(p.get("guides") or []):
        p["ruled"] = False               # a Boundary surface with V curves is smooth (the row is greyed out)
    if not p.get("closed"):
        p.pop("closed", None)
    if not _loft_surface(p):
        p.pop("curves", None)            # a solid loft saves no curves key
    if "guides_on" in p:
        if p.get("ruled") or not plain or not p["guides_on"] or not any(p.get("guides") or []):
            p.pop("guides", None)
        if strip:
            p.pop("guides_on", None)
    for end in ("start", "end"):
        if f"{end}_cond" not in p:
            continue
        cond = "" if p.get("ruled") or not plain or _loft_surface(p) else _loft_cond(p, end)
        if cond:
            p[end] = {"cond": cond, "mag": p.get(f"{end}_mag", 1.0)}
            if cond == "match_tangent" and p.get(f"{end}_faces"):     # none picked: no key, the default faces
                p[end]["faces"] = list(p[f"{end}_faces"])
        else:
            p.pop(end, None)
        if strip and _loft_upstream_shape(p):
            # upstream's runner builds it and reads the conditions flat ("none" for none), not `start` / `end`
            p[f"{end}_cond"] = cond or "none"
            p.setdefault(f"{end}_mag", 1.0)
            p.pop(f"{end}_faces", None)
            p.pop(end, None)
        elif strip:
            p.pop(f"{end}_cond", None)
            p.pop(f"{end}_mag", None)
            p.pop(f"{end}_faces", None)


def thicken_op_for(state, p):
    """The operation a Thicken pick implies: "add" when a picked face belongs to a solid (the new solid joins
    it), "new" when only surface parts, or faces of them, are picked, None with nothing picked."""
    if not p.get("faces") and not p.get("parts"):
        return None
    for r in p.get("faces", []):
        part = state.parts.get(r.get("part")) if isinstance(r, dict) else None
        if part is not None and not K.is_surface(part.shape):
            return "add"
    return "new"


def _scope():
    return _sel("scope", "Merge scope (empty = every part it touches)", {"part"},
                visible=lambda p: p.get("op", "add") in SCOPE_OPS)


def _ops(options=None):
    return {"t": "ops", "key": "op", "options": options or OP_LABELS}


OWNER_PICK = "— select —"                              # Owner part: the origin connector has no default owner
OWNER_SAME = "Same as the picked face or edge"         # ...any other connector defaults to its element's part


SURFACE_OPS = [("new", "New"), ("add", "Add")]
# features whose selection boxes are stored as they are: [[kind, ref], ...] per box. Upstream also stored Thicken,
# Enclose, Rib, Delete part and Fill this way; the fork's runners for those win (features.RUNNERS), so they keep the
# fork's params and rows here.
PAIR_FEATURES = ("measure_value", "helix", "bounding_box", "compound", "explode_part", "constrained_surface",
                 "frame", "frame_trim", "gusset", "end_cap", "tag_profile", "cut_list")


def _segments(key, options, default=None):
    """A row of push buttons for a short choice (like the New / Add / Remove buttons)."""
    return {"t": "ops", "key": key, "options": options, "default": default}


def _creation_fields(profiles):
    """profiles: what the faces and regions box says. Creation type (Solid / Surface / Thin) and the thin-wall settings — shared by Extrude, Revolve and Sweep
    (freeshape/body_options.py), so they look and behave the same in each."""
    from . import body_options as BO
    thin = lambda p: p.get("creation") == "thin"
    curvy = lambda p: p.get("creation") in ("surface", "thin")
    return [
        _segments("creation", BO.CREATION_TYPES, "solid"),
        {**_ops(), "visible": lambda p: p.get("creation", "solid") != "surface"},
        {**_segments("surface_op", SURFACE_OPS, "new"), "visible": lambda p: p.get("creation", "solid") == "surface"},
        _sel("profiles", profiles, {"region", "face"},
             visible=lambda p: p.get("creation", "solid") == "solid"),
        _check("separate", "Separate: one part per area",
               visible=lambda p: p.get("creation", "solid") == "solid"),
        _check("separate_colors", "Colour each part differently",
               visible=lambda p: p.get("creation", "solid") == "solid" and p.get("separate")),
        _sel("curves", "Sketch curves and edges", {"path"}, visible=curvy),
        _num("thickness", "Thickness", visible=thin, minimum=1e-6),
        _choice("thin_side", "Wall goes", BO.THIN_SIDES, visible=thin),
        _num("thickness2", "Second thickness (other side)", visible=lambda p: thin(p) and p.get("thin_side") == "two",
             minimum=0),
        _scope_field(lambda p: p.get("creation", "solid") != "surface"),
    ]


def _scope_field(also=lambda p: True):
    """Merge scope: which parts Add / Remove / Intersect act on (none picked: all of them). Shared by the
    features that merge a body into the model. Upstream named the box `scope_sel`; the merge keeps the fork's
    `scope` (the param's own name) for every feature, so ui/dialogs.py, the Browser client and the fork's tests read
    one key."""
    return _sel("scope", "Merge scope — parts to act on (none: all)", {"part"},
                visible=lambda p: p.get("op", "new") != "new" and also(p))


def _mt(p):
    return p.get("type", "xyz")


def _connector_options(dlg):
    """The Part Studio's mate connectors (made before this feature) to choose from, then making a new one here.
    `dlg` is the desktop's FeatureDialog, or (the server's `describe`) a stand-in with only `base_state`, or None:
    without a dialog to place it, "New mate connector…" is not offered."""
    out = [("", tr("— choose —"))]
    state, doc = getattr(dlg, "base_state", None), getattr(dlg, "doc", None)
    for fid, c in (getattr(state, "connectors", None) or {}).items():
        f = doc.feature(fid) if doc is not None else None
        name = f["name"] if f else (c.get("name") if isinstance(c, dict) else None) or fid
        out.append((fid, name))
    return out + ([(NEW_MC, tr("New mate connector…"))] if hasattr(dlg, "_mc_candidates") else [])


def _axis_options(dlg):
    """The world axes, then the Z axes of the Part Studio's mate connectors (made before this feature), then a new
    mate connector made here (desktop dialog only, as in _connector_options)."""
    mcs = [o for o in _connector_options(dlg)[1:] if o[0] != NEW_MC]
    return [("", "—"), ("X", tr("X axis")), ("Y", tr("Y axis")), ("Z", tr("Z axis"))] + \
        [(fid, tr("{name} (Z axis)").format(name=name)) for fid, name in mcs] + \
        ([(NEW_MC, tr("New mate connector… (its Z axis)"))] if hasattr(dlg, "_mc_candidates") else [])


def _axis_choice_ref(value, default=None):
    """The axis a choice from _axis_options stands for ({} for none; a new mate connector is filled in by
    _new_mc_params)."""
    value = value or default
    if not value or value == NEW_MC:
        return {}
    return {"kind": "std", "name": value} if value in ("X", "Y", "Z") else {"kind": "mate_connector", "fid": value}


# #67, Onshape's implicit mate connector: where a feature asks for a mate connector (or an axis, which a mate
# connector's Z gives), "New mate connector…" makes one right there, on a face, edge or vertex picked in the
# dialog. It belongs to the feature (params["new_mc"][choice key]) and isn't listed for other features.
NEW_MC = "new"
MC_SLOTS = {"revolve": ("axis_std",), "circular_pattern": ("axis_std",), "move": ("axis_std", "from_mc", "to_mc")}


def _new_mc_fields(slot, shown=None):
    """The pick box, place note, Next point button and Z flip of the new mate connector for choice `slot`."""
    def vis(p):
        return p.get(slot) == NEW_MC and (shown is None or shown(p))
    return [
        _sel(f"{slot}_mc_sel", "On a face, edge or vertex", {"face", "edge", "vertex"},
             multi=False, visible=vis),
        {"t": "info", "key": f"_{slot}_mc_info", "text": lambda p, dlg=None: _new_mc_info(p, dlg, slot),
         "dialog": True, "visible": vis},
        {"t": "button", "key": f"_{slot}_mc_next", "label": "Next point  (Shift)", "on": "_mc_next_point",
         "args": (slot,), "visible": lambda p: vis(p) and bool(_new_mc(p, slot).get("on"))},
        _flip(f"{slot}_mc_flip", "Flip its Z axis", inline=f"_{slot}_mc_next",
              visible=lambda p: vis(p) and bool(_new_mc(p, slot).get("on"))),
    ]


def _new_mc(p, slot):
    return (p.get("new_mc") or {}).get(slot) or {}


def _new_mc_info(p, dlg, slot):
    mc = _new_mc(p, slot)
    if not mc.get("on"):
        return tr("Click a face, edge or vertex: it goes at the place on it nearest the click.")
    names = [c["name"] for c in dlg._mc_candidates(slot=slot)] if dlg is not None else []
    if not names:
        return ""
    k = int(mc.get("point", 0) or 0) % len(names)
    more = " — " + tr("Shift for the next point") if len(names) > 1 else ""
    return tr("At: {name}  ({k} of {n})").format(name=tr(names[k]), k=k + 1, n=len(names)) + more


def _new_mc_params(ftype, fields, p):
    """p["new_mc"] from the new mate connector boxes; an axis from a new mate connector points at it."""
    new = {}
    for slot in MC_SLOTS.get(ftype, ()):
        if p.get(slot) != NEW_MC:
            continue
        cur = dict(_new_mc(p, slot))
        sel = fields.get(f"{slot}_mc_sel")
        if sel is not None:
            on = {"kind": sel[0][0], "ref": sel[0][1]} if sel else None
            if on != cur.get("on"):
                cur["point"] = 0                     # a new face: start at its first place
            cur["on"] = on
        cur["flip"] = bool(p.get(f"{slot}_mc_flip"))
        cur.setdefault("point", 0)
        new[slot] = cur
        if slot == "axis_std":
            p["axis"] = {"kind": "mate_connector", "inline": cur} if cur.get("on") else {}
    if new:
        p["new_mc"] = new
    else:
        p.pop("new_mc", None)


def _mc_info(p, dlg):
    if not p.get("on"):
        return tr("Pick where it goes. With nothing picked it sits at the origin.")
    names = [c["name"] for c in dlg._mc_candidates()] if dlg is not None else []
    if not names:
        return ""
    k = int(p.get("point", 0) or 0) % len(names)
    more = " — " + tr("press Shift for the next point") if len(names) > 1 else ""
    return tr("At: {name}  ({k} of {n})").format(name=tr(names[k]), k=k + 1, n=len(names)) + more


def _pattern_of(label):
    """The 'Parts / Features' switch and feature picker shared by Mirror and the patterns."""
    return [
        _choice("type", label, [("parts", "Parts"), ("features", "Features"), ("faces", "Faces")]),
        _sel("features", "Features (click them in the feature list)", {"feature"},
             visible=lambda p: p.get("type") == "features"),
        _sel("faces", "Faces — all the faces of a boss, rib or pocket", {"face"},
             visible=lambda p: p.get("type") == "faces"),
    ]


def _mf():
    from . import more_features
    return more_features


def _mv():
    from . import measure_value
    return measure_value


def _creation_types():
    from . import body_options as BO
    return BO.CREATION_TYPES


def _thin_sides():
    from . import body_options as BO
    return BO.THIN_SIDES


def _second(p):
    return bool(p.get("second")) and p.get("end") not in ("symmetric", "through")


def _two_ways(p):
    """A Linear pattern with a second direction: upstream's `second`, or the fork's `dir2_on`."""
    return bool(p.get("second") or p.get("dir2_on"))


def _chamfer_kind(p):
    """A chamfer's type: the fork's `chamfer_type`, else upstream's `type` (features.run_chamfer's order)."""
    return p.get("chamfer_type") or p.get("type") or "equal"


def _draftable(p):
    """An Extrude that can take a draft: not a surface, not an up-to end (Through all can: upstream's runner)."""
    return p.get("creation", "solid") != "surface" and p.get("end") not in F.UP_TO


def _thread_info(p):
    """The Thread dialog's note: what it makes, and how fine to print it when the pitch is known."""
    text = tr("Real thread geometry. Holes get an internal thread, shafts an external one.")
    size = p.get("size", "auto")
    try:                           # either can be a #variable expression while editing: then just skip the hint
        pitch = float(p.get("pitch")) if size == "custom" else K.ISO_PITCH.get(size)
        starts = max(1, int(round(float(p.get("starts", 1) or 1))))
    except (TypeError, ValueError):
        pitch, starts = None, 1
    if pitch:
        if starts > 1:
            text += " " + tr("It advances {lead} mm per turn.").format(lead=f"{starts * pitch:.3g}")
        text += " " + tr("To 3D print it cleanly, use layers no thicker than about {layer} mm.").format(
            layer=f"{pitch / 6:.2g}")
    return text


def _variable_info(p):
    """The Variable dialog's note: where its #name can be used."""
    use = {
        "fixed_length": tr("Use #{name} in any box that takes a length. A bare number is in the unit chosen here."),
        "fixed_angle": tr("Use #{name} in any box that takes an angle. A bare number is in the unit chosen here."),
        "fixed_number": tr("Use #{name} in any box that takes a number. A bare number is in the unit chosen here.")}
    if p.get("mtype") == "expression":
        return tr("Any expression: a number, a quantity with units (2 * 3 mm), or text in quotes (\"Rev B\", "
                  "\"PN-\" + #n) for sketch text.")
    text = use.get(p.get("mtype")) or tr("Measured again on every rebuild, so whatever uses #{name} follows the "
                                         "model.")
    return text.format(name=p.get("name") or "name")


_UP_TO_FIELDS = [
    _sel("upto_face", "Face or plane to go up to", {"face", "plane"}, multi=False,
         visible=lambda p: p.get("end") == "up_to_face"),
    _sel("upto_part", "Part to go up to", {"part"}, multi=False, visible=lambda p: p.get("end") == "up_to_part"),
    _sel("upto_vertex", "Vertex to go up to", {"vertex"}, multi=False,
         visible=lambda p: p.get("end") == "up_to_vertex"),
]



# Frame, Frame trim, Gusset, End cap, Tag profile and Cut list (upstream v3.4): their rows are built by
# ui/frames_ui.py, which needs Qt (a profile picture widget). SCHEMAS takes them in the first time they are looked up
# or listed in a process that has loaded PySide6 already (the desktop); the server, without Qt, has no Frame rows
# (describe gives none) and never imports Qt for them.
FRAME_TYPES = ("frame", "frame_trim", "gusset", "end_cap", "tag_profile", "cut_list")


class _Schemas(dict):
    """SCHEMAS: a plain dict of {feature type: rows}, plus the Frame rows on demand (see FRAME_TYPES)."""

    def _frames(self):
        if self.__dict__.get("_loaded") or "PySide6" not in sys.modules:
            return
        self.__dict__["_loaded"] = True
        try:
            rows = _frame_schemas()
        except ImportError:
            return
        for k, v in rows.items():
            self.setdefault(k, v)

    def get(self, key, default=None):
        if key in FRAME_TYPES:
            self._frames()
        return super().get(key, default)

    def __getitem__(self, key):
        if key in FRAME_TYPES:
            self._frames()
        return super().__getitem__(key)

    def __contains__(self, key):
        if key in FRAME_TYPES:
            self._frames()
        return super().__contains__(key)

    def __iter__(self):
        self._frames()
        return super().__iter__()

    def keys(self):
        self._frames()
        return super().keys()

    def items(self):
        self._frames()
        return super().items()

    def values(self):
        self._frames()
        return super().values()

SCHEMAS = _Schemas({
    "sm_base": [
        _sel("profiles", "Sketch region(s) — the sheet's outline", {"region"}),
        _num("thickness", "Thickness", minimum=1e-6),
        _num("radius", "Bend radius (inside)", minimum=0),
        _num("k", "K-factor (0.44 suits most steel / aluminium)", unit="", minimum=1e-6),
        _check("flip", "Thickness on the other side"),
        _check("relief", "Corner reliefs where two bends meet"),
        _num("relief_scale", "Relief size (× thickness)", unit="", visible=lambda p: p.get("relief", True),
             minimum=0.1),
    ],
    "sm_hem": [
        _sel("edges", "Edges to hem", {"edge"}),
        _num("length", "Hem length (to the outside of the fold)", minimum=1e-6),
        _check("down", "Fold the other way"),
        _check("own_radius", "Choose the fold radius (else half the thickness)"),
        _num("radius", "Fold radius (inside)", visible=lambda p: p.get("own_radius"), minimum=0.01),
    ],
    "sm_jog": [
        _sel("edges", "Edges to jog from", {"edge"}),
        _num("offset", "Offset (the step)", minimum=1e-6),
        _num("length", "Length after the step (to the outside)", minimum=1e-6),
        _check("down", "Step the other way"),
        _check("own_radius", "Use a different bend radius"),
        _num("radius", "Bend radius (inside)", visible=lambda p: p.get("own_radius"), minimum=0),
    ],
    "sm_tab": [
        _sel("profiles", "Sketch region(s) on a panel's face, touching it", {"region"}),
    ],
    "sm_convert": [
        _sel("faces", "One of the plate's big flat faces", {"face"}, multi=False),
        _num("radius", "Bend radius for flanges added later", minimum=0),
        _num("k", "K-factor (0.44 suits most steel / aluminium)", unit="", minimum=1e-6),
        _check("relief", "Corner reliefs where two bends meet"),
    ],
    "sm_flange": [
        _sel("edges", "Edges to bend a flange from", {"edge"}),
        _num("length", "Flange length (to the outside)", minimum=1e-6),
        _num("angle", "Bend angle", unit="deg", minimum=1e-6),
        _choice("position", "Where the bend goes", [("outside", "Outside the edge (the part grows)"),
                                                    ("inside", "Inside the edge (keeps the outline size)")]),
        _check("down", "Bend the other way"),
        _check("own_radius", "Use a different bend radius"),
        _num("radius", "Bend radius (inside)", visible=lambda p: p.get("own_radius"), minimum=0),
    ],
    "extrude": [
        *_body_rows("extrude", "Faces and sketch regions to extrude", "Sketch curves to extrude"),
        _choice("end", "End type", [("blind", "Blind"), ("symmetric", "Symmetric"), ("through", "Through all")]
                + F.UP_TO_LABELS),
        _num("depth", "Depth", visible=lambda p: p.get("end") not in ("through",) + F.UP_TO, signed=True),
        *_UP_TO_FIELDS,
        _num("offset", "Stop short by",
             visible=lambda p: p.get("end") in F.UP_TO),
        _flip("flip", "Opposite direction", inline="end", visible=lambda p: p.get("end") != "symmetric"),
        _check("own_direction", "Direction (an edge, axis, face or plane)"),
        _sel("dir_sel", "Direction (edge, sketch line, face or plane)", {"direction"}, multi=False,
             visible=lambda p: p.get("own_direction")),
        _check("start_offset", "Starting offset"),
        _num("start_dist", "Start offset", minimum=0, visible=lambda p: p.get("start_offset")),
        _flip("start_flip", "Opposite direction (starting offset)", inline="start_dist",
              visible=lambda p: p.get("start_offset")),
        _check("second", "Second end position", visible=lambda p: p.get("end") not in ("symmetric", "through")),
        _choice("end2", "Second end type", [("blind", "Blind"), ("symmetric", "Symmetric (mirror of the first end)"),
                                            ("through", "Through all")] + F.UP_TO_LABELS,
                visible=_second),
        _flip("flip2", "Opposite direction (second end)", inline="end2",
              visible=lambda p: _second(p) and p.get("end2", "blind") != "symmetric"),
        _num("depth2", "Second depth", visible=lambda p: _second(p) and p.get("end2", "blind") == "blind",
             minimum=1e-6),
        _sel("upto2_face", "Second end: face or plane to go up to", {"face", "plane"}, multi=False,
             visible=lambda p: _second(p) and p.get("end2") == "up_to_face"),
        _sel("upto2_part", "Second end: part to go up to", {"part"}, multi=False,
             visible=lambda p: _second(p) and p.get("end2") == "up_to_part"),
        _sel("upto2_vertex", "Second end: vertex to go up to", {"vertex"}, multi=False,
             visible=lambda p: _second(p) and p.get("end2") == "up_to_vertex"),
        _num("offset2", "Second end: stop short by",
             visible=lambda p: _second(p) and p.get("end2") in ("up_to_face", "up_to_vertex")),
        _check("both", "Both directions", visible=lambda p: p.get("end") == "through"),
        # Draft: upstream's rule (not on a surface or an up-to end; Through all too) with the fork's Draft the other
        # way. A file without `draft2` (the fork's) drafts a second end at the first angle, so its row shows ticked
        # ("default"; features._draft_angles)
        _check("draft", "Draft (taper the sides: + narrows, − widens)", visible=lambda p: _draftable(p)),
        _num("draft_angle", "Draft angle", unit="deg", visible=lambda p: _draftable(p) and p.get("draft")),
        _check("draft_flip", "Draft the other way", visible=lambda p: _draftable(p) and p.get("draft")),
        {**_check("draft2", "Draft the second end", visible=lambda p: _draftable(p) and p.get("draft")
                  and _second(p) and p.get("end2", "blind") not in F.UP_TO + ("symmetric",)), "default": True},
        _num("draft_angle2", "Second draft angle", unit="deg",
             visible=lambda p: _draftable(p) and p.get("draft") and p.get("draft2", True) and _second(p)
             and p.get("end2", "blind") not in F.UP_TO + ("symmetric",)),
        _scope(),
    ],
    "revolve": [
        *_body_rows("revolve", "Faces and sketch regions to revolve", "Sketch curves to revolve"),
        _sel("axis_sel", "Revolve axis (axis, sketch line, edge or round face)", {"axis"}, multi=False),
        _choice("axis_std", "…or world axis / mate connector", _axis_options),
        *_new_mc_fields("axis_std"),
        _choice("end", "Revolve type", [("full", "Full"), ("one", "One direction"), ("symmetric", "Symmetric"),
                                        ("two", "Two directions")] + F.UP_TO_LABELS),
        _num("angle", "Revolve angle", unit="deg", visible=lambda p: p.get("end") in ("one", "symmetric", "two"),
             signed=True),
        _num("angle2", "Second angle (other way)", unit="deg", visible=lambda p: p.get("end") == "two"),
        *_UP_TO_FIELDS,
        _num("offset", "Stop short by",
             visible=lambda p: p.get("end") == "up_to_face"),
        _check("mirror_end", "Symmetric (mirror it the other way too)", visible=lambda p: p.get("end") in F.UP_TO),
        _flip("flip", "Opposite direction", inline="end",
              visible=lambda p: p.get("end") in ("one", "two") or p.get("end") in F.UP_TO),
        _scope(),
    ],
    "fillet": [
        _sel("edges", "Edges or faces to fillet", {"edge"}),
        _choice("fillet_type", "Type", [("constant", "Constant radius"), ("variable", "Variable radius")]),
        _num("radius", "Radius", minimum=1e-6),
        _sel("vertices", "Vertices (a radius at each)", {"vertex"}, number=True,
             tip="The radius changes smoothly between the vertices. Pick vertices at the ends of the selected edges.",
             visible=lambda p: p.get("fillet_type") == "variable"),
        # upstream's variable radius: one radius at each end of the edge (the fork's by-vertex type above aside)
        _check("variable", "Variable radius (changes along the edge)",
               visible=lambda p: p.get("fillet_type") != "variable"),
        _num("radius2", "Radius at the other end",
             visible=lambda p: p.get("variable") and p.get("fillet_type") != "variable", minimum=1e-6),
        _check("tangent", "Tangent propagation (carry on round smooth corners)"),
    ],
    "chamfer": [
        _sel("edges", "Edges or faces to chamfer", {"edge"}),
        # the fork saved the type as chamfer_type, upstream as type; the runner reads chamfer_type first
        _choice("chamfer_type", "Type", [("equal", "Equal distance"), ("two", "Two distances"),
                                         ("angle", "Distance and angle")], visible=lambda p: "chamfer_type" in p),
        _choice("type", "Chamfer type", [("equal", "Equal distance"), ("two", "Two distances"),
                                         ("angle", "Distance and angle")], visible=lambda p: "chamfer_type" not in p),
        _num("distance", "Distance", minimum=1e-6),
        _num("distance2", "Distance 2", minimum=1e-6, visible=lambda p: _chamfer_kind(p) == "two"),
        _num("angle", "Angle", unit="deg", minimum=1e-6, visible=lambda p: _chamfer_kind(p) == "angle"),
        _check("flip", "Flip (swap the faces)", visible=lambda p: _chamfer_kind(p) in ("two", "angle")),
        _check("tangent", "Tangent propagation (carry on round smooth corners)"),
    ],
    "shell": [
        _sel("faces", "Faces to remove", {"face"}),
        _num("thickness", "Thickness", minimum=1e-6),
        _check("outward", "Shell outside"),
    ],
    "delete_face": [
        _sel("faces", "Faces to delete", {"face"}),
        _choice("mode", "After deleting", [("heal", "Heal (extend the surrounding faces)"),
                                           ("cap", "Cap (close with a flat face)"),
                                           ("open", "Leave the void open")]),
        {"t": "info", "key": "_info", "text": lambda p: {
            "heal": "Removes fillets, chamfers, bosses and holes from an imported part.",
            "cap": "Covers the opening with a flat face.",
            "open": "The part becomes an open shell."}.get(p.get("mode", "heal"), "")},
    ],
    "move_face": [
        _sel("faces", "Flat faces to move", {"face"}),
        _num("distance", "Distance (outwards)"),
        _flip("flip", "Flip direction", inline="distance"),
    ],
    "offset_surface": [
        _sel("faces", "Faces to offset", {"face"}),
        _num("distance", "Distance (outwards)"),
        _flip("flip", "Flip direction", inline="distance"),
    ],
    "thicken": [
        _ops(),
        _sel("faces", "Surface parts and faces to thicken", {"face", "part"}),
        _num("thickness1", "Thickness 1", minimum=1e-6),
        _num("thickness2", "Thickness 2", minimum=0, visible=lambda p: not p.get("mid_plane")),
        _check("mid_plane", "Mid plane"),
        _check("flip", "Opposite direction"),
        _check("keep_tools", "Keep tools"),
        {"t": "info", "key": "_info", "text": lambda p: "Thickness is the total, split half each side."
         if p.get("mid_plane") else ""},
        _scope(),
    ],
    "enclose": [
        _ops(),
        _sel("entities", "Surface parts, faces and planes that surround a volume", {"part", "face", "plane"}),
        _check("keep_tools", "Keep tools"),
        _scope(),
    ],
    "fill": [
        _ops(SURFACE_OP_LABELS),
        _sel("edges", "Edges and sketch curves around the hole", {"edge", "path"}),
        {"t": "fill_rows", "key": "_fill_rows"},
        _sel("guides", "Guide points the fill passes through (optional)", {"vertex"}),
        _scope(),
    ],
    "delete_part": [
        _sel("parts", "Parts to delete", {"part"}),
    ],
    "canvas": [                                           # I12.2: the browser's dialog; every row is standard
        {"t": "info", "key": "_info", "text": lambda p: _canvas_info(p)},
        _sel("plane_sel", "Plane or face", {"plane"}, multi=False,        # a "plane" pick takes a flat face too
             tip="A plane, or a flat face; a face that is not flat is refused"),
        _num("width", "Width", minimum=1e-6),
        _num("height", "Height", minimum=1e-6),
        _num("x", "X"),
        _num("y", "Y"),
        _num("rotation", "Rotation", unit="deg"),
        _num("opacity", "Opacity", unit="%", minimum=0, maximum=100),
        _check("keep_aspect", "Keep aspect ratio"),
        _check("flip_h", "Flip horizontally"),
        _check("flip_v", "Flip vertically"),
        _check("selectable", "Selectable"),
    ],
    "axis": [
        _choice("type", "Axis type", F.AXIS_TYPES),
        _sel("refs_sel", "Edges, faces, points, planes, axes and connectors",
             {"face", "edge", "vertex", "plane", "sketch_line", "sketch_point", "axis_feature", "connector"}),
        {"t": "info", "key": "_info", "text": lambda p: _axis_info(p)},
        _choice("connector_axis", "Connector axis", [("z", "Z"), ("x", "X"), ("y", "Y")],
                visible=lambda p: F.axis_type(p) == "connector"),
        _check("flip", "Opposite direction", visible=lambda p: F.axis_type(p) is not None),
    ],
    "plane": [
        _choice("type", "Plane type", F.PLANE_TYPES),
        _sel("refs_sel", "Planes, faces, edges, axes, sketch curves and points",
             {"plane", "face", "edge", "vertex", "sketch_line", "sketch_point", "axis_feature", "axis_connector"}),
        {"t": "info", "key": "_info", "text": lambda p: _plane_info(p)},
        _num("offset", "Offset distance", visible=lambda p: F.plane_type(p) == "offset"),
        _num("angle", "Angle", unit="deg", visible=lambda p: F.plane_type(p) == "line_angle"),
        _flip("flip", "Flip direction", inline="type", visible=lambda p: F.plane_type(p) is not None),
    ],
    "mirror": [
        *_pattern_of("What to mirror"),
        {**_ops(), "visible": lambda p: p.get("type", "parts") == "parts"},
        _scope_field(lambda p: p.get("type", "parts") == "parts"),
        _sel("parts", "Parts to mirror", {"part"}, visible=lambda p: p.get("type", "parts") == "parts"),
        _sel("plane_sel", "Mirror plane", {"plane"}, multi=False),
    ],
    "linear_pattern": [
        *_pattern_of("What to pattern"),
        {**_ops(), "visible": lambda p: p.get("type", "parts") == "parts"},
        _scope_field(lambda p: p.get("type", "parts") == "parts"),
        _sel("parts", "Parts to pattern", {"part"}, visible=lambda p: p.get("type", "parts") == "parts"),
        _sel("dir_sel", "Direction (axis, edge, sketch line, face or plane)", {"direction"}, multi=False),
        _choice("dir_std", "…or world axis", [("", "—"), ("X", "X axis"), ("Y", "Y axis"), ("Z", "Z axis")]),
        _num("spacing", "Distance"),
        _num("count", "Instance count", unit=""),
        _flip("flip", "Opposite direction", inline="spacing"),
        # the second direction: upstream's `second` / `direction2`; a fork file turned it on with `dir2_on` / `dir2`
        # (features._linear_grid reads both), and keeps its own tick
        _check("second", "Second direction", visible=lambda p: not p.get("dir2_on")),
        _check("dir2_on", "Second direction", visible=lambda p: bool(p.get("dir2_on"))),
        _sel("dir2_sel", "Second direction (axis, edge, sketch line, face or plane)", {"direction"}, multi=False,
             visible=_two_ways),
        _choice("dir2_std", "…or world axis", [("", "—"), ("X", "X axis"), ("Y", "Y axis"), ("Z", "Z axis")],
                visible=_two_ways),
        _num("spacing2", "Second distance", visible=_two_ways),
        _num("count2", "Second instance count", unit="", visible=_two_ways),
        _flip("flip2", "Opposite second direction", inline="spacing2", visible=_two_ways),
    ],
    "circular_pattern": [
        *_pattern_of("What to pattern"),
        {**_ops(), "visible": lambda p: p.get("type", "parts") == "parts"},
        _scope_field(lambda p: p.get("type", "parts") == "parts"),
        _sel("parts", "Parts to pattern", {"part"}, visible=lambda p: p.get("type", "parts") == "parts"),
        _sel("axis_sel", "Axis of pattern (axis, edge, sketch line or round face)", {"axis"}, multi=False),
        _choice("axis_std", "…or world axis / mate connector", _axis_options),
        *_new_mc_fields("axis_std"),
        _num("angle", "Angle", unit="deg"),
        _num("count", "Instance count", unit=""),
    ],
    "curve_pattern": [
        *_pattern_of("What to pattern"),
        {**_ops(), "visible": lambda p: p.get("type", "parts") == "parts"},
        _scope_field(lambda p: p.get("type", "parts") == "parts"),
        _sel("parts", "Parts to pattern", {"part"}, visible=lambda p: p.get("type", "parts") == "parts"),
        _sel("path", "Path to pattern along (sketch curves or edges)", {"path"}),
        _num("count", "Instance count", unit=""),
        _choice("spacing_mode", "Spacing", [("fit", "Spread along the whole path"), ("distance", "Distance apart")]),
        _num("spacing", "Distance", visible=lambda p: p.get("spacing_mode") == "distance"),
        _flip("flip", "Start from the other end", inline="spacing_mode"),
        _check("keep_orientation", "Keep orientation (move only, don't turn with the path)"),
    ],
    "point_pattern": [
        *_pattern_of("What to pattern"),
        {**_ops(), "visible": lambda p: p.get("type", "parts") == "parts"},
        _scope_field(lambda p: p.get("type", "parts") == "parts"),
        _sel("parts", "Parts to pattern", {"part"}, visible=lambda p: p.get("type", "parts") == "parts"),
        _sel("locations", "Points to copy to (vertices or sketch points)", {"vertex"}),
        _sel("reference_sel", "Reference point (optional — else the middle of what's patterned)", {"vertex"},
             multi=False),
    ],
    "boolean": [
        {"t": "ops", "key": "op", "options": [("union", "Union"), ("subtract", "Subtract"), ("intersect", "Intersect")]},
        _sel("tools", "Tools", {"part"}),
        _sel("targets", "Targets", {"part"}, visible=lambda p: p.get("op") != "union"),
        _check("keep_tools", "Keep tools"),
        # Onshape's Offset (#84): grow (or shrink) the tools before they cut — a clearance round what's subtracted
        _check("offset", "Offset the tools", visible=lambda p: p.get("op") != "union"),
        _check("offset_all", "Offset all their faces", visible=lambda p: p.get("op") != "union" and p.get("offset")),
        _sel("offset_faces", "Tool faces to offset", {"face"},
             visible=lambda p: p.get("op") != "union" and p.get("offset") and not p.get("offset_all")),
        _num("offset_dist", "Offset distance", minimum=0,
             visible=lambda p: p.get("op") != "union" and p.get("offset")),
        _flip("offset_flip", "Opposite direction (shrink the tools)", inline="offset_dist",
              visible=lambda p: p.get("op") != "union" and p.get("offset")),
    ],
    "sweep": [
        *_body_rows("sweep", "Faces and sketch regions to sweep", "Sketch curves to sweep (open or closed)"),
        _sel("path", "Sweep path (sketch curves or edges)", {"path"}),
        _choice("control", "Profile control", SWEEP_CHOICES),
        _sel("lock_dir", "Direction (axis, edge or sketch line)", {"axis"}, multi=False,
             visible=lambda p: p.get("control") == "lock"),
        _choice("lock_std", "Direction", [("X", "X axis"), ("Y", "Y axis"), ("Z", "Z axis")],
                visible=lambda p: p.get("control") == "lock_direction"),
        _sel("support_sel", "Faces the path runs on", {"face"}, visible=lambda p: p.get("control") == "lock_faces"),
        _sel("guide_sel", "Guide curve", {"path"}, multi=False, visible=lambda p: p.get("control") == "guide"),
        _scope(),
    ],
    "rib": [
        _sel("path", "Sketch curves for the rib (an open chain of lines and arcs)", {"path"}),
        _sel("parts", "Part for the rib", {"part"}, multi=False),
        _num("thickness", "Thickness", minimum=1e-6),
        _check("flip", "Opposite direction"),
    ],
    "loft": [
        {"t": "ops", "key": "op", "options": OP_LABELS, "visible": lambda p: p.get("creation") != "surface"},
        {"t": "ops", "key": "op", "options": SURFACE_OP_LABELS,
         "visible": lambda p: _loft_surface(p) and not _loft_profile_surface(p)},
        {**_segments("surface_op", SURFACE_OPS, "new"), "visible": _loft_profile_surface},
        {"t": "ops", "key": "creation", "options": THIN_CREATE_LABELS, "default": "solid"},
        _sel("profiles", "Profiles — pick them in order (regions, faces, curves; a vertex or a sketch point may be "
                         "the first or the last)",
             {"region", "face", "path", "vertex", "sketch_point"},
             visible=lambda p: p.get("creation") != "surface" or _loft_profile_surface(p)),
        _sel("curves", "Sketch curves or edges to loft through — pick them in order", {"path"},
             visible=lambda p: _loft_surface(p) and not _loft_profile_surface(p)),
        # upstream's thin loft (body_options): the fork's loft has no Thin of its own
        _num("thickness", "Thickness", visible=lambda p: p.get("creation") == "thin", minimum=1e-6),
        _choice("thin_side", "Wall goes", _thin_sides(), visible=lambda p: p.get("creation") == "thin"),
        _num("thickness2", "Second thickness (other side)",
             visible=lambda p: p.get("creation") == "thin" and p.get("thin_side") == "two", minimum=0),
        _check("ruled", "Straight sides (ruled)"),
        {**_choice("start_cond", "Start profile condition", LOFT_END_CHOICES, visible=lambda p: not p.get("ruled")),
         "enabled": lambda p: not p.get("guides_on") and _loft_plain(p) and not _loft_surface(p),
         "why": _LOFT_GUIDES_WHY, "why_if": (_loft_surface, _LOFT_SURFACE_WHY)},
        _num("start_mag", "Magnitude", unit="", signed=True,
             visible=lambda p: not p.get("ruled") and bool(_loft_cond(p, "start"))),
        {**_sel("start_faces", "Adjacent faces", {"face"},
                visible=lambda p: not p.get("ruled") and p.get("start_cond") == "match_tangent"),
         "enabled": lambda p: not p.get("guides_on") and _loft_plain(p) and not _loft_surface(p),
         "why": _LOFT_GUIDES_WHY, "why_if": (_loft_surface, _LOFT_SURFACE_WHY)},
        {**_choice("end_cond", "End profile condition", LOFT_END_CHOICES, visible=lambda p: not p.get("ruled")),
         "enabled": lambda p: not p.get("guides_on") and _loft_plain(p) and not _loft_surface(p),
         "why": _LOFT_GUIDES_WHY, "why_if": (_loft_surface, _LOFT_SURFACE_WHY)},
        _num("end_mag", "Magnitude", unit="", signed=True,
             visible=lambda p: not p.get("ruled") and bool(_loft_cond(p, "end"))),
        {**_sel("end_faces", "Adjacent faces", {"face"},
                visible=lambda p: not p.get("ruled") and p.get("end_cond") == "match_tangent"),
         "enabled": lambda p: not p.get("guides_on") and _loft_plain(p) and not _loft_surface(p),
         "why": _LOFT_GUIDES_WHY, "why_if": (_loft_surface, _LOFT_SURFACE_WHY)},
        {**_check("guides_on", "Guides and continuity", visible=lambda p: not p.get("ruled")),
         "enabled": lambda p: (_loft_surface(p) or not (_loft_cond(p, "start") or _loft_cond(p, "end")))
         and _loft_plain(p),
         "why": "Guides cannot be combined with end conditions, a closed loft or a point profile yet: "
                "clear the start and end profile conditions, Closed and the point first"},
        {**_check("closed", "Closed (the last profile joins the first)",
                  visible=lambda p: len(p.get("curves" if _loft_surface(p) else "profiles") or []) >= 3),
         "enabled": lambda p: not (_loft_cond(p, "start") or _loft_cond(p, "end") or p.get("guides_on")
                                   or _loft_point(p)),
         "why": "A closed loft cannot be combined with end conditions, guides or a point profile yet: "
                "clear those first"},
        _sel_list("guides", "Guides — one pick is one guide (sketch curves or an edge)", {"path"},
                  visible=lambda p: not p.get("ruled") and bool(p.get("guides_on"))),
        _sel("path", "Path to loft along (optional)", {"path"}),
        _scope(),
    ],
    # I7.9: a surface loft opened through its front door (params["front"] == "boundary_surface"): the loft's
    # `curves` are the U direction, its `guides` the V direction. Same runner, same saved keys.
    "boundary_surface": [
        {"t": "ops", "key": "op", "options": SURFACE_OP_LABELS},
        _sel_list("curves", "U direction profiles — pick sketch curves or edges in order",
                  {"path"}, tip=_BOUNDARY_TIP),
        _sel_list("guides", "V direction profiles (optional; two or more, each touching every U curve)",
                  {"path"}, tip=_BOUNDARY_TIP),
        {**_check("ruled", "Straight sides (ruled)"),
         "enabled": lambda p: not any(p.get("guides") or []),
         "why": "Straight sides apply to U curves only: remove the V curves first"},
        _scope(),
    ],
    "draft": [
        _sel("faces", "Faces to draft", {"face"}),
        _sel("neutral_sel", "Neutral plane", {"plane"}, multi=False),
        _num("angle", "Draft angle", unit="deg"),
        _flip("flip", "Opposite direction", inline="angle"),
    ],
    "split": [
        _segments("type", F.SPLIT_TYPES, "part"),
        _sel("parts", "Parts or surfaces to split", {"part"}, visible=lambda p: p.get("type", "part") == "part"),
        _sel("faces", "Faces to split", {"face"}, visible=lambda p: p.get("type") == "face"),
        _sel("tools", "Split with — planes, faces, sketch curves or surfaces", {"plane", "face", "path", "part"}),
        {"t": "split_tools", "key": "_split_tools", "visible": lambda p: p.get("type", "part") == "part"},
        _check("trim", "Trim to face boundaries",
               visible=lambda p: any(t["kind"] in ("face", "part", "surface") for t in F.split_tools(p))),
        _check("keep_tools", "Keep tools", visible=lambda p: p.get("type", "part") == "part"),
        {"t": "info", "key": "_info", "text": lambda p: "" if F.split_tools(p) else (
            tr("Pick one or more: each divides the faces where it crosses them; the part stays one part.")
            if p.get("type") == "face" else
            tr("Pick one or more: each cuts right through. Untick “Keep both sides” to keep only the side its "
               "arrow points to."))},
    ],
    "move": [
        _choice("type", "Type", F.MOVE_TYPES),
        _sel("parts", "Parts to transform", {"part"}),
        _num("dx", "Move X", visible=lambda p: _mt(p) == "xyz"),
        _num("dy", "Move Y", visible=lambda p: _mt(p) == "xyz"),
        _num("dz", "Move Z", visible=lambda p: _mt(p) == "xyz"),
        _sel("axis_sel", "Line, direction or axis (axis, edge, sketch line or round face)",
             {"axis"}, multi=False, visible=lambda p: _mt(p) in ("distance", "rotate")
             or (_mt(p) == "xyz" and _isnum(p.get("rotate")) is not False)),
        # Translate by line (#97): one box takes a line — moved by its length — or the point to move from; only
        # once that's a point does a second box ask for the point to move to
        _sel("line_sel", "Line, or point to move from (edge, sketch line or vertex)", {"axis", "vertex"},
             multi=False, visible=lambda p: _mt(p) == "line"),
        _sel("line_to_sel", "Point to move to", {"vertex"}, multi=False,
             visible=lambda p: _mt(p) == "line" and bool(p.get("from_point"))),
        _num("distance", "Distance", visible=lambda p: _mt(p) == "distance"),
        _sel("from_sel", "Point to move from (vertex or sketch point)", {"vertex"}, multi=False,
             visible=lambda p: _mt(p) == "points"),
        _sel("to_sel", "Point to move to", {"vertex"}, multi=False, visible=lambda p: _mt(p) == "points"),
        _num("rotate", "Rotate", unit="deg",
             visible=lambda p: _mt(p) == "rotate" or (_mt(p) == "xyz" and _isnum(p.get("rotate")) is not False)),
        _choice("axis_std", "…or world axis / mate connector", _axis_options,
                visible=lambda p: _mt(p) in ("rotate", "distance")
                or (_mt(p) == "xyz" and _isnum(p.get("rotate")) is not False)),
        *_new_mc_fields("axis_std", lambda p: _mt(p) in ("rotate", "distance")
                        or (_mt(p) == "xyz" and _isnum(p.get("rotate")) is not False)),
        _choice("from_mc", "Mate connector to move from", _connector_options, visible=lambda p: _mt(p) == "mates"),
        *_new_mc_fields("from_mc", lambda p: _mt(p) == "mates"),
        _choice("to_mc", "Mate connector to move to", _connector_options, visible=lambda p: _mt(p) == "mates"),
        *_new_mc_fields("to_mc", lambda p: _mt(p) == "mates"),
        # Scale: upstream's own type (about a point), and the fork's scale in Translate by XYZ (about `center`)
        _num("scale", "Scale", unit="", visible=lambda p: _mt(p) in ("scale", "xyz"), minimum=1e-9),
        _sel("about_sel", "About this point (none: the origin)", {"vertex"}, multi=False,
             visible=lambda p: _mt(p) == "scale"),
        _sel("center", "Scale about (vertex, default the origin)", {"vertex"}, multi=False,
             visible=lambda p: _mt(p) == "xyz" and _isnum(p.get("scale")) is not False
             and p.get("scale") not in (None, "", 1, 1.0, "1")),
        _flip("flip", "Opposite direction", inline="type", visible=lambda p: _mt(p) in ("line", "distance", "rotate",
                                                                                         "mates")),
        _check("copy", "Keep the original (make a copy)", visible=lambda p: _mt(p) != "copy"),
    ],
    "thread": [
        _sel("faces", "Round faces to thread (holes or shafts)", {"face"}),
        _choice("size", "Size", [("auto", "Automatic (from the diameter)")] + [(x, x) for x in K.ISO_PITCH]
                + [("custom", "Custom")]),
        _num("major", "Major diameter", visible=lambda p: p.get("size") == "custom", minimum=1e-3),
        _num("pitch", "Pitch", visible=lambda p: p.get("size") == "custom", minimum=1e-3),
        _choice("length_mode", "Length", [("full", "Whole face"), ("length", "Set length")]),
        _num("length", "Thread length", visible=lambda p: p.get("length_mode") == "length", minimum=1e-3),
        _choice("profile", "Thread angle", F.THREAD_PROFILES),
        _num("angle", "Angle", unit="deg", visible=lambda p: p.get("profile") == "custom", minimum=20),
        dict(_num("starts", "Number of starts", unit="", minimum=1), int=True),
        _check("left_hand", "Left-hand thread"),
        _choice("fit", "Print fit", F.THREAD_FITS),
        _num("clearance", "Clearance", visible=lambda p: p.get("fit", "custom") == "custom", minimum=0),
        _check("lead_in", "Lead-in chamfer at open ends"),
        {"t": "info", "key": "_info", "text": lambda p: _thread_info(p)},
    ],
    "constrained_surface": [
        _sel("points", "Points it goes through", {"vertex"}),
        _sel("parts", "…or parts (all their vertices — a point cloud or scan)", {"part"}),
        _num("tolerance", "Tolerance (furthest a point may be)", minimum=1e-6),
        _segments("surface_op", SURFACE_OPS, "new"),
    ],
    "helix": [
        _sel("base", "Circle edge, cylinder or axis (optional)", {"edge", "face", "axis"}, multi=False),
        _choice("axis_std", "…or world axis", [("X", "X axis"), ("Y", "Y axis"), ("Z", "Z axis")],
                visible=lambda p: not p.get("base")),
        _num("radius", "Radius", minimum=1e-6,
             visible=lambda p: not p.get("base") or p["base"][0][0] == "axis"),
        _choice("mode", "Size by", _mf().HELIX_MODES),
        _num("turns", "Turns", unit="", minimum=1e-6, visible=lambda p: p.get("mode", "turns_pitch") != "height_pitch"),
        _num("pitch", "Pitch (rise per turn)", minimum=1e-6,
             visible=lambda p: p.get("mode", "turns_pitch") != "height_turns"),
        _num("height", "Height", minimum=1e-6, visible=lambda p: p.get("mode", "turns_pitch") != "turns_pitch"),
        _num("start_angle", "Start angle", unit="deg"),
        _check("left_hand", "Left-handed (turns anticlockwise)"),
        _flip("flip", "Direction"),
    ],
    "compound": [
        _sel("parts", "Solid parts (none: all)", {"part"}),
        _check("glue", "Glue faces — touching solids share their faces"),
        _num("tolerance", "Glue tolerance (0 = exact)", visible=lambda p: p.get("glue", True), minimum=0),
        {"t": "info", "key": "_info", "text": lambda p: (
            "One part whose solids share the faces where they touch (a conformal mesh across them). "
            "Right-click the part ▸ Shape info to see the counts. Export as BREP to keep the shared faces "
            "(FreeShape's STEP export doesn't keep them yet).") if p.get("glue", True) else
            "One part holding the solids as they are; touching faces are not shared."},
    ],
    "explode_part": [
        _sel("parts", "Parts to explode", {"part"}),
        _choice("what", "Explode into", [("solid", "Solids"), ("face", "Faces (as surfaces)"),
                                         ("edge", "Edges (as curves)")]),
        _check("keep", "Keep the original part"),
        {"t": "info", "key": "_info", "text": lambda p: {
            "solid": "Each solid becomes a part of its own — e.g. a compound back into its solids.",
            "face": "Each face becomes a surface part.",
            "edge": "Each edge becomes a curve part."}.get(p.get("what", "solid"), "")},
    ],
    "bounding_box": [
        _sel("parts", "Parts to box (none: all)", {"part"}),
        _num("clearance", "Clearance all round", minimum=0),
    ],
    "measure_value": [
        {"t": "text", "key": "name", "label": "Name   #", "placeholder": "e.g. gap"},
        _choice("mtype", "Type", _mv().TYPES),
        {"t": "text", "key": "expr", "label": "Value", "placeholder": "e.g. 25, 1 m or #a * 2", "expr": True,
         "visible": lambda p: p.get("mtype") in _mv().FIXED},
        _choice("unit", "Unit", _mv().LENGTH_UNITS, visible=lambda p: p.get("mtype") == "fixed_length"),
        _choice("aunit", "Unit", _mv().ANGLE_UNITS, visible=lambda p: p.get("mtype") == "fixed_angle"),
        _sel("ray", "Ray (sketch line or edge from its start, round edge, cylinder)", {"axis", "face"},
             multi=False, visible=lambda p: p.get("mtype") == "ray"),
        _sel("entities", "Entities", {"vertex", "edge", "face", "part", "plane", "region", "sketch_line"},
             visible=lambda p: p.get("mtype") not in _mv().FIXED),
        _choice("method", "Measure method", _mv().METHODS, visible=lambda p: p.get("mtype", "distance") == "distance"),
        _choice("component", "Value", _mv().COMPONENTS, visible=lambda p: p.get("mtype", "distance") == "distance"),
        _num("ray_offset", "Ray origin offset", visible=lambda p: p.get("mtype") == "ray"),
        _flip("ray_flip", "Opposite direction", inline="ray_offset", visible=lambda p: p.get("mtype") == "ray"),
        _check("ray_closest", "Closest", visible=lambda p: p.get("mtype") == "ray"),
        _check("ray_box", "Box intersection",
               visible=lambda p: p.get("mtype") == "ray" and not p.get("ray_closest", True)),
        _num("ray_index", "Intersection index (negative: from the far end)", unit="",
             visible=lambda p: p.get("mtype") == "ray" and not p.get("ray_closest", True)),
        _check("flip_angle", "Flip angle", visible=lambda p: p.get("mtype") == "angle"),
        _choice("count_mode", "Count", _mv().COUNT_MODES, visible=lambda p: p.get("mtype") == "count"),
        _choice("coord_type", "Coordinate type", _mv().COORD_TYPES, visible=lambda p: p.get("mtype") == "coordinate"),
        _sel("frame", "Coordinate system (a plane) / direction", {"plane", "axis"}, multi=False,
             visible=lambda p: (p.get("mtype") == "coordinate" and p.get("coord_type", "global") != "global")
             or p.get("mtype") in ("size", "inertia")),
        _choice("axis_c", "Axis", _mv().AXIS_COMPONENTS,
                visible=lambda p: p.get("mtype") in ("centroid", "size", "inertia")
                or (p.get("mtype") == "coordinate" and p.get("coord_type", "global") != "along")),
        _num("density", "Density", unit="g/cm³", visible=lambda p: p.get("mtype") == "inertia", minimum=0),
        {**_num("round_to", "Round to a multiple of (0 = don't)", minimum=0,
                visible=lambda p: p.get("mtype") not in _mv().FIXED), "dims": "any"},
        _check("hide_preview", "Hide preview", visible=lambda p: p.get("mtype") not in _mv().FIXED),
        {"t": "info", "key": "_info", "text": lambda p: _variable_info(p)},
    ],
    "mate_connector": [
        {"t": "text", "key": "name", "label": "Name", "placeholder": "e.g. Hinge pin"},
        _sel("element", "Face, edge or sketch geometry (hover for snap points)", {"element"}, multi=False),
        {"t": "owner_part", "key": "owner", "label": "Owner part"},
        _check("flip", "Flip (reverse the Z axis)"),
    ],
    "variable": [
        {"t": "text", "key": "name", "label": "Name   #", "placeholder": "e.g. wall"},
        {"t": "text", "key": "expr", "label": "Value", "placeholder": "e.g. 3 or #wall * 2", "expr": True},
    ],
    "variable_studio_ref": [
        {"t": "variable_document", "key": "source", "label": "Document"},
        {"t": "studio_choice", "key": "source", "label": "Variable Studio"},
        {"t": "studio_names", "key": "names", "label": "Variables"},
    ],
    # Derived: one row per control group, top to bottom. Add a row here and a `_make_derived_*` builder below.
    #   Document chooser and Version pin: before `derived_source` (they decide which Part Studio list it shows).
    #   Parts, Sketches and Mate connectors tick lists: the tabs of the one `derived_tabs` row. Add a tick list
    #   by adding its spec to "tabs".
    #   Location and Placement base: after that.
    "derived": [
        {"t": "derived_document", "key": "source", "label": "Document"},
        {"t": "derived_source", "key": "source", "label": "Part Studio"},
        {"t": "derived_tabs", "tabs": [
            {"t": "derived_checks", "key": "parts", "label": "Parts"},
            {"t": "derived_checks", "key": "sketches", "label": "Sketches"},
            {"t": "derived_connectors", "key": "connectors", "label": "Mate connectors"},
        ]},
        {"t": "derived_location", "key": "placement", "label": "Location"},
        {"t": "derived_base", "key": "placement", "label": "Placement base"},
    ],
    "hole": [
        {"t": "sketch_choice", "key": "sketch", "label": "Whole sketch"},
        _sel("points", "Hole points — sketch points or circle centres, from any sketches", {"sketch_vertex"}),
        _sel("flip_points", "Drill these the other way (pick their points)", {"sketch_vertex"},
             visible=lambda p: bool(p.get("sketch") or p.get("points"))),
        _sel("scope", "Parts to drill (none: all)", {"part"}),
        _choice("standard", "Standard", [("clearance", "ISO clearance"), ("tapped", "ISO tapped"),
                                         ("custom", "Custom size"), ("sketch", "Size of the sketch circles")]),
        _choice("size", "Size", [(x, x) for x in F.HOLE_SIZES],
                visible=lambda p: p.get("standard") not in ("custom", "sketch")),
        _choice("fit", "Fit", [("close", N_("Close", "hole fit")), ("normal", N_("Normal", "hole fit")),
                               ("loose", "Loose")],
                visible=lambda p: p.get("standard") == "clearance"),
        _num("diameter", "Hole diameter", minimum=1e-6, visible=lambda p: p.get("standard") == "custom"),
        _choice("style", "Hole style", [("simple", "Simple"), ("counterbore", "Counterbore"),
                                        ("countersink", "Countersink")]),
        _check("own_dims", "Own counterbore / countersink size",
               visible=lambda p: p.get("style", "simple") != "simple" and p.get("standard") in ("clearance", "tapped")),
        _num("counterbore_dia", "Counterbore diameter", visible=lambda p: p.get("style") == "counterbore" and _own(p)),
        _num("counterbore_depth", "Counterbore depth", visible=lambda p: p.get("style") == "counterbore" and _own(p)),
        _num("countersink_dia", "Countersink diameter", visible=lambda p: p.get("style") == "countersink" and _own(p)),
        _num("countersink_angle", "Countersink angle", unit="deg", minimum=1.0,
             visible=lambda p: p.get("style") == "countersink"),
        _check("model_thread", "Model the thread (real geometry — slower)", visible=lambda p: p.get("standard") == "tapped"),
        _num("thread_clearance", "Print clearance", visible=lambda p: p.get("standard") == "tapped" and p.get("model_thread")),
        _check("left_hand", "Left-hand thread", visible=lambda p: p.get("standard") == "tapped" and p.get("model_thread")),
        _choice("end", "Termination", [("through", "Through all"), ("blind", "Blind"), ("up_to_next", "Up to next"),
                                       ("up_to_face", "Up to face"), ("up_to_vertex", "Up to vertex")]),
        _num("depth", "Hole depth", visible=lambda p: p.get("end") == "blind"),
        _sel("upto_face", "Face or plane to go up to", {"face", "plane"}, multi=False,
             visible=lambda p: p.get("end") == "up_to_face"),
        _sel("upto_vertex", "Vertex to go up to", {"vertex"}, multi=False,
             visible=lambda p: p.get("end") == "up_to_vertex"),
        _num("offset", "Stop short by", visible=lambda p: p.get("end") in ("up_to_face", "up_to_vertex")),
        _check("start_from_sketch", "Start from the sketch plane"),
        _check("tip", "Drill point (118°)", visible=lambda p: p.get("end") != "through"),
        _choice("nut", "Nut pocket", F.NUT_TYPES),
        _check("nut_own", "Own nut size", visible=lambda p: _nut(p) and p.get("standard") in ("clearance", "tapped")),
        _num("nut_width", "Nut width across flats", minimum=1e-6, visible=lambda p: _nut(p) and _nut_own(p)),
        _num("nut_thickness", "Nut thickness", minimum=1e-6, visible=lambda p: _nut(p) and _nut_own(p)),
        _num("nut_clearance", "Nut clearance", minimum=0, visible=_nut),
        _choice("nut_from", "Measured from", [("end", "Hole's far end"), ("start", "Hole's start")], visible=_nut),
        _num("nut_offset", "Nut offset", minimum=0, visible=_nut),
        _choice("nut_depth_mode", "Pocket depth", [("nut", "Nut thickness"), ("blind", "Set depth"),
                                                   ("through", "Out to the face")], visible=_nut),
        _num("nut_depth", "Depth", minimum=1e-6,
             visible=lambda p: _nut(p) and p.get("nut_depth_mode") == "blind"),
        _num("nut_angle", "Turn the nut", unit="deg", visible=_nut),
        {"t": "info", "key": "_info", "text": lambda p: _hole_info(p)},
    ],
})


def _frame_schemas():
    """Frame, Frame trim, Gusset, End cap, Tag profile and Cut list (ui/frames_ui.py, which imports Qt: call it only
    where Qt is loaded; SCHEMAS does so itself)."""
    from .ui import frames_ui
    return frames_ui.schemas(_num, _choice, _check, _flip, _sel, _segments)


def _frame_corner_boxes():
    """The Frame dialogs' corner boxes (ui/frames_ui.py; Qt)."""
    from .ui import frames_ui
    return frames_ui.CORNER_BOXES


def params_to_fields(ftype, p):
    """Selection-field contents for a feature's params."""
    f = {}
    if ftype.startswith("plugin:"):
        from . import plugins
        for spec in plugins.dialog_schema(ftype):
            if spec["t"] == "sel":
                f[spec["key"]] = [tuple(it) for it in p.get(spec["key"]) or []]
        return f
    if ftype in PAIR_FEATURES:
        for spec in SCHEMAS.get(ftype, []):
            if spec["t"] == "sel" and spec["key"] != "scope":
                f[spec["key"]] = [tuple(it) for it in p.get(spec["key"]) or []]
        f["scope"] = [("part", i) for i in p.get("scope") or []]
    if ftype in ("mirror", "linear_pattern", "circular_pattern", "curve_pattern", "point_pattern"):
        f["features"] = [("feature", i) for i in p.get("features", [])]
        f["faces"] = [("face", r) for r in p.get("faces", []) or []]
    if ftype == "extrude":
        d = p.get("direction") or {}
        f["dir_sel"] = [("axis", d)] if d else []
    if ftype == "hole":
        f["points"] = [("vertex", r) for r in p.get("points") or []]
        f["flip_points"] = [("vertex", r) for r in p.get("flip_points") or []]
    if ftype in ("extrude", "revolve", "hole"):
        for pre, key in (("upto", "up_to"), ("upto2", "up_to2")):
            u = p.get(key) or {}
            f[pre + "_face"] = [(u["kind"], u["ref"])] if u.get("kind") in ("face", "plane") else []
            f[pre + "_vertex"] = [("vertex", u["ref"])] if u.get("kind") == "vertex" else []
            f[pre + "_part"] = [("part", u["id"])] if u.get("kind") == "part" else []
    if ftype in SCOPE_FEATURES + ("boundary_surface", "mirror", "linear_pattern", "circular_pattern",
                                  "curve_pattern", "point_pattern", "hole", "thicken", "fill", "enclose"):
        f["scope"] = [("part", i) for i in p.get("scope") or []]
    if ftype in ("extrude", "revolve", "sweep"):
        f["profiles"] = [("region", r) for r in p.get("regions", [])] + [("face", r) for r in p.get("faces", [])]
    if ftype in ("extrude", "revolve", "sweep", "loft"):
        f["curves"] = [("path", r) for r in p.get("curves", []) or []]
    if ftype in ("sm_base", "sm_tab"):
        f["profiles"] = [("region", r) for r in p.get("regions", [])]
    if ftype in ("sm_flange", "sm_hem", "sm_jog"):
        f["edges"] = [("edge", r) for r in p.get("edges", [])]
    if ftype == "sm_convert":
        f["faces"] = [("face", r) for r in p.get("faces", [])]
    if ftype in ("sweep", "loft"):
        f["path"] = [("path", r) for r in p.get("path", []) or []]
    if ftype == "sweep":
        d = p.get("lock_dir") or {}
        f["lock_dir"] = [("axis", d)] if d and d.get("kind") != "std" else []
        f["support_sel"] = [("face", r) for r in p.get("support", []) or []]
        f["guide_sel"] = [("path", r) for r in p.get("guide", []) or []]
    if ftype == "rib":
        f["path"] = [("path", r) for r in p.get("path", [])]
        f["parts"] = [("part", i) for i in p.get("parts", [])]
    if ftype == "loft":
        f["profiles"] = [(it["kind"], it["ref"]) for it in p.get("profiles", [])]
        f["guides"] = [("path", g[0]) if len(g) == 1 else ("group", list(g)) for g in p.get("guides") or [] if g]
        for end in ("start", "end"):
            refs = p[f"{end}_faces"] if f"{end}_faces" in p else (p.get(end) or {}).get("faces")
            f[f"{end}_faces"] = [("face", r) for r in refs or []]
    if ftype == "draft":
        f["faces"] = [("face", r) for r in p.get("faces", [])]
        f["neutral_sel"] = [("plane", p["neutral"])] if p.get("neutral") else []
    if ftype in ("split", "move", "delete_part"):
        f["parts"] = [("part", i) for i in p.get("parts", [])]
    if ftype == "mate_connector":
        ref = p.get("ref")
        f["element"] = [(p.get("kind", "face"), ref)] if ref and not ref.get("origin") else []
    if ftype == "split":
        f["tools"] = [_split_item(t) for t in F.split_tools(p)]
        f["faces"] = [("face", r) for r in p.get("faces") or []]
    if ftype == "move":
        a = p.get("axis") or {}
        f["axis_sel"] = [("axis", a)] if a and a.get("kind") not in ("std", "mate_connector") else []
        f["center"] = [("vertex", p["center"])] if p.get("center") else []
        for key, fk in (("from_point", "from_sel"), ("to_point", "to_sel"), ("about", "about_sel")):
            f[fk] = [("vertex", p[key])] if p.get(key) else []
        f["line_sel"], f["line_to_sel"] = [], []
        if p.get("type") == "line":
            if f["axis_sel"]:
                f["line_sel"] = list(f["axis_sel"])
            elif p.get("from_point"):
                f["line_sel"] = [("vertex", p["from_point"])]
                f["line_to_sel"] = [("vertex", p["to_point"])] if p.get("to_point") else []
    if ftype == "revolve":
        ax = p.get("axis") or {}
        f["axis_sel"] = [("axis", ax)] if ax and ax.get("kind") not in ("std", "mate_connector") else []
    if ftype in ("fillet", "chamfer"):
        f["edges"] = [("edge", r) for r in p.get("edges", [])]
    if ftype == "fillet":
        rows = p.get("vertex_radii") or []
        f["vertices"] = [("vertex", e["vertex"]) for e in rows]
        f["vertices_numbers"] = [None if e.get("radius") == p.get("radius") else e.get("radius") for e in rows]
    if ftype in ("shell", "thread", "delete_face", "move_face", "offset_surface"):
        f["faces"] = [("face", r) for r in p.get("faces", [])]
    if ftype == "thicken":              # one field holds faces and surface parts
        f["faces"] = [("face", r) for r in p.get("faces", [])] + [("part", i) for i in p.get("parts", [])]
    if ftype == "fill":                 # one field holds model edges and sketch curves; guides are vertices
        f["edges"] = [_fill_item(e) for e in p.get("edges", [])]
        f["guides"] = [("vertex", r) for r in p.get("guides", [])]
    if ftype == "enclose":              # one field holds parts, faces and planes, one entity each
        f["entities"] = [(e["kind"], e["ref"]) for e in p.get("entities", [])]
    if ftype == "plane":
        f["refs_sel"] = [(k, r) for k, r in F.plane_items(p)]
    if ftype == "axis":
        f["refs_sel"] = [(k, r) for k, r in F.axis_items(p)]
    if ftype == "canvas":
        pl = p.get("plane") or {}
        f["plane_sel"] = [("plane", pl)] if pl.get("kind") in ("std", "plane") or (pl.get("kind") == "face"
                                                                                     and pl.get("face")) else []
    if ftype == "mirror":
        f["parts"] = [("part", i) for i in p.get("parts", [])]
        f["plane_sel"] = [("plane", p["plane"])] if p.get("plane") else []
    if ftype == "linear_pattern":
        f["parts"] = [("part", i) for i in p.get("parts", [])]
        d = p.get("direction") or {}
        f["dir_sel"] = [("axis", d)] if d and d.get("kind") != "std" else []
        d2 = _linear_dir2(p) or {}
        f["dir2_sel"] = [("axis", d2)] if d2 and d2.get("kind") != "std" else []
    if ftype in ("curve_pattern", "point_pattern"):
        f["parts"] = [("part", i) for i in p.get("parts", [])]
        f["path"] = [("path", r) for r in p.get("path", []) or []]
        f["locations"] = [("vertex", r) for r in p.get("locations", []) or []]
        f["reference_sel"] = [("vertex", p["reference"])] if p.get("reference") else []
    if ftype == "circular_pattern":
        f["parts"] = [("part", i) for i in p.get("parts", [])]
        a = p.get("axis") or {}
        f["axis_sel"] = [("axis", a)] if a and a.get("kind") not in ("std", "mate_connector") else []
    if ftype == "boolean":
        f["tools"] = [("part", i) for i in p.get("tools", [])]
        f["targets"] = [("part", i) for i in p.get("targets", [])]
        f["offset_faces"] = [("face", r) for r in p.get("offset_faces", [])]
    for slot in MC_SLOTS.get(ftype, ()):
        on = _new_mc(p, slot).get("on") or {}
        f[f"{slot}_mc_sel"] = [(on["kind"], on["ref"])] if on.get("kind") else []
    return f


def _linear_dir2(p):
    """A Linear pattern's second direction ref: the fork's `dir2` when its `dir2_on` turned it on (and upstream's
    `second` did not), else upstream's `direction2` (or `dir2`)."""
    if p.get("dir2_on") and not p.get("second"):
        return p.get("dir2") or p.get("direction2")
    return p.get("direction2") or p.get("dir2")


def _canvas_plane(item):
    """The `plane` param of a Canvas for a picked plane or flat face. A face is stored as the face reference alone:
    the origin and x direction a pick carries are left out, so the canvas follows the face when it moves (I12.1)."""
    kind, ref = item
    if kind == "face":
        return {"kind": "face", "face": ref}
    if isinstance(ref, dict) and ref.get("kind") == "face":
        return {"kind": "face", "face": ref["face"]}
    return ref


def canvas_partner(p, key, value):
    """With Keep aspect ratio on, setting `key` (width or height) to the number `value` sets the other one: it keeps
    the ratio the two have in `p`. (other key, its new value), or None when nothing follows: keep_aspect off, `key`
    not a size, or a size that is not a positive number yet."""
    if key not in ("width", "height") or not p.get("keep_aspect", True):
        return None
    other = "height" if key == "width" else "width"
    mine, theirs = p.get(key), p.get(other)
    if any(isinstance(v, bool) or not isinstance(v, (int, float)) or not v > 0 for v in (mine, theirs, value)):
        return None
    return other, float(theirs) * float(value) / float(mine)


def _keep(p, key, value):
    """p[key] = value, unless the value is empty and p has no such key (a file from before the key existed stays as
    it was saved)."""
    if value or key in p:
        p[key] = value


def fields_to_params(ftype, fields, p):
    if ftype.startswith("plugin:"):
        from . import plugins
        for spec in plugins.dialog_schema(ftype):
            if spec["t"] == "sel":
                p[spec["key"]] = [[k, r] for k, r in fields.get(spec["key"], [])]
        return
    if ftype in PAIR_FEATURES:
        for spec in SCHEMAS.get(ftype, []):
            if spec["t"] == "sel" and spec["key"] != "scope":
                p[spec["key"]] = [[k, r] for k, r in fields.get(spec["key"], [])]
    # Merge scope: the fork's features save a list (empty: every part it touches), upstream's None for none
    if ftype in SCOPE_FEATURES:
        p["scope"] = [r for k, r in fields.get("scope", [])]
    elif ftype in PAIR_FEATURES + ("mirror", "linear_pattern", "circular_pattern", "curve_pattern", "point_pattern",
                                   "hole") and "scope" in fields:
        p["scope"] = [r for k, r in fields.get("scope", []) if k == "part"] or None
    if ftype in ("sm_base", "sm_tab"):
        p["regions"] = [r for k, r in fields.get("profiles", []) if k == "region"]
    if ftype in ("sm_flange", "sm_hem", "sm_jog"):
        p["edges"] = [r for k, r in fields.get("edges", []) if k == "edge"]
    if ftype == "sm_convert":
        p["faces"] = [r for k, r in fields.get("faces", []) if k == "face"]
    if ftype in ("mirror", "linear_pattern", "circular_pattern", "curve_pattern", "point_pattern"):
        p["features"] = [r for k, r in fields.get("features", []) if k == "feature"]
        _keep(p, "faces", [r for k, r in fields.get("faces", []) if k == "face"])
    if ftype == "extrude":
        sel = [r for k, r in fields.get("dir_sel", []) if k == "axis"]
        _keep(p, "direction", sel[0] if sel else None)
    if ftype == "hole":
        p["points"] = [r for k, r in fields.get("points", []) if k == "vertex"]
        p["flip_points"] = [r for k, r in fields.get("flip_points", []) if k == "vertex"]
    if ftype in ("extrude", "revolve", "hole"):
        for pre, endkey, key in (("upto", "end", "up_to"), ("upto2", "end2", "up_to2")):
            fk = {"up_to_face": pre + "_face", "up_to_vertex": pre + "_vertex",
                  "up_to_part": pre + "_part"}.get(p.get(endkey))
            sel = fields.get(fk, []) if fk else []
            if sel:
                k, r = sel[0]
                p[key] = {"kind": "part", "id": r} if k == "part" else {"kind": k, "ref": r}
            else:
                p.pop(key, None)             # no target picked, or an end that has none: keep no stale reference
    if ftype in ("extrude", "revolve", "sweep"):
        p["regions"] = [r for k, r in fields.get("profiles", []) if k == "region"]
        p["faces"] = [r for k, r in fields.get("profiles", []) if k == "face"]
    if ftype in ("extrude", "revolve", "sweep", "loft"):
        _keep(p, "curves", [r for k, r in fields.get("curves", [])])    # (a solid fork feature saves no curves key)
    if ftype in ("sweep", "loft"):
        _keep(p, "path", [r for k, r in fields.get("path", [])])
    if ftype == "sweep":
        p["path"] = [r for k, r in fields.get("path", [])]
        lock = [r for k, r in fields.get("lock_dir", [])]
        if p.get("control") == "lock" and lock:
            p["lock_dir"] = lock[0]
        else:
            p.pop("lock_dir", None)
        if not p.get("control"):
            p.pop("control", None)           # None saves no key
        _keep(p, "support", [r for k, r in fields.get("support_sel", [])])
        _keep(p, "guide", [r for k, r in fields.get("guide_sel", [])])
    if ftype == "rib":
        p["path"] = [r for k, r in fields.get("path", [])]
        p["parts"] = [r for k, r in fields.get("parts", [])]
    if ftype == "loft":
        p["profiles"] = [{"kind": k, "ref": r} for k, r in fields.get("profiles", [])]
        p["guides"] = [list(r) if k == "group" else [r] for k, r in fields.get("guides", [])]
        for end in ("start", "end"):
            p[f"{end}_faces"] = [r for k, r in fields.get(f"{end}_faces", []) if k == "face"]
        _loft_fold(p)
    if ftype == "draft":
        p["faces"] = [r for k, r in fields.get("faces", [])]
        sel = fields.get("neutral_sel", [])
        p["neutral"] = sel[0][1] if sel else {"kind": "std", "name": "Top"}
    if ftype in ("split", "move", "delete_part"):
        p["parts"] = [r for k, r in fields.get("parts", [])]
    if ftype == "mate_connector" and "element" in fields:
        sel = fields["element"]
        if sel:
            p["kind"], p["ref"] = sel[0]
        elif not (p.get("ref") or {}).get("origin"):
            p.update(ref=None, click=None, snap=None, x_ref=None)
    if ftype == "split":
        _keep(p, "faces", [r for k, r in fields.get("faces", []) if k == "face"])
        old = list(F.split_tools(p))
        tools = []
        for k, r in fields.get("tools", []):
            k = "surface" if k == "part" else k           # a part pick is a surface part
            prev = next((t for t in old if t["kind"] == k and _same((k, t["ref"]), (k, r))), None)
            if prev is not None:
                old.remove(prev)
            tool = {"kind": k, "ref": r, "both": prev.get("both", True) if prev else True,
                    "flip": prev.get("flip", False) if prev else False}
            if prev is not None and prev.get("trim"):
                tool["trim"] = True
            tools.append(tool)
        p["tools"] = tools
        p.pop("plane", None)                      # an older split's single plane is now its first tool
        p.pop("keep", None)
    if ftype == "move":
        sel = fields.get("axis_sel", [])
        if sel:
            p["axis"] = sel[0][1]
            p["axis_std"] = ""
        else:
            p["axis"] = _axis_choice_ref(p.get("axis_std"), "X" if p.get("type") == "distance" else "Z")
        sel = fields.get("center", [])
        if sel:
            p["center"] = sel[0][1]
        else:
            p.pop("center", None)
        for key, fk in (("from_point", "from_sel"), ("to_point", "to_sel"), ("about", "about_sel")):
            if fk in fields:
                s_ = fields.get(fk) or []
                p[key] = s_[0][1] if s_ else None
        if p.get("type") == "line" and "line_sel" in fields:
            first, to = fields.get("line_sel") or [], fields.get("line_to_sel") or []
            if first and first[0][0] == "axis":
                p["axis"], p["axis_std"] = first[0][1], ""
                p["from_point"] = p["to_point"] = None
            else:
                p["axis"] = None
                p["from_point"] = first[0][1] if first else None
                p["to_point"] = to[0][1] if first and to else None
    if ftype == "revolve":
        sel = fields.get("axis_sel", [])
        if sel:
            p["axis"] = sel[0][1]
            p["axis_std"] = ""
        else:
            p["axis"] = _axis_choice_ref(p.get("axis_std"))
    if ftype in ("fillet", "chamfer"):
        p["edges"] = [r for k, r in fields.get("edges", [])]
    if ftype == "fillet" and "vertices" in fields:
        if p.get("fillet_type") == "variable":      # an empty number follows the default radius
            nums = list(fields.get("vertices_numbers") or [])
            nums += [None] * (len(fields["vertices"]) - len(nums))
            p["vertex_radii"] = [{"vertex": r, "radius": p.get("radius", 1.0) if n is None else n}
                                 for (k, r), n in zip(fields["vertices"], nums)]
        else:                                       # a constant fillet saves what it always did
            p.pop("vertex_radii", None)
            if p.get("fillet_type") == "constant":
                p.pop("fillet_type")
    if ftype in ("shell", "thread", "delete_face", "move_face", "offset_surface"):
        p["faces"] = [r for k, r in fields.get("faces", [])]
    if ftype == "thicken":
        p["faces"] = [r for k, r in fields.get("faces", []) if k == "face"]
        p["parts"] = [r for k, r in fields.get("faces", []) if k == "part"]
        p["scope"] = [r for k, r in fields.get("scope", [])]
    if ftype == "fill":                 # the continuity of an edge that stays in the list is kept
        old = list(p.get("edges") or [])
        out = []
        for k, r in fields.get("edges", []):
            prev = next((e for e in old if _same(_fill_item(e), (k, r))), None)
            if prev is not None:
                old.remove(prev)
            out.append(_fill_edge(k, r, prev))
        p["edges"] = out
        p["guides"] = [r for k, r in fields.get("guides", [])]
        p["scope"] = [r for k, r in fields.get("scope", [])]
    if ftype == "enclose":
        p["entities"] = [{"kind": k, "ref": r} for k, r in fields.get("entities", [])]
        p["scope"] = [r for k, r in fields.get("scope", [])]
    if ftype == "plane":
        p["refs"] = [{"k": k, "ref": r} for k, r in fields.get("refs_sel", [])]
        p.pop("ref", None)
    if ftype == "axis":
        p["refs"] = [{"k": k, "ref": r} for k, r in fields.get("refs_sel", [])]
        if not any(k == "face" for k, _ in fields.get("refs_sel", [])):
            p["click"] = None                # the click belongs to a picked face
    if ftype in ("mirror", "linear_pattern", "circular_pattern", "curve_pattern", "point_pattern"):
        p["parts"] = [r for k, r in fields.get("parts", [])]
    if ftype == "canvas":
        sel = fields.get("plane_sel", [])
        p["plane"] = _canvas_plane(sel[0]) if sel else {"kind": "std", "name": "Top"}
    if ftype == "mirror":
        sel = fields.get("plane_sel", [])
        p["plane"] = sel[0][1] if sel else {"kind": "std", "name": "Right"}
    if ftype == "linear_pattern":
        sel = fields.get("dir_sel", [])
        if sel:
            p["direction"] = sel[0][1]
            p["dir_std"] = ""
        else:
            p["direction"] = {"kind": "std", "name": p.get("dir_std") or "X"}
        sel2 = fields.get("dir2_sel", [])
        if sel2:
            d2 = sel2[0][1]
            p["dir2_std"] = ""
        else:
            d2 = {"kind": "std", "name": p.get("dir2_std") or "Y"}
        # upstream's runner reads direction2 (or dir2), the fork's dir2: write the one(s) the pattern uses
        if "direction2" in p or not p.get("dir2_on"):
            p["direction2"] = d2
        if "dir2" in p or p.get("dir2_on"):
            p["dir2"] = d2
    if ftype == "circular_pattern":
        sel = fields.get("axis_sel", [])
        if sel:
            p["axis"] = sel[0][1]
            p["axis_std"] = ""
        else:
            p["axis"] = _axis_choice_ref(p.get("axis_std"), "Z")
    if ftype == "curve_pattern":
        p["path"] = [r for k, r in fields.get("path", [])]
    if ftype == "point_pattern":
        p["locations"] = [r for k, r in fields.get("locations", []) if k == "vertex"]
        sel = fields.get("reference_sel", [])
        p["reference"] = sel[0][1] if sel else None
    if ftype == "boolean":
        p["tools"] = [r for k, r in fields.get("tools", [])]
        p["targets"] = [r for k, r in fields.get("targets", [])]
        _keep(p, "offset_faces", [r for k, r in fields.get("offset_faces", []) if k == "face"])
    if ftype in MC_SLOTS:
        _new_mc_params(ftype, fields, p)


# ---------------------------------------------------------------------- the schema as plain data

STANDARD_KINDS = ("num", "choice", "check", "sel", "ticks")   # the rows a generic client builds from the schema alone
SIMPLE_KINDS = ("ops", "info", "text")                  # also plain: segmented buttons, a read-only line, a text box


def _plain(v):
    """`v` as JSON-able data: tuples and sets become lists (sets sorted), nothing else changes."""
    if isinstance(v, (set, frozenset)):
        return sorted(_plain(x) for x in v)
    if isinstance(v, (list, tuple)):
        return [_plain(x) for x in v]
    if isinstance(v, dict):
        return {str(k): _plain(x) for k, x in v.items()}
    return v


def _schema_for(ftype, params):
    if ftype.startswith("plugin:"):
        from . import plugins
        return plugins.dialog_schema(ftype)
    key = F.front_kind({"type": ftype, "params": params}) or ftype
    return SCHEMAS.get(key, [])


def _call(fn, p, default):
    try:
        return fn(p)
    except Exception:
        return default


def _desktop_row(spec):
    """A row only the desktop dialog can run: a button calling a dialog method, or a note worked out from the open
    dialog (upstream's new-mate-connector place and Next point rows). `describe` leaves them out."""
    return spec.get("t") == "button" or bool(spec.get("dialog"))


def _row_kind(spec):
    """The kind a row is described as: upstream's direction arrow ("flip") is a tick box to a client."""
    return "check" if spec["t"] == "flip" else spec["t"]


def _options_of(spec, ctx):
    """The options of a choice or ops row. A function makes them from the model (mate connectors): `ctx` stands in
    for the desktop dialog it is called with (`_connector_options`)."""
    opts = spec.get("options") or []
    return list(_call(opts, ctx, []) if callable(opts) else opts)


def row_options(spec, state=None):
    """[(value, label), ...] of the choice or ops row `spec`, for a client with no desktop dialog. `state` is what
    `describe` takes: the model the feature is built on, or a stand-in with its `connectors`."""
    return _options_of(spec, SimpleNamespace(base_state=state))


def _describe_field(spec, p, ctx=None):
    kind = _row_kind(spec)
    vis = spec.get("visible")
    out = {"key": spec.get("key"), "kind": kind, "standard": kind in STANDARD_KINDS or kind in SIMPLE_KINDS,
           "visible": True if vis is None else bool(_call(vis, p, True))}
    if "label" in spec:
        out["label"] = spec["label"]
    if kind == "num":
        out.update(unit=spec.get("unit"), min=spec.get("min"), signed=bool(spec.get("signed")))
        if "max" in spec:
            out["max"] = spec["max"]
    elif kind in ("choice", "ops"):
        out["options"] = _plain(_options_of(spec, ctx))
        if "default" in spec:
            out["default"] = spec["default"]
    elif kind == "check":
        if "default" in spec:
            out["default"] = spec["default"]
        if spec["t"] == "flip":
            out.update(arrow=True, inline=spec.get("inline"))
    elif kind == "sel":
        out.update(want=sorted(spec.get("want") or ()), multi=bool(spec.get("multi", True)),
                   number=bool(spec.get("number")), list=bool(spec.get("list")), tip=spec.get("tip"))
    elif kind == "info":
        text = spec.get("text")
        out["text"] = _call(text, p, "") if callable(text) else (text or "")
    elif kind == "text":
        out.update(placeholder=spec.get("placeholder", ""), expr=bool(spec.get("expr")))
    return out


def describe(ftype, params, state=None):
    """The dialog of a feature type as plain JSON-able data, for the parameters `params`.

    {"type": ftype,
     "fields": [{"key", "kind", "standard", "visible", ...}, ...],     # in dialog order
     "custom": [key, ...]}                                             # keys of the hand-built rows, [] if none
    kind is "num" (unit, min, signed), "choice" and "ops" (options: [[value, label], ...]), "check", "sel"
    (want: sorted kinds, the strings of freeshape.picking.WANTED; multi, number, list, tip), "info" (text, evaluated
    for `params`), "text" (placeholder, expr) or, for a hand-built row, its own name (derived_source, split_tools,
    ...). `standard` is true for every kind named above; false for the hand-built ones, which carry only key, kind,
    standard, visible and label. `visible` is the row's visible rule evaluated for `params`. `state` is the
    ModelState the feature is built on: a choice made from the model (a Transform's mate connectors) lists its
    connectors. Upstream's direction arrow rows ("flip") are described as "check" with arrow=True and `inline`
    (the row it sits on); a check may carry `default` (its value when the param is absent). Rows only the desktop
    dialog runs (`_desktop_row`) are left out."""
    p = dict(params or {})
    ctx = SimpleNamespace(base_state=state)
    fields = [_describe_field(s, p, ctx) for s in _schema_for(ftype, p) if not _desktop_row(s)]
    return {"type": ftype, "fields": fields, "custom": [f["key"] for f in fields if not f["standard"]]}


def custom_feature_types():
    """The feature types in SCHEMAS with at least one hand-built row (a row the schema cannot describe fully), less
    the SERVED_TYPES: their server dialog describes every row with the standard kinds (derived_describe)."""
    return sorted(t for t, rows in SCHEMAS.items()
                  if t not in SERVED_TYPES and t not in FRAME_TYPES and any(_row_kind(r) not in STANDARD_KINDS
                                                   and _row_kind(r) not in SIMPLE_KINDS
                                                   for r in rows if not _desktop_row(r)))


def startable_feature_types():
    """The feature types a client can start a dialog for (I6.1): those with a schema that also make default
    parameters and have a label (SCHEMAS holds a stub or two that are not features yet), sorted. Python-feature and
    plugin types are never listed: the desktop adds them to SCHEMAS and FEATURE_LABELS when it loads them, so the
    answer would depend on what the process has imported. They are told apart by their type string. The Frame tools
    (FRAME_TYPES) are desktop only for the same reason: their rows are Qt's (ui/frames_ui.py), in SCHEMAS only in a
    process that has loaded PySide6, so a server and its engine worker would disagree."""
    from .plugins import is_plugin_type
    from .pyfeature.registry import is_python_type
    return sorted(t for t in SCHEMAS if t in F.FEATURE_LABELS and t not in FRAME_TYPES
                  and not is_python_type(t) and not is_plugin_type(t))


# ---------------------------------------------------------------------- Derived in the Browser client (I10.2)
# The desktop draws SCHEMAS["derived"] with its own widgets (freeshape/ui/dialogs.py `_make_derived_*`). The server's
# dialog describes the same rows with standard kinds, filled from the Document the dialog is on (a DerivedContext the
# session makes), and changes the params with the desktop's rules, in the desktop's order of keys, so a Derived made
# in the browser saves the bytes the desktop saves for the same choices. Only a source in this Document: another
# Document and a Version pin stay on the desktop.

SERVED_TYPES = ("derived", "mate_connector", "variable_studio_ref", "hole", "split", "fill")       # hand-built on the desktop, all standard rows in the server's dialog

DESKTOP_ONLY = "Desktop only for now"
# the desktop's notes, word for word (freeshape/ui/dialogs.py)
DERIVED_NO_SOURCE = "This Document has no other Part Studio to derive from."
DERIVED_PART_FIRST = "⚠ Tick part {part} first: a connector comes in with its part."
DERIVED_UNTICKED = "⚠ Connectors on a part you unticked were unticked too."
DERIVED_SCOPED = ("⚠ This Derived reads another Document or a Version of this one: change that on the desktop. "
                  "Choose a Part Studio here to read this Document instead.")
DERIVED_TICKS = ("parts", "sketches", "connectors")    # the params the source owns, cleared when it changes
DERIVED_GROUP = "derived_tabs"                          # the tick lists are the tabs of one row, as on the desktop
DERIVED_ACTIVE_CONFIG = "Active configuration"          # I1.8: no configuration named: the source's active one


class DerivedContext(NamedTuple):
    studios: list           # [(tab id, name)]: the other Part Studio tabs of this Document, in manifest order
    package: object         # what the source publishes (ProcessEngine.published: parts, sketches, connectors,
    #                         aliases, error), or None (no source, another Document, or not open)
    why: str                # why there is no package, "" when there is or no source is chosen
    locations: list         # [(connector id, name)]: this Part Studio's Mate connectors above the Derived
    configs: tuple = ()     # I1.8: the source's configuration names, in its order (none: no source, or it has none)


def _scoped(src):
    return bool(src.get("document") or src.get("version"))


def _published(ctx, key):
    """{id: label} of what the source publishes under `key` (parts, sketches, connectors), in its order."""
    pkg = ctx.package or {}
    if key == "connectors":
        names = {p["id"]: p["name"] for p in pkg.get("parts") or ()}
        return {c["id"]: f"{c['name']}  ({names.get(c['part'], c['part'])})" for c in pkg.get("connectors") or ()}
    return {x["id"]: x["name"] for x in pkg.get(key) or ()}


def _tick_options(ctx, key, ticked):
    """The rows of a tick list: what the source publishes, then each ticked id it no longer does (the desktop's)."""
    pub = _published(ctx, key)
    return [[i, label] for i, label in pub.items()] + [[i, f"{i}  (no longer published)"] for i in ticked
                                                       if i not in pub]


def _alias(ctx, pid):
    return ((ctx.package or {}).get("aliases") or {}).get(pid, pid)


def _connector_owner(ctx):
    """{connector id: the source part it is on, through the source's aliases} (the desktop's `owner`)."""
    return {c["id"]: _alias(ctx, c["part"]) for c in (ctx.package or {}).get("connectors") or ()}


def _part_ticked(ctx, params, cid, owner):
    return owner.get(cid) is None or owner[cid] in [_alias(ctx, i) for i in params.get("parts") or []]


def derived_note(params, ctx):
    """The note under the Part Studio chooser when nothing was just refused or unticked (the desktop's fill)."""
    src = params.get("source") or {}
    if _scoped(src):
        return DERIVED_SCOPED
    err = ctx.why or (ctx.package or {}).get("error") or ""
    if err:
        return "⚠ " + err
    return "" if ctx.studios else DERIVED_NO_SOURCE


def derived_describe(params, ctx, note=None):
    """The Derived dialog as describe() gives a dialog, every row a standard kind:
        document    choice: This Document; Another Document and A Version of this Document are listed with
                    `disabled` {value: "Desktop only for now"}
        source      choice of the other Part Studio tabs ("" none), `picker` "studio": a client may draw it as its
                    Part Studio list
        config      choice (I1.8): "" (the source's active configuration) or one of the source's configuration
                    names; shown when the source has configurations (or the stored source names one)
        _note       info: the desktop's note under the chooser (`note` when given, else derived_note)
        parts, sketches, connectors
                    ticks: `options` [[id, label], ...] of what the source publishes, `group` "derived_tabs" (the
                    three are the tabs of one row)
        location    choice: "" (not placed) or one of this Part Studio's Mate connectors above the Derived
        base        choice: "origin" or one of the ticked connectors; shown once a Location is chosen"""
    p = params or {}
    src = p.get("source") or {}
    place = p.get("placement") or {}

    def row(key, kind, label, **more):
        return {"key": key, "kind": kind, "standard": True, "visible": True, "label": label, **more}
    tab = src.get("tab")
    studios = [[t, n] for t, n in ctx.studios]
    if tab and (_scoped(src) or tab not in dict(ctx.studios)):
        suffix = DESKTOP_ONLY if _scoped(src) else "not in this Document"
        studios.append([tab, f"{src.get('studio_name') or tab} ({suffix})"])
    cfg = src.get("config") or ""
    cfgs = [[n, n] for n in ctx.configs]
    if cfg and cfg not in ctx.configs:
        cfgs.append([cfg, f"{cfg}  (not in this Part Studio)"])
    locs = [[c, n] for c, n in ctx.locations]
    want = place.get("location")
    if want and want not in dict(ctx.locations):
        locs.append([want, f"{want}  (not defined above this feature)"])
    ticked_c = list(p.get("connectors") or [])
    conns = dict(_tick_options(ctx, "connectors", ticked_c))
    fields = [
        row("document", "choice", "Document",
            options=[["this", "This Document"], ["other", "Another Document"], ["version", "A Version of this Document"]],
            disabled={"other": DESKTOP_ONLY, "version": DESKTOP_ONLY}),
        row("source", "choice", "Part Studio", options=[["", "— choose a Part Studio —"], *studios], picker="studio",
            disabled={tab: DESKTOP_ONLY} if tab and _scoped(src) else {}),
        row("config", "choice", "Configuration", options=[["", DERIVED_ACTIVE_CONFIG], *cfgs],
            visible=bool(cfgs) and not _scoped(src)),
        {"key": "_note", "kind": "info", "standard": True, "visible": True,
         "text": derived_note(p, ctx) if note is None else note},
        row("parts", "ticks", "Parts", options=_tick_options(ctx, "parts", p.get("parts") or []), group=DERIVED_GROUP),
        row("sketches", "ticks", "Sketches", options=_tick_options(ctx, "sketches", p.get("sketches") or []),
            group=DERIVED_GROUP),
        row("connectors", "ticks", "Mate connectors", options=_tick_options(ctx, "connectors", ticked_c),
            group=DERIVED_GROUP),
        row("location", "choice", "Location", options=[["", "— not placed —"], *locs]),
        row("base", "choice", "Placement base", options=[["origin", "Base origin"], *[[c, conns[c]] for c in ticked_c]]),
    ]
    fields[-2]["visible"] = len(locs) > 0           # nothing to place on: no row (the desktop's combo is then empty)
    fields[-1]["visible"] = bool(want)
    return {"type": "derived", "fields": fields, "custom": []}


def derived_values(params, ctx):
    """{key: {"value"}} of the Derived dialog's rows (what derived_describe's choices and tick lists show)."""
    p = params or {}
    src = p.get("source") or {}
    place = p.get("placement") or {}
    doc = "other" if src.get("document") else "version" if src.get("version") else "this"
    base = place.get("base") or "origin"
    return {"document": {"value": doc}, "source": {"value": src.get("tab") or ""},
            "config": {"value": src.get("config") or ""},
            **{k: {"value": list(p.get(k) or [])} for k in DERIVED_TICKS},
            "location": {"value": place.get("location") or ""},
            "base": {"value": base if base == "origin" or base in (p.get("connectors") or []) else "origin"}}


class DerivedSet(NamedTuple):
    error: str              # why the change was refused, in part or whole ("" when it was not)
    note: object            # the note to show now (None: the standing note, derived_note)
    reread: bool            # the source changed: the session must read its package again


def _write_placement(p, ctx, location=None, base=None):
    """The desktop's `_derived_write_placement`, run after every change as its Placement base list refills: no
    Location drops `placement`; else {"location", "base"}, a base that is not a ticked connector being Base origin."""
    place = p.get("placement") or {}
    loc = place.get("location") if location is None else location
    if not loc:
        p.pop("placement", None)
        return
    want = (place.get("base") or "origin") if base is None else base
    p["placement"] = {"location": loc, "base": want if want in (p.get("connectors") or []) else "origin"}


def derived_set(key, value, params, ctx):
    """Apply one change of the Derived dialog to `params` (changed in place, keys in the desktop's order), with the
    desktop's rules: another source clears the tick lists; a connector whose part is not ticked is refused; unticking
    a part unticks its connectors; the Placement base falls back to Base origin when its connector is unticked. A
    tick list's value is the ids ticked, stored in the list's order whatever order they come in. `value` must be
    one the description offers (FeatureDialog.check). Returns DerivedSet."""
    p = params
    src = p.get("source") or {}
    if key == "document":
        if value != "this":
            return DerivedSet(DESKTOP_ONLY, None, False)
        if not _scoped(src):
            return DerivedSet("", None, False)
        for k in DERIVED_TICKS:               # another scope: no source, parts or sketches carry over
            p[k] = []
        p["source"] = {}
        _write_placement(p, ctx)
        return DerivedSet("", None, True)
    if key == "source":
        if value and value == src.get("tab") and not _scoped(src):
            return DerivedSet("", None, False)
        names = dict(ctx.studios)
        if value and value not in names:
            return DerivedSet(DESKTOP_ONLY if _scoped(src) else "That Part Studio is not in this Document", None,
                              False)
        for k in DERIVED_TICKS:               # another source: its own parts and sketches
            p[k] = []
        from . import links as L
        p["source"] = L.studio_source(SimpleNamespace(id=value, name=names[value])) if value else {}
        _write_placement(p, ctx)
        return DerivedSet("", None, True)
    if key == "config":
        # I1.8: the desktop's way of naming a configuration (ui/assembly_ui.py insert_studio_parts, the drawing
        # sources): the source dict as studio_source writes it, then "config"; none named: no key. The tick lists
        # stay (a part keeps its id across configurations); the package is read again in the new configuration.
        if _scoped(src):
            return DerivedSet(DESKTOP_ONLY, None, False)
        if not src.get("tab"):
            return DerivedSet("Choose a Part Studio first", None, False)
        if (value or "") == (src.get("config") or ""):
            return DerivedSet("", None, False)
        if value and value not in ctx.configs:
            return DerivedSet("That Part Studio has no such configuration", None, False)
        new = {k: v for k, v in src.items() if k != "config"}
        if value:
            new["config"] = value
        p["source"] = new
        _write_placement(p, ctx)
        return DerivedSet("", None, True)
    if key in DERIVED_TICKS:
        order = [i for i, _label in _tick_options(ctx, key, p.get(key) or [])]
        want = set(value)
        error, note = "", None
        if key == "connectors":
            owner = _connector_owner(ctx)
            had = set(p.get(key) or [])
            refused = [c for c in order if c in want and c not in had and not _part_ticked(ctx, p, c, owner)]
            if refused:
                error = DERIVED_PART_FIRST.format(part=owner[refused[0]])
                want -= set(refused)
        p[key] = [i for i in order if i in want]
        if key == "parts":
            owner = _connector_owner(ctx)
            kept = [c for c in p.get("connectors") or [] if _part_ticked(ctx, p, c, owner)]
            if kept != list(p.get("connectors") or []):
                p["connectors"] = kept
                note = DERIVED_UNTICKED
        _write_placement(p, ctx)
        return DerivedSet(error, note, False)
    if key == "location":
        if not value:
            p.pop("placement", None)
        else:
            _write_placement(p, ctx, location=value)
        return DerivedSet("", None, False)
    if key == "base":
        _write_placement(p, ctx, base=value)
        return DerivedSet("", None, False)
    raise KeyError(key)


# ---------------------------------------------------------------------- Mate connector in the Browser client (I10.4)
# One block. The desktop draws the Owner part row by hand (ui/dialogs.py `owner_part`); the server's dialog describes
# it as a standard choice filled with this Part Studio's parts and sketches. The element field says to click: the
# hover snap points stay on the desktop. A pick carries its stamp (click, snap, X reference) from the refs route.
# FS-78: the field takes sketch geometry too, as the desktop's does (ui/dialogs.py `_pick_sketch_connector`): the refs
# route answers a pick of a sketch line, circle, arc or point with the ADR 0011 reference `mate_sketch_item` makes.

MATE_ELEMENT_LABEL = "Face, edge or sketch geometry (click it in the view)"
OWNER_SAME_SKETCH = "Same as the picked sketch geometry"   # its sketch, or the part whose face the sketch is on
MATE_STAMP_KEYS = ("click", "snap", "x_ref")
MATE_END_SHARE = 0.25       # a click within this share of the way from an arc's end to its other end takes that end


def mate_sketch_role(plane, sketch, eid, point=None):
    """Where on sketch entity `eid` a Mate connector goes for a click at `point` (studio coordinates, or None).
    An entity with one place has that role (a circle its centre, a point itself). A line or spline takes the nearest
    of its ends and middle, as the desktop does. An arc takes its centre, unless the click is within MATE_END_SHARE
    of the chord of one end. With no click: the centre, else the middle, else the first role. `plane` is
    {origin, xdir, normal} and `sketch` the solved sketch dict (sketchref's shapes). KernelError for an unknown id."""
    from . import sketchref
    roles = sketchref.roles(sketch, eid)
    if len(roles) == 1:
        return roles[0]
    if point is None:
        return "centre" if "centre" in roles else "mid" if "mid" in roles else roles[0]
    at = {r: np.asarray(sketchref.frame(plane, sketch, eid, r)["o"], float) for r in roles}
    gap = {r: float(np.linalg.norm(at[r] - np.asarray(point, float))) for r in roles}
    if "centre" in roles:
        ends = [r for r in roles if r != "centre"]
        chord = float(np.linalg.norm(at[ends[0]] - at[ends[-1]])) if len(ends) > 1 else 0.0
        near = min(ends, key=gap.__getitem__)
        return near if gap[near] <= MATE_END_SHARE * chord else "centre"
    return min(roles, key=gap.__getitem__)


def mate_sketch_item(sr, sid, eid, point=None):
    """The ("sketch", ref) item of a pick of entity `eid` of the sketch `sid` (`sr`: its SketchResult) for a Mate
    connector: the reference run_mate_connector takes, {sketch, entity, role, etype, sig} (ADR 0011), the role from
    `mate_sketch_role`. None when the sketch has no such entity or it offers no place."""
    from . import sketchref
    sk = sr.sketch.to_dict() if hasattr(sr.sketch, "to_dict") else sr.sketch
    plane = {"origin": sr.plane.origin, "xdir": sr.plane.xdir, "normal": sr.plane.normal}
    try:
        role = mate_sketch_role(plane, sk, eid, point)
        d = sketchref.describe(sk, eid, role)
    except K.KernelError:
        return None
    return ("sketch", {"sketch": sid, "entity": eid, "role": role, "etype": d["etype"], "sig": d["sig"]})


def mate_owner_options(params, parts, sketches):
    """[[id, label]] for the Owner part choice, as the desktop's combo: the first option, id "", is "no owner chosen"
    (the picked element's part, or for sketch geometry its sketch or the part whose face the sketch is on; the origin
    connector has no default), then every part, then every sketch."""
    ref = params.get("ref") or {}
    first = OWNER_PICK if ref.get("origin") else OWNER_SAME_SKETCH if ref.get("sketch") else OWNER_SAME
    return [["", first]] + [[str(i), str(n)] for i, n in parts] + [[str(i), f"{n} (sketch)"] for i, n in sketches]


def mate_describe(params, owners):
    """describe("mate_connector", params) with the Owner part row a standard choice over `owners` (mate_owner_options
    for the dialog's model) and the element row's label saying to click."""
    out = describe("mate_connector", params)
    fields = []
    for f in out["fields"]:
        if f["key"] == "owner":
            f = {"key": "owner", "kind": "choice", "standard": True, "visible": f["visible"], "label": f["label"],
                 "options": [list(o) for o in owners]}
        elif f["key"] == "element":
            f = dict(f, label=MATE_ELEMENT_LABEL)
        fields.append(f)
    return {"type": "mate_connector", "fields": fields, "custom": [f["key"] for f in fields if not f["standard"]]}


# ---------------------------------------------------------------------- Hole in the Browser client (I3.11)
# The Sketch row of a Hole is a combo of the desktop's (freeshape/ui/dialogs.py "sketch_choice"): "— select —", then the
# sketches above the Hole that hold a point or a circle, in the model's order. The server's dialog describes it as a
# standard choice and sets the sketch with the desktop's rules.

HOLE_NO_SKETCH = "— select —"


def hole_sketch_options(sketches):
    """[[id, label]] for the Sketch row: "" is no sketch chosen, then each of `sketches` ((id, name, from_circles))."""
    return [["", HOLE_NO_SKETCH]] + [[str(i), str(n)] for i, n, _c in sketches]


def hole_sketch_info(sketch):
    """(has points, sizes from circles) of one sketch dict (Sketch.to_dict): has a point or a circle to hold a hole,
    and every hole in it has a size (the desktop's `_default_hole_size` test)."""
    from .sketch import Sketch
    sk = Sketch.from_dict(sketch)
    if not any(e["type"] in ("point", "circle") for e in sk.entities.values()):
        return False, False
    _c, sizes = F.hole_centres(sk)
    return True, bool(sizes and all(sizes))


def hole_describe(params, sketches):
    """describe("hole", params) with the Sketch row a standard choice over `sketches` (hole_sketch_options)."""
    out = describe("hole", params)
    options = hole_sketch_options(sketches)
    fields = [dict(f, kind="choice", standard=True, options=[list(o) for o in options]) if f["key"] == "sketch" else f
              for f in out["fields"]]
    return {"type": "hole", "fields": fields, "custom": [f["key"] for f in fields if not f["standard"]]}


def hole_sketch_value(params, sketches):
    """What the Sketch row shows: the stored sketch if the dialog lists it, else "" (no sketch chosen)."""
    return params.get("sketch") if params.get("sketch") in [str(s[0]) for s in sketches] else ""


def hole_set_sketch(value, params, sketches, is_new):
    """The Sketch row changed (the desktop's `_choose_sketch`): "" is none, stored as None. A new Hole on a sketch whose
    holes all have a circle's size takes that size ("standard": "sketch")."""
    params["sketch"] = value or None
    if is_new and value and dict((str(i), c) for i, _n, c in sketches).get(value):
        params["standard"] = "sketch"


def hole_default_sketch(params, sketches, is_new):
    """A Hole opened with no sketch takes the last one the row lists, as the desktop's combo does on opening."""
    if params.get("sketch") is None and sketches:
        hole_set_sketch(str(sketches[-1][0]), params, sketches, is_new)


# ---------------------------------------------------------------------- Split tools in the Browser client (I3.12)
# The desktop draws one line per tool (`_split_rows`): its name, Trim to face boundaries (a face tool), Keep both sides
# and Flip (shown once a side is dropped). The server's dialog describes each tool as a group of standard rows,
# keys tool<i>_name (info), tool<i>_trim, tool<i>_both, tool<i>_flip (checks), and writes the desktop's `tools`
# param as `_split_set` does.

SPLIT_TOOL_KEYS = ("name", "trim", "both", "flip")
SPLIT_KIND_NAMES = {"plane": "Plane", "face": "Face", "path": "Sketch curve", "surface": "Surface"}


def split_tool_name(i, tool):
    """The name line of tool `i`: its number and what it is (a standard plane by its name)."""
    ref = tool.get("ref")
    what = SPLIT_KIND_NAMES.get(tool["kind"], str(tool["kind"]).title())
    if tool["kind"] == "plane" and isinstance(ref, dict) and ref.get("kind") == "std":
        what = f"{ref.get('name')} plane"
    return f"{i + 1}. {what}"


def split_tool_specs(params):
    """The schema rows of the Split tools of `params`, in dialog order: a group per tool, `visible` already decided."""
    out = []
    for i, t in enumerate(F.split_tools(params)):
        group = f"split_tool_{i}"
        both = bool(t.get("both", True))
        rows = [{"t": "info", "key": f"tool{i}_name", "text": split_tool_name(i, t)}]
        if t["kind"] == "face":
            rows.append(_check(f"tool{i}_trim", "Trim to face boundaries"))
        rows.append(_check(f"tool{i}_both", "Keep both sides"))
        rows.append(_check(f"tool{i}_flip", "Flip: keep the other side", visible=lambda p, v=not both: v))
        out += [dict(r, group=group) for r in rows]
    return out


def split_schema(rows, params):
    """`rows` (SCHEMAS["split"]) with the split_tools row replaced by the tool groups of `params`."""
    out = []
    for r in rows:
        out += split_tool_specs(params) if r["t"] == "split_tools" else [r]
    return out


def split_describe(params):
    """describe("split", params) with the tools line as groups of standard rows."""
    p = dict(params or {})
    fields = []
    for s in split_schema(_schema_for("split", p), p):
        f = _describe_field(s, p)
        if "group" in s:
            f["group"] = s["group"]
        fields.append(f)
    return {"type": "split", "fields": fields, "custom": [f["key"] for f in fields if not f["standard"]]}


def split_tool_of(key):
    """(index, what) of a tool row key such as "tool1_flip", or None."""
    import re
    m = re.fullmatch(r"tool(\d+)_(name|trim|both|flip)", str(key))
    return (int(m.group(1)), m.group(2)) if m else None


def split_value(key, params):
    """What a tool row shows now, or None when `key` names no tool of `params`."""
    got = split_tool_of(key)
    tools = F.split_tools(params)
    if got is None or got[0] >= len(tools) or got[1] == "name":
        return None
    t = tools[got[0]]
    return bool(t.get("both", True)) if got[1] == "both" else bool(t.get(got[1]))


def split_set(key, value, params):
    """A tool row changed, as the desktop's `_split_set` writes it: Flip toggles the stored flip; Trim off drops the
    key. Writes `tools` (a copy) and drops an older split's plane and keep."""
    got = split_tool_of(key)
    tools = [dict(t) for t in F.split_tools(params)]
    if got is None or got[0] >= len(tools) or got[1] == "name":
        return
    i, what = got
    if what == "flip":
        tools[i]["flip"] = bool(value)
    else:
        tools[i][what] = bool(value)
    if what == "trim" and not value:
        tools[i].pop("trim", None)
    params["tools"] = tools
    params.pop("plane", None)
    params.pop("keep", None)


def split_arrows(params, base_state):
    """The keep-side arrows of a Split's tools as data (the desktop's `_split_arrows`): one for each tool that drops a
    side, on the manipulator shape. `dir` is the tool's normal, so a drag below the origin sets tool<i>_flip
    (the arrow's `flip`); its `field` tool<i>_arrow carries the drag length and the dialog ignores it."""
    p = F.prepare({"id": getattr(base_state, "current_fid", None), "type": "split", "params": dict(params or {})},
                  base_state)["params"]
    st = base_state
    ids = [i for i in p.get("parts", []) if i in st.parts]
    if not ids:
        return []
    lo, hi = np.full(3, 1e18), np.full(3, -1e18)
    for pid in ids:
        a, b = K.bbox(st.parts[pid].shape)
        lo, hi = np.minimum(lo, a), np.maximum(hi, b)
    size = float(np.linalg.norm(hi - lo)) * 2 + 10
    centre = (lo + hi) / 2
    length = max(float(np.linalg.norm(hi - lo)) * 0.25, 1.0)
    out = []
    for i, t in enumerate(F.split_tools(p)):
        if t.get("both", True):
            continue
        try:
            got = K._tool_normal_at(centre, F.split_tool_shape(st, t, centre, size))
        except Exception:                                    # noqa: BLE001
            got = None
        if got is None:
            continue
        _d, q, n = got
        flip0 = bool(t.get("flip"))
        out.append({"field": f"tool{i}_arrow", "flip": f"tool{i}_flip", "origin": _vec(q), "dir": _vec(n),
                    "value": -length if flip0 else length, "symmetric": False, "snap": "", "min": None,
                    "label": f"Keep {i + 1}"})
    return out


# ---------------------------------------------------------------------- Fill edges in the Browser client (I3.13)
# The desktop draws one line per Fill edge (`_fill_rows`): its name and a Tangency tick for a model edge; a sketch curve
# shows Position and has no tick. The server's dialog describes each edge as a group of standard rows, keys
# edge<i>_name (info) and, for a model edge, edge<i>_continuity (a choice, Position or Tangency), and writes the
# `continuity` of that entry of `edges` as `_fill_set` does. The desktop has no row for an edge's `faces`: the support
# face is found from the part (`_fill_support`), so the browser has none either and a saved `faces` stays as it was.

FILL_CONTINUITY = [("position", "Position"), ("tangency", "Tangency")]


def fill_edge_name(i, e):
    """The name line of edge `i`: its number and what it is; a sketch curve says it meets the fill at Position only."""
    if (e.get("ref") or {}).get("kind") == "edge":
        return f"{i + 1}. Edge"
    return f"{i + 1}. " + ("Sketch curves" if (e.get("ref") or {}).get("kind") == "sketch_chain" else "Edge") + " (Position only)"


def fill_edge_specs(params):
    """The schema rows of the Fill edges of `params`, in dialog order: a group per edge."""
    out = []
    for i, e in enumerate(params.get("edges") or []):
        group = f"fill_edge_{i}"
        rows = [{"t": "info", "key": f"edge{i}_name", "text": fill_edge_name(i, e)}]
        if (e.get("ref") or {}).get("kind") == "edge":
            rows.append(_choice(f"edge{i}_continuity", "Continuity", FILL_CONTINUITY))
        out += [dict(r, group=group) for r in rows]
    return out


def fill_schema(rows, params):
    """`rows` (SCHEMAS["fill"]) with the fill_rows row replaced by the edge groups of `params`."""
    out = []
    for r in rows:
        out += fill_edge_specs(params) if r["t"] == "fill_rows" else [r]
    return out


def fill_describe(params):
    """describe("fill", params) with the edges line as groups of standard rows."""
    p = dict(params or {})
    fields = []
    for s in fill_schema(_schema_for("fill", p), p):
        f = _describe_field(s, p)
        if "group" in s:
            f["group"] = s["group"]
        fields.append(f)
    return {"type": "fill", "fields": fields, "custom": [f["key"] for f in fields if not f["standard"]]}


def fill_edge_of(key):
    """(index, what) of a Fill edge row key such as "edge1_continuity", or None."""
    import re
    m = re.fullmatch(r"edge(\d+)_(name|continuity)", str(key))
    return (int(m.group(1)), m.group(2)) if m else None


def fill_value(key, params):
    """What a continuity row shows now, or None when `key` names no such row of `params`."""
    got = fill_edge_of(key)
    edges = params.get("edges") or []
    if got is None or got[1] != "continuity" or got[0] >= len(edges) or (edges[got[0]].get("ref") or {}).get("kind") != "edge":
        return None
    return "tangency" if edges[got[0]].get("continuity") == "tangency" else "position"


def fill_set(key, value, params):
    """A continuity row changed, as the desktop's `_fill_set` writes it: Tangency or Position on that edge, its
    `faces` untouched. Writes `edges` (a copy)."""
    got = fill_edge_of(key)
    edges = [dict(e) for e in params.get("edges") or []]
    if got is None or got[1] != "continuity" or got[0] >= len(edges):
        return
    edges[got[0]]["continuity"] = "tangency" if value == "tangency" else "position"
    params["edges"] = edges


def mate_owner_value(params, owners):
    """What the Owner part row shows: the stored owner if the dialog lists it, else the first option (the desktop
    combo's rule; a part since deleted stays stored, and the preview says it is gone)."""
    ids = [o[0] for o in owners]
    return params.get("owner") if params.get("owner") in ids and params.get("owner") else ""


def mate_set_owner(value, params):
    """The Owner part row changed: "" is no owner chosen, stored as None as the desktop stores it."""
    params["owner"] = value or None


def mate_stamp(raw):
    """A client's stamp ({click, snap, x_ref} from a refs answer) checked: click None or three finite numbers, snap
    None (hover snap points are not offered yet), x_ref None or two finite numbers. Returns the stamp as stored, or
    raises ValueError naming what is wrong."""
    import math
    if not isinstance(raw, dict) or set(raw) != set(MATE_STAMP_KEYS):
        raise ValueError("a stamp is {click, snap, x_ref}")

    def nums(v, n, what):
        if v is None:
            return None
        if not isinstance(v, list) or len(v) != n or not all(isinstance(c, (int, float)) and not isinstance(c, bool)
                                                              and math.isfinite(c) for c in v):
            raise ValueError(f"{what} must be null or {n} numbers")
        return [float(c) for c in v]
    if raw["snap"] is not None:
        raise ValueError("snap must be null")
    return {"click": nums(raw["click"], 3, "click"), "snap": None, "x_ref": nums(raw["x_ref"], 2, "x_ref")}


# ---------------------------------------------------------------------- behaviour (I5.2)
# What a dialog does with the picks it was started with and when a field changes. FeatureDialog calls these and
# keeps only its widgets; the Browser client's server session calls the same functions.

def _sel_specs(ftype, params):
    """The selection rows of the dialog for `params`, in dialog order."""
    return [s for s in _schema_for(ftype, params or {}) if s["t"] == "sel"]


def _pick_parts(pk):
    """(kind, key) of a pick: a viewport Pick (`.kind`, `.key`) or a plain (kind, key) pair."""
    return (pk.kind, pk.key) if hasattr(pk, "kind") else (pk[0], pk[1])


def _toggle(items, item, multi):
    """`items` after a click on `item`: an item already listed goes, otherwise it is added (it replaces the list
    in a single-pick field). A face's "edges" item toggles each of its edges."""
    items = list(items)
    if item[0] == "edges":
        for r in item[1]:
            items = _toggle(items, ("edge", r), multi)
        return items
    for i, ex in enumerate(items):
        if _same(ex, item):
            items.pop(i)
            return items
    if not multi:
        items = []
    items.append(item)
    return items


def connector_stamp(state, item, click=None, snap=None, part_shapes=None, pick_part=None):
    """The params that make a Mate connector's frame rebuildable from `item` (a face or edge item): click, snap and
    the frame's X reference. `state` needs .parts ({id: part with .shape}), .named(pid) and .engine_names;
    `part_shapes` ({id: shape}, default the parts' own) is where the picked element lives and `pick_part` its part
    id: the viewport shows a part's shape that need not be the object `state` holds. If the frame cannot be built,
    all three are None (the preview shows why; the picked reference stays)."""
    kind, ref = item
    try:
        pid, sub = F.resolve(state, ref, kind)
        shape = state.parts[pid].shape
        subs = K.faces(shape) if kind == "face" else K.edges(shape)
        index = next(i for i, s in enumerate(subs) if s.IsSame(sub))
        named = state.named(pid)
        st = None
        if snap is not None:
            vshape = (part_shapes or {}).get(pick_part, shape)
            edge_ref = None
            if snap.get("edge") is not None:
                edge_ref = AS._ref_signature(vshape, "edge", snap["edge"], named)
                nm = ((getattr(state, "engine_names", None) or {}).get(pick_part) or {}) \
                    .get("edge", {}).get(snap["edge"] + 1)
                if nm:
                    edge_ref["name"] = nm
            st = {"type": snap["type"], "p": [float(a) for a in snap["p"]], "edge_ref": edge_ref}
            fr = AS.snap_frame(shape, kind, index, st, named)
        else:
            fr = AS.connector_frame(shape, kind, index, click)
        return {"click": [float(a) for a in click] if click is not None else None, "snap": st,
                "x_ref": AS.connector_x_ref(fr)}
    except Exception:
        return {"click": None, "snap": None, "x_ref": None}


class Preselected(NamedTuple):
    fields: dict        # {field key: [item, ...]}: `fields` with the picks added
    params: dict        # params to set besides the fields: "sketch" (a picked sketch), a Mate connector's stamp


def apply_preselection(ftype, fields, picks, state, params=None):
    """Seed a new feature's selection fields from the picks its tool was started with.

    `fields`: {key: [item, ...]} as params_to_fields gives them (not changed). `picks`: viewport Picks or
    (kind, key) pairs, in selection order; keys are the viewport's: (part id, 0-based face / edge index in
    kernel.faces / kernel.edges order), (sketch id, region index), ... `params` is the feature's params (it
    chooses the front-door schema; default {}).

    `state` carries what the picks refer to: `part_shapes` {part id: shape} and `sketches` {sketch id:
    SketchResult} (what picking.make_item reads), `named(pid)` and `engine_names` (as for make_item; engine_names
    may be missing or None), and for a Mate connector also `parts` ({id: part with .shape}). It is the viewport's
    contents on the desktop and the worker's document state on the server.

    Each pick goes to the first field that still takes it and wants its kind (a full single-pick field and a
    field with a number box take none). A pick on a sketch's region or curve also chooses the sketch of a
    feature with a "sketch_choice" row, if that sketch has a point or a circle. Returns Preselected(fields, params)."""
    picks = list(picks)
    out = {k: list(v) for k, v in fields.items()}
    extra: dict = {}
    schema = _schema_for(ftype, params or {})
    for row in schema:
        if row["t"] != "sketch_choice":
            continue
        for pk in picks:
            kind, key = _pick_parts(pk)
            sr = state.sketches.get(key[0]) if kind in ("region", "sketch_line") else None
            if sr is not None and any(e["type"] in ("point", "circle") for e in sr.sketch.entities.values()):
                extra[row["key"]] = key[0]
                break
        break
    named = state.named if callable(getattr(state, "named", None)) else None
    used = set()
    only = None
    if (ftype in ("extrude", "revolve", "sweep") and "curves" in out and picks
            and all(_pick_parts(pk)[0] in ("edge", "sketch_line") for pk in picks)
            and (params or {}).get("creation", "solid") == "solid"):
        # only edges / sketch curves picked: they are the curves of a surface, not region boundaries (upstream;
        # the desktop dialog then switches Creation to Surface)
        only = {"curves"}
    for spec in (s for s in schema if s["t"] == "sel"):
        k = spec["key"]
        if k not in out or (only is not None and k not in only):
            continue
        shown = spec.get("visible")
        if only is None and callable(shown) and not shown(params or {}) \
                and (ftype, k) != ("measure_value", "entities"):
            # a box the dialog is not showing (Merge scope of a New feature) takes none. (Measure value's Entities
            # does: a new one starts as a fixed Length, and a selection is what turns it into a measurement.)
            continue
        # (the curves box of a solid is not shown yet: the dialog shows it when these picks turn it to Surface)
        for i, pk in enumerate(picks):
            if i in used or (not spec.get("multi", True) and out[k]) or spec.get("number"):
                continue
            kind, key = _pick_parts(pk)
            item = make_item(state.part_shapes, state.sketches, kind, key, set(spec["want"]), named,
                             getattr(state, "engine_names", None))
            if item is None:
                continue
            used.add(i)
            out[k] = _toggle(out[k], item, spec.get("multi", True))
            if ftype == "mate_connector":
                extra.update(connector_stamp(state, item, None, None, state.part_shapes, key[0]))
    return Preselected(out, extra)


class FieldSet(NamedTuple):
    fields: dict            # the fields after the change
    active: object          # key of the field to make the one clicks go to, or None to leave it
    params: dict            # the params after the change, side effects included


_UPTO_FIELD = {"up_to_face": "upto_face", "up_to_vertex": "upto_vertex", "up_to_part": "upto_part"}
_STD_AXIS_FIELD = {"axis_std": "axis_sel", "dir_std": "dir_sel", "dir2_std": "dir2_sel"}


def on_field_set(ftype, key, value, fields, params=None):
    """What setting the param `key` to `value` does besides storing it. `fields`: {key: [item, ...]} (plus
    {key_numbers: numbers} for a field with a number box), as the dialog holds them; `params`: the feature's
    params before the change (not changed). Returns FieldSet(fields, active, params):

    - a world axis (axis_std, dir_std, dir2_std) empties the picked-axis field it replaces;
    - Separate (one part per area) turns the operation to New (upstream);
    - Surface drops an Extrude / Revolve / Sweep / Loft operation that surfaces lack (Remove, Intersect: Add);
      Thin seeds its wall thicknesses and the draft switch seeds the draft angle (not in default_params);
    - the field returned as `active` is the one the next click should fill: an "Up to ..." end's pick field, the
      features or parts field of a Mirror / pattern, the curves of a Thin or surface Loft, a Sweep's lock
      direction, a Loft's guides, a variable Fillet's vertices; None when nothing changes the active field;
    - the params are the fields' params again (fields_to_params), which is why they are returned."""
    p = dict(params or {})
    out = {k: list(v) for k, v in fields.items()}
    active = None
    p[key] = value
    if key == "type" and ftype in ("mirror", "linear_pattern", "circular_pattern", "curve_pattern", "point_pattern"):
        fk = value if value in ("features", "faces") else "parts"
        if fk in out:
            active = fk
    if key == "end" and ftype in ("extrude", "revolve", "hole"):
        fk = _UPTO_FIELD.get(value)
        if fk in out:
            active = fk
    if key == "end2" and ftype == "extrude":
        fk = {"up_to_face": "upto2_face", "up_to_vertex": "upto2_vertex", "up_to_part": "upto2_part"}.get(value)
        if fk in out:
            active = fk
    if key == "own_direction" and value and ftype == "extrude" and "dir_sel" in out:
        active = "dir_sel"                   # next click: the direction
    if key == "separate" and value and ftype in ("extrude", "revolve", "sweep") and p.get("op", "new") != "new":
        p["op"] = "new"                      # separate parts only makes sense for New (upstream)
        p.pop("scope", None)
    if key == "creation" and ftype in ("extrude", "revolve", "sweep", "loft") and value == "surface" \
            and p.get("op", "add") not in ("new", "add"):
        p["op"] = "add"
    if key == "creation" and ftype == "loft" and value == "surface" and "curves" in out:
        active = "curves"
    if key == "creation" and ftype in ("extrude", "revolve", "sweep") and value == "thin":
        if "thickness1" not in p:            # the fork's Thin form (Thickness 1 / 2), whatever upstream's defaults hold
            p["thickness1"], p["thickness2"] = 1.0, 0.0
        if "curves" in out:
            active = "curves"
    if key == "control" and ftype == "sweep" and value == "lock" and "lock_dir" in out:
        active = "lock_dir"
    if key == "draft" and value and ftype == "extrude" and not p.get("draft_angle"):
        p["draft_angle"] = 5.0
    if key == "draft2" and value and ftype == "extrude" and "draft_angle2" not in p:
        p["draft_angle2"] = p.get("draft_angle", 5.0)
    if key in _STD_AXIS_FIELD and value and _STD_AXIS_FIELD[key] in out:
        out[_STD_AXIS_FIELD[key]] = []
    if key in MC_SLOTS.get(ftype, ()) and value == NEW_MC and f"{key}_mc_sel" in out:
        active = f"{key}_mc_sel"             # next click: where the new mate connector goes
    if ftype == "canvas":                    # with Keep aspect ratio, one size sets the other (before: the old ratio)
        follow = canvas_partner(dict(params or {}), key, value)
        if follow is not None:
            p[follow[0]] = follow[1]
    fields_to_params(ftype, out, p)
    if key == "guides_on" and value and "guides" in out:
        active = "guides"
    if key == "fillet_type" and value == "variable" and "vertices" in out:
        active = "vertices"
    return FieldSet(out, active, p)


# =========================================================================== drag arrows (I6.3)

def _vec(v):
    return [float(x) for x in np.asarray(v, float).reshape(-1)]


def extrude_arrow(p, base_state, built=None, fid=None):
    """The drag arrow of an extrude with prepared params `p` (numbers, not expressions), or None when it has none:
        origin     the profile centroid
        went       unit vector, the way the extrude's first end went
        depth      its depth, never negative
        flip       whether it runs the other way from its start direction (Opposite direction, or a negative depth)
        symmetric  True for the Symmetric end
    `went` is the runner's own record (`ModelState.extrude_dirs[fid]`) in `built`, the model with the feature
    built: that includes a cut turned round to go into the part, so arrow, preview and result agree. Without
    `built` (before the first preview) it is worked out from the profile as the runner starts out: along an own
    Direction when one is picked (features.extrude_way, upstream #77). `origin` includes upstream's Starting offset
    (features.extrude_start_shift), so the arrow starts where the extrusion does."""
    if p.get("end") == "through":
        return None
    profs = F._profiles(base_state, p)
    if not profs:
        return None
    infos = [K.face_info(f) for f in profs]
    area = sum(i["area"] for i in infos) or 1.0
    origin = sum(np.array(i["c"]) * i["area"] for i in infos) / area
    depth, flip = F.signed_extent(p.get("depth", 10), p.get("flip"))
    n0 = np.asarray(F._profile_normal(base_state, p, profs), float)
    way = np.asarray(F.extrude_way(base_state, p, n0), float)         # (a Direction picked: along that)
    origin = origin + np.asarray(F.extrude_start_shift(p, way), float)
    got = getattr(built, "extrude_dirs", {}).get(fid) if built is not None and fid is not None else None
    if got is not None:
        went = np.asarray(got, float)
    else:
        n = way
        if p.get("op") in ("remove", "intersect") and not p.get("regions"):
            n = -n                       # cuts from a face go into the part
        went = -n if flip else n
    return {"origin": origin, "went": went, "depth": depth, "flip": flip, "symmetric": p.get("end") == "symmetric"}


def removes_material(ftype, params):
    """Whether a feature of `ftype` with `params` is set to take material away: a Hole, a Boolean Subtract or
    Intersect, and any feature whose Remove / Intersect op is chosen (Extrude, Revolve, Sweep, Loft, Thicken, the
    patterns, Mirror ...). The desktop's Extrude dialog shows such a cut as a red ghost (#57)."""
    op = (params or {}).get("op")
    if ftype == "hole":
        return True
    if ftype == "boolean":
        return op in ("subtract", "intersect")
    return op in ("remove", "intersect")


# Features that trim the parts they change without an op to say so: a Chamfer always takes material off, a Fillet
# does on a convex edge (on a concave one it adds, and nothing is taken away).
TRIMS_PARTS = frozenset({"chamfer", "fillet"})


def removed_shape(ftype, params, base_state, built):
    """The material a previewed feature takes away, as one shape (`features.removed_material` between the model
    before it and `built`, the previewed model), or None: a feature not set to remove material, or one that took
    nothing away. A Chamfer and a Fillet count too (TRIMS_PARTS): what they cut lies inside the part they change,
    so the Browser client, which draws the preview over that part, shows nothing of it without this."""
    if built is None or not (removes_material(ftype, params) or ftype in TRIMS_PARTS):
        return None
    return F.removed_material(base_state, built)


def manipulators(ftype, params, base_state, built=None, fid=None):
    """The drag arrows of a feature dialog as plain data, one dict each (the desktop's `FeatureDialog.manipulators`
    wraps this and adds its closures; the engine preview sends it to the Browser client):
        field      the param the arrow drives ("depth", "offset")
        flip       the param that carries the sign of a drag past the origin, or None ("flip")
        origin     [x, y, z] where the arrow starts
        dir        [x, y, z] unit vector the value is measured along
        value      the current signed distance along `dir`
        symmetric  True when `value` is half of the field (Extrude's Symmetric end)
        snap       "view": snap to a step the viewer picks from its zoom
        min        the smallest absolute value a drag may give, or None
        label      the value as the desktop prints it, with its unit
    `params` may hold expressions; they are evaluated against `base_state` (the model before the feature).
    `built` is the model with the feature built (a preview's) and `fid` the feature's id in it: an Extrude's arrow
    then follows the way the runner took it (`extrude_arrow`).
    Extrude and an offset Plane have an arrow, as does each Split tool that keeps one side (`split_arrows`); every
    other type has none. Never raises for a feature that cannot be drawn: it gives []. Qt-free."""
    if ftype == "split":
        try:
            return split_arrows(params, base_state)
        except (K.KernelError, KeyError, IndexError, ValueError):
            return []
    if ftype not in ("extrude", "plane"):
        return []
    current = getattr(base_state, "current_fid", None)   # prepare() records the feature it is about to run
    try:
        p = F.prepare({"id": current, "type": ftype, "params": dict(params or {})}, base_state)["params"]
    except K.KernelError:
        return []
    try:
        if ftype == "extrude":
            a = extrude_arrow(p, base_state, built, fid)
            if a is None:
                return []
            symmetric, depth, flip = a["symmetric"], a["depth"], a["flip"]
            # `dir` is the axis a drag is measured along, the same whichever way the extrude now runs (the reader
            # sets flip to value < 0): the way it went, turned back when it is flipped. The arrow's tip,
            # origin + dir * value, is then where the extrude ends, also for a cut turned round into the part.
            axis = a["went"] if symmetric or not flip else -a["went"]
            value = depth / 2 if symmetric else (-depth if flip else depth)
            return [{"field": "depth", "flip": "flip", "origin": _vec(a["origin"]), "dir": _vec(axis + 0.0),
                     "value": float(value), "symmetric": symmetric, "snap": "view",
                     "min": 1e-3 if symmetric else None, "label": fmt(depth) + " mm"}]
        if F.plane_type(p) != "offset":
            return []
        planes_ = [(k, r) for k, r in F.plane_items(p) if F.plane_role(k, r) == "plane"]
        if planes_:
            k_, r_ = planes_[0]
            base = F.resolve_plane(base_state, r_ if k_ == "plane" else {"kind": "face", "face": r_})
        else:
            base = K.std_plane("Top")
        off = float(p.get("offset", 0))
        return [{"field": "offset", "flip": "flip", "origin": _vec(base.origin), "dir": _vec(base.normal),
                 "value": -off if p.get("flip") else off, "symmetric": False, "snap": "view", "min": None,
                 "label": fmt(off) + " mm"}]
    except (K.KernelError, KeyError, IndexError, ValueError):
        return []


# ---------------------------------------------------------------------- Variable Studio reference in the Browser client (I1.4)
# The desktop draws SCHEMAS["variable_studio_ref"] with `_make_studio_choice` / `_make_studio_names`
# (freeshape/ui/dialogs.py). The server's dialog describes the same rows with standard kinds and writes the desktop's
# params: source {"kind": "variables", "tab", "name"} and `names` (a list; no key when every name is ticked).
# Only a Studio in this Document: another Document and a Version pin stay on the desktop.

VSREF_NO_STUDIO = "— no Variable Studio in this Document —"
VSREF_SCOPED = ("⚠ This reference reads another Document or a Version of this one: change that on the desktop. "
                "Choose a Variable Studio here to read this Document instead.")
VSREF_GROUP = "vsref_names"


class VsrefContext(NamedTuple):
    studios: list           # [(tab id, name)]: the Variable Studio tabs of this Document, in manifest order
    names: list             # the variable names the chosen Studio defines now, in table order (none: no Studio chosen)


def vsref_source(tab_id, name):
    """The source dict of a Variable Studio tab of this Document (the desktop's `_ref_source`)."""
    return {"kind": "variables", "tab": tab_id, "name": name}


def vsref_names_of(rows, values):
    """The names a Variable Studio defines, in table order: each distinct row name that evaluated."""
    return [n for n in dict.fromkeys(str(r.get("name") or "").strip() for r in rows) if n in values]


def vsref_default(params, ctx):
    """The desktop's start: a reference with no source takes the first Variable Studio tab of this Document."""
    if not (params.get("source") or {}).get("tab") and ctx.studios:
        params["source"] = vsref_source(*ctx.studios[0])


def _vsref_name_options(params, ctx):
    listed = params.get("names") or []
    return [[n, n] for n in ctx.names] + [[n, f"{n}  (not in the Studio)"] for n in listed if n not in ctx.names]


def vsref_describe(params, ctx):
    """The Variable Studio reference dialog, every row a standard kind:
        source  choice of this Document's Variable Studio tabs; a source in another Document is listed with
                `disabled` {tab: "Desktop only for now"}
        _note   info: the desktop's words when the source is in another Document or a Version
        names   ticks: the chosen Studio's variable names, every one ticked when `names` is not stored"""
    p = params or {}
    src = p.get("source") or {}
    tab = src.get("tab")
    studios = [[t, n] for t, n in ctx.studios]
    scoped = _scoped(src)
    if tab and (scoped or tab not in dict(ctx.studios)):
        studios.append([tab, f"{src.get('name') or tab} ({DESKTOP_ONLY if scoped else 'not in this Document'})"])
    if not studios:
        studios = [["", VSREF_NO_STUDIO]]
    fields = [
        {"key": "source", "kind": "choice", "standard": True, "visible": True, "label": "Variable Studio",
         "options": studios, "disabled": {tab: DESKTOP_ONLY} if tab and scoped else {}},
        {"key": "_note", "kind": "info", "standard": True, "visible": True, "text": VSREF_SCOPED if scoped else ""},
        {"key": "names", "kind": "ticks", "standard": True, "visible": True, "label": "Variables",
         "options": _vsref_name_options(p, ctx), "group": VSREF_GROUP},
    ]
    return {"type": "variable_studio_ref", "fields": fields, "custom": []}


def vsref_values(params, ctx):
    """{key: {"value"}} of the reference dialog's rows."""
    p = params or {}
    listed = p.get("names")
    return {"source": {"value": (p.get("source") or {}).get("tab") or ""},
            "names": {"value": [i for i, _l in _vsref_name_options(p, ctx)] if listed is None else list(listed)}}


class VsrefSet(NamedTuple):
    error: str              # why the change was refused ("" when it was not)
    reread: bool            # the source changed: the session must read the Studio's names again


def vsref_set(key, value, params, ctx):
    """Apply one change of the reference dialog to `params` (in place) with the desktop's rules: another Studio
    drops `names`; ticking every name drops `names` too, else it is the ticked names in table order (a name the
    Studio no longer has keeps its place at the end). `value` must be one the description offers. Returns VsrefSet."""
    p = params
    src = p.get("source") or {}
    if key == "source":
        if value and value == src.get("tab") and not _scoped(src):
            return VsrefSet("", False)
        names = dict(ctx.studios)
        if value not in names:
            return VsrefSet(DESKTOP_ONLY if _scoped(src) else "That Variable Studio is not in this Document", False)
        p.pop("names", None)
        p["source"] = vsref_source(value, names[value])
        return VsrefSet("", True)
    if key == "names":
        order = [i for i, _l in _vsref_name_options(p, ctx)]
        ticked = [i for i in order if i in set(value)]
        if len(ticked) == len(order):
            p.pop("names", None)
        else:
            p["names"] = ticked
        return VsrefSet("", False)
    return VsrefSet("No such field", False)
