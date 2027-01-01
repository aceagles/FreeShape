"""The feature dialogs' schema, without Qt: SCHEMAS (the rows of each feature's dialog), the builders that make them
and the conversion between a feature's params and its selection fields. `freeshape.ui.dialogs` draws these rows with
Qt; the Browser client gets them from `describe`, as plain data. Moved out of the Qt module unchanged (I5.1)."""
from __future__ import annotations

import numpy as np

from types import SimpleNamespace
from typing import NamedTuple

from . import assembly as AS
from . import features as F
from . import kernel as K
from .picking import make_item
from .expr import fmt

OP_LABELS = [("new", "New"), ("add", "Add"), ("remove", "Remove"), ("intersect", "Intersect")]
SURFACE_OP_LABELS = OP_LABELS[:2]        # Remove and Intersect are not available for surfaces
CREATE_LABELS = [("solid", "Solid"), ("surface", "Surface")]
THIN_CREATE_LABELS = CREATE_LABELS + [("thin", "Thin")]            # Extrude, Revolve and Sweep

def _thin_fields(what):
    """The Thin rows of Extrude and Revolve, named as in Onshape. Thickness 2 and Flip wall go when Mid plane
    splits Thickness 1 half each side."""
    thin = lambda p: p.get("creation") == "thin"
    return [
        _check("mid_plane", "Mid plane", visible=thin),
        _num("thickness1", "Thickness 1", minimum=0, visible=thin),
        _num("thickness2", "Thickness 2", minimum=0, visible=lambda p: thin(p) and not p.get("mid_plane")),
        _check("flip_wall", "Flip wall", visible=lambda p: thin(p) and not p.get("mid_plane")),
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
        return "⚠ That selection doesn't fit a plane type. Try a plane or face, an edge, or vertices."
    name = F.PLANE_TYPE_NAMES.get(typ, typ)
    if (p.get("type") or "auto") == "auto":
        if not items:
            return "Select a plane or face, an edge, or vertices — the plane type is picked from what you select."
        return f"Type: {name}"
    return ""


def _axis_info(p):
    """What the axis dialog says about the current selection."""
    items = F.axis_items(p)
    typ = F.axis_type(p)
    if not items:
        return ("Select an edge, a round or flat face, two points or two planes. The axis type is picked from what "
                "you select.")
    if typ is None:
        return ("⚠ That selection doesn't fit an axis type. Try an edge, a round or flat face, two points, two "
                "planes, or a point and a face.")
    if (p.get("type") or "auto") == "auto":
        return f"Type: {F.AXIS_TYPE_NAMES.get(typ, typ)}"
    return ""


def _canvas_info(p):
    """The Canvas dialog's first row: the image's file name."""
    return str(p.get("filename") or "") or "No image: upload one first"


def _hole_info(p):
    if p.get("standard") == "sketch":
        return "Each hole is the size of the circle you drew"
    try:
        d, cb, cs, label = F.hole_dims(p)
    except Exception:
        return ""
    t = f"{label}: drill Ø{fmt(d)}"
    if cb:
        t += f", counterbore Ø{fmt(cb[0])} × {fmt(cb[1])} deep"
    if cs:
        t += f", countersink Ø{fmt(cs)} × 90°"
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


def _sel(key, label, want, multi=True, visible=None, number=False, tip=None):
    return {"t": "sel", "key": key, "label": label, "want": want, "multi": multi, "visible": visible,
            "number": number, "tip": tip}


def _sel_list(key, label, want, visible=None, tip=None):
    """A list field where one pick is one entry (GuideListField)."""
    return {**_sel(key, label, want, True, visible, False, tip), "list": True}


SCOPE_OPS = ("add", "remove", "intersect")
SCOPE_FEATURES = ("extrude", "revolve", "sweep", "loft")


SWEEP_CONTROLS = [("", "None"), ("keep", "Keep profile orientation"), ("lock", "Lock profile direction")]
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


def _loft_unfold(p):
    """The dialog edits a loft's `start` and `end` ({cond, mag, faces}) as flat fields start_cond, start_mag,
    start_faces, ..."""
    for end in ("start", "end"):
        c = p.get(end) if isinstance(p.get(end), dict) else {}
        p[f"{end}_cond"] = c.get("cond") or ""
        p[f"{end}_mag"] = c.get("mag", 1.0)
        p[f"{end}_faces"] = list(c.get("faces") or [])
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
        cond = "" if p.get("ruled") or not plain or _loft_surface(p) else p.get(f"{end}_cond") or ""
        if cond:
            p[end] = {"cond": cond, "mag": p.get(f"{end}_mag", 1.0)}
            if cond == "match_tangent" and p.get(f"{end}_faces"):     # none picked: no key, the default faces
                p[end]["faces"] = list(p[f"{end}_faces"])
        else:
            p.pop(end, None)
        if strip:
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
def _pattern_of(what):
    """The 'Parts / Features' switch and feature picker shared by Mirror and the patterns."""
    return [
        _choice("type", f"What to {what}", [("parts", "Parts"), ("features", "Features")]),
        _sel("features", "Features (click them in the feature list)", {"feature"},
             visible=lambda p: p.get("type") == "features"),
    ]


_UP_TO_FIELDS = [
    _sel("upto_face", "Face or plane to go up to", {"face", "plane"}, multi=False,
         visible=lambda p: p.get("end") == "up_to_face"),
    _sel("upto_part", "Part to go up to", {"part"}, multi=False, visible=lambda p: p.get("end") == "up_to_part"),
    _sel("upto_vertex", "Vertex to go up to", {"vertex"}, multi=False,
         visible=lambda p: p.get("end") == "up_to_vertex"),
]


SCHEMAS = {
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
        {"t": "ops", "key": "op", "options": OP_LABELS, "visible": lambda p: p.get("creation") != "surface"},
        {"t": "ops", "key": "op", "options": SURFACE_OP_LABELS, "visible": lambda p: p.get("creation") == "surface"},
        {"t": "ops", "key": "creation", "options": THIN_CREATE_LABELS, "default": "solid"},
        _sel("profiles", "Faces and sketch regions to extrude", {"region", "face"},
             visible=lambda p: p.get("creation") != "surface"),
        _sel("curves", "Sketch curves to extrude", {"path"},
             visible=lambda p: p.get("creation") in ("surface", "thin")),
        *_thin_fields("extrude"),
        _choice("end", "End type", [("blind", "Blind"), ("symmetric", "Symmetric"), ("through", "Through all")]
                + F.UP_TO_LABELS),
        _num("depth", "Depth", visible=lambda p: p.get("end") not in ("through",) + F.UP_TO, signed=True),
        *_UP_TO_FIELDS,
        _num("offset", "Stop short by",
             visible=lambda p: p.get("end") in ("up_to_face", "up_to_vertex")),
        _check("flip", "Opposite direction", visible=lambda p: p.get("end") != "symmetric"),
        _check("second", "Second end position", visible=lambda p: p.get("end") == "blind"),
        _num("depth2", "Second depth", visible=lambda p: p.get("end") == "blind" and p.get("second")),
        _check("both", "Both directions", visible=lambda p: p.get("end") == "through"),
        _check("draft", "Draft", visible=lambda p: p.get("end") in ("blind", "symmetric")),
        _num("draft_angle", "Draft angle", unit="deg", minimum=1e-6,
             visible=lambda p: p.get("end") in ("blind", "symmetric") and p.get("draft")),
        _check("draft_flip", "Draft the other way",
               visible=lambda p: p.get("end") in ("blind", "symmetric") and p.get("draft")),
        _scope(),
    ],
    "revolve": [
        {"t": "ops", "key": "op", "options": OP_LABELS, "visible": lambda p: p.get("creation") != "surface"},
        {"t": "ops", "key": "op", "options": SURFACE_OP_LABELS, "visible": lambda p: p.get("creation") == "surface"},
        {"t": "ops", "key": "creation", "options": THIN_CREATE_LABELS, "default": "solid"},
        _sel("profiles", "Faces and sketch regions to revolve", {"region", "face"},
             visible=lambda p: p.get("creation") != "surface"),
        _sel("curves", "Sketch curves to revolve", {"path"},
             visible=lambda p: p.get("creation") in ("surface", "thin")),
        *_thin_fields("revolve"),
        _sel("axis_sel", "Revolve axis (axis, sketch line or edge)", {"axis"}, multi=False),
        _choice("axis_std", "…or world axis", [("", "—"), ("X", "X axis"), ("Y", "Y axis"), ("Z", "Z axis")]),
        _choice("end", "Revolve type", [("full", "Full"), ("one", "One direction"), ("symmetric", "Symmetric")]
                + F.UP_TO_LABELS),
        _num("angle", "Revolve angle", unit="deg", visible=lambda p: p.get("end") in ("one", "symmetric"),
             signed=True),
        *_UP_TO_FIELDS,
        _num("offset", "Stop short by",
             visible=lambda p: p.get("end") == "up_to_face"),
        _check("flip", "Opposite direction", visible=lambda p: p.get("end") == "one" or p.get("end") in F.UP_TO),
        _scope(),
    ],
    "fillet": [
        _sel("edges", "Edges or faces to fillet", {"edge"}),
        _choice("fillet_type", "Type", [("constant", "Constant radius"), ("variable", "Variable radius")]),
        _num("radius", "Radius", minimum=1e-6),
        _sel("vertices", "Vertices (a radius at each)", {"vertex"}, number=True,
             tip="The radius changes smoothly between the vertices. Pick vertices at the ends of the selected edges.",
             visible=lambda p: p.get("fillet_type") == "variable"),
    ],
    "chamfer": [
        _sel("edges", "Edges or faces to chamfer", {"edge"}),
        _choice("chamfer_type", "Type", [("equal", "Equal distance"), ("two", "Two distances"),
                                         ("angle", "Distance and angle")]),
        _num("distance", "Distance", minimum=1e-6),
        _num("distance2", "Distance 2", minimum=1e-6, visible=lambda p: p.get("chamfer_type") == "two"),
        _num("angle", "Angle", unit="deg", visible=lambda p: p.get("chamfer_type") == "angle"),
        _check("flip", "Flip (swap the faces)", visible=lambda p: p.get("chamfer_type") in ("two", "angle")),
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
        _check("flip", "Flip direction"),
    ],
    "offset_surface": [
        _sel("faces", "Faces to offset", {"face"}),
        _num("distance", "Distance (outwards)"),
        _check("flip", "Flip direction"),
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
        _check("flip", "Flip direction", visible=lambda p: F.plane_type(p) is not None),
    ],
    "mirror": [
        *_pattern_of("mirror"),
        {**_ops([("new", "New"), ("add", "Add")]), "visible": lambda p: p.get("type") != "features"},
        _sel("parts", "Parts to mirror", {"part"}, visible=lambda p: p.get("type") != "features"),
        _sel("plane_sel", "Mirror plane", {"plane"}, multi=False),
    ],
    "linear_pattern": [
        *_pattern_of("pattern"),
        {**_ops([("new", "New"), ("add", "Add")]), "visible": lambda p: p.get("type") != "features"},
        _sel("parts", "Parts to pattern", {"part"}, visible=lambda p: p.get("type") != "features"),
        _sel("dir_sel", "Direction (axis, edge or sketch line)", {"axis"}, multi=False),
        _choice("dir_std", "…or world axis", [("", "—"), ("X", "X axis"), ("Y", "Y axis"), ("Z", "Z axis")]),
        _num("spacing", "Distance"),
        _num("count", "Instance count", unit=""),
        _check("flip", "Opposite direction"),
        _check("dir2_on", "Second direction"),
        _sel("dir2_sel", "Second direction (axis, edge or sketch line)", {"axis"}, multi=False,
             visible=lambda p: p.get("dir2_on")),
        _choice("dir2_std", "…or world axis", [("", "—"), ("X", "X axis"), ("Y", "Y axis"), ("Z", "Z axis")],
                visible=lambda p: p.get("dir2_on")),
        _num("spacing2", "Distance 2", visible=lambda p: p.get("dir2_on")),
        _num("count2", "Instance count 2", unit="", visible=lambda p: p.get("dir2_on")),
        _check("flip2", "Opposite second direction", visible=lambda p: p.get("dir2_on")),
    ],
    "circular_pattern": [
        *_pattern_of("pattern"),
        {**_ops([("new", "New"), ("add", "Add")]), "visible": lambda p: p.get("type") != "features"},
        _sel("parts", "Parts to pattern", {"part"}, visible=lambda p: p.get("type") != "features"),
        _sel("axis_sel", "Axis of pattern (axis, edge or sketch line)", {"axis"}, multi=False),
        _choice("axis_std", "…or world axis", [("", "—"), ("X", "X axis"), ("Y", "Y axis"), ("Z", "Z axis")]),
        _num("angle", "Angle", unit="deg"),
        _num("count", "Instance count", unit=""),
    ],
    "boolean": [
        {"t": "ops", "key": "op", "options": [("union", "Union"), ("subtract", "Subtract"), ("intersect", "Intersect")]},
        _sel("tools", "Tools", {"part"}),
        _sel("targets", "Targets", {"part"}, visible=lambda p: p.get("op") != "union"),
        _check("keep_tools", "Keep tools", visible=lambda p: p.get("op") != "union"),
    ],
    "sweep": [
        {"t": "ops", "key": "op", "options": OP_LABELS, "visible": lambda p: p.get("creation") != "surface"},
        {"t": "ops", "key": "op", "options": SURFACE_OP_LABELS, "visible": lambda p: p.get("creation") == "surface"},
        {"t": "ops", "key": "creation", "options": THIN_CREATE_LABELS, "default": "solid"},
        _sel("profiles", "Faces and sketch regions to sweep", {"region", "face"},
             visible=lambda p: p.get("creation") != "surface"),
        _sel("curves", "Sketch curves to sweep (open or closed)", {"path"},
             visible=lambda p: p.get("creation") in ("surface", "thin")),
        *_thin_fields("sweep"),
        _sel("path", "Sweep path (sketch curves or edges)", {"path"}),
        _choice("control", "Profile control", SWEEP_CONTROLS),
        _sel("lock_dir", "Direction (axis, edge or sketch line)", {"axis"}, multi=False,
             visible=lambda p: p.get("control") == "lock"),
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
        {"t": "ops", "key": "op", "options": SURFACE_OP_LABELS, "visible": lambda p: p.get("creation") == "surface"},
        {"t": "ops", "key": "creation", "options": CREATE_LABELS, "default": "solid"},
        _sel("profiles", "Profiles — pick them in order (a vertex or a sketch point may be the first or the last)",
             {"region", "face", "vertex", "sketch_point"}, visible=lambda p: p.get("creation") != "surface"),
        _sel("curves", "Sketch curves or edges to loft through — pick them in order", {"path"},
             visible=lambda p: p.get("creation") == "surface"),
        _check("ruled", "Straight sides (ruled)"),
        {**_choice("start_cond", "Start profile condition", LOFT_END_CHOICES, visible=lambda p: not p.get("ruled")),
         "enabled": lambda p: not p.get("guides_on") and _loft_plain(p) and not _loft_surface(p),
         "why": _LOFT_GUIDES_WHY, "why_if": (_loft_surface, _LOFT_SURFACE_WHY)},
        _num("start_mag", "Magnitude", unit="", signed=True,
             visible=lambda p: not p.get("ruled") and bool(p.get("start_cond"))),
        {**_sel("start_faces", "Adjacent faces", {"face"},
                visible=lambda p: not p.get("ruled") and p.get("start_cond") == "match_tangent"),
         "enabled": lambda p: not p.get("guides_on") and _loft_plain(p) and not _loft_surface(p),
         "why": _LOFT_GUIDES_WHY, "why_if": (_loft_surface, _LOFT_SURFACE_WHY)},
        {**_choice("end_cond", "End profile condition", LOFT_END_CHOICES, visible=lambda p: not p.get("ruled")),
         "enabled": lambda p: not p.get("guides_on") and _loft_plain(p) and not _loft_surface(p),
         "why": _LOFT_GUIDES_WHY, "why_if": (_loft_surface, _LOFT_SURFACE_WHY)},
        _num("end_mag", "Magnitude", unit="", signed=True,
             visible=lambda p: not p.get("ruled") and bool(p.get("end_cond"))),
        {**_sel("end_faces", "Adjacent faces", {"face"},
                visible=lambda p: not p.get("ruled") and p.get("end_cond") == "match_tangent"),
         "enabled": lambda p: not p.get("guides_on") and _loft_plain(p) and not _loft_surface(p),
         "why": _LOFT_GUIDES_WHY, "why_if": (_loft_surface, _LOFT_SURFACE_WHY)},
        {**_check("guides_on", "Guides and continuity", visible=lambda p: not p.get("ruled")),
         "enabled": lambda p: (_loft_surface(p) or not (p.get("start_cond") or p.get("end_cond"))) and _loft_plain(p),
         "why": "Guides cannot be combined with end conditions, a closed loft or a point profile yet: "
                "clear the start and end profile conditions, Closed and the point first"},
        {**_check("closed", "Closed (the last profile joins the first)",
                  visible=lambda p: len(p.get("curves" if _loft_surface(p) else "profiles") or []) >= 3),
         "enabled": lambda p: not (p.get("start_cond") or p.get("end_cond") or p.get("guides_on") or _loft_point(p)),
         "why": "A closed loft cannot be combined with end conditions, guides or a point profile yet: "
                "clear those first"},
        _sel_list("guides", "Guides — one pick is one guide (sketch curves or an edge)", {"path"},
                  visible=lambda p: not p.get("ruled") and bool(p.get("guides_on"))),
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
        _check("flip", "Opposite direction"),
    ],
    "split": [
        _sel("parts", "Parts to split", {"part"}),
        _sel("tools", "Split with — planes, faces, sketch curves or surfaces", {"plane", "face", "path", "part"}),
        {"t": "split_tools", "key": "_split_tools"},
        _check("keep_tools", "Keep tools"),
        {"t": "info", "key": "_info", "text": lambda p: "" if F.split_tools(p) else
         "Pick one or more: each cuts right through. Untick “Keep both sides” to keep only the side its arrow "
         "points to."},
    ],
    "move": [
        _sel("parts", "Parts to move", {"part"}),
        _num("dx", "Move X"),
        _num("dy", "Move Y"),
        _num("dz", "Move Z"),
        _num("rotate", "Rotate", unit="deg"),
        _sel("axis_sel", "Rotate about (axis, edge or sketch line)", {"axis"}, multi=False,
             visible=lambda p: _isnum(p.get("rotate")) is not False),
        _choice("axis_std", "…or world axis", [("", "—"), ("X", "X axis"), ("Y", "Y axis"), ("Z", "Z axis")],
                visible=lambda p: _isnum(p.get("rotate")) is not False),
        _num("scale", "Scale", unit="", minimum=1e-6),
        _sel("center", "Scale about (vertex, default the origin)", {"vertex"}, multi=False,
             visible=lambda p: _isnum(p.get("scale")) is not False and p.get("scale") not in (None, "", 1, 1.0, "1")),
        _check("copy", "Keep the original (make a copy)"),
    ],
    "thread": [
        _sel("faces", "Round faces to thread (holes or shafts)", {"face"}),
        _choice("size", "Size", [("auto", "Automatic (from the diameter)")] + [(x, x) for x in K.ISO_PITCH]
                + [("custom", "Custom")]),
        _num("major", "Major diameter", visible=lambda p: p.get("size") == "custom", minimum=1e-3),
        _num("pitch", "Pitch", visible=lambda p: p.get("size") == "custom", minimum=1e-3),
        _choice("length_mode", "Length", [("full", "Whole face"), ("length", "Set length")]),
        _num("length", "Thread length", visible=lambda p: p.get("length_mode") == "length", minimum=1e-3),
        _check("left_hand", "Left-hand thread"),
        _num("clearance", "Print clearance"),
        {"t": "info", "key": "_info", "text": lambda p: "Real ISO metric thread geometry. Holes get an internal "
                                                       "thread, shafts an external one. For 3D printing, add "
                                                       "about 0.1–0.2 mm clearance."},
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
        {"t": "sketch_choice", "key": "sketch", "label": "Sketch with hole centres"},
        _choice("standard", "Standard", [("clearance", "ISO clearance"), ("tapped", "ISO tapped"),
                                         ("custom", "Custom size"), ("sketch", "Size of the sketch circles")]),
        _choice("size", "Size", [(x, x) for x in F.HOLE_SIZES],
                visible=lambda p: p.get("standard") not in ("custom", "sketch")),
        _choice("fit", "Fit", [("close", "Close"), ("normal", "Normal"), ("loose", "Loose")],
                visible=lambda p: p.get("standard") == "clearance"),
        _num("diameter", "Hole diameter", minimum=1e-6, visible=lambda p: p.get("standard") == "custom"),
        _choice("style", "Hole style", [("simple", "Simple"), ("counterbore", "Counterbore"),
                                        ("countersink", "Countersink")]),
        _num("counterbore_dia", "Counterbore diameter",
             visible=lambda p: p.get("style") == "counterbore" and p.get("standard") in ("custom", "sketch")),
        _num("counterbore_depth", "Counterbore depth",
             visible=lambda p: p.get("style") == "counterbore" and p.get("standard") in ("custom", "sketch")),
        _num("countersink_dia", "Countersink diameter",
             visible=lambda p: p.get("style") == "countersink" and p.get("standard") in ("custom", "sketch")),
        _check("model_thread", "Model the thread (real geometry — slower)", visible=lambda p: p.get("standard") == "tapped"),
        _num("thread_clearance", "Print clearance", visible=lambda p: p.get("standard") == "tapped" and p.get("model_thread")),
        _check("left_hand", "Left-hand thread", visible=lambda p: p.get("standard") == "tapped" and p.get("model_thread")),
        _choice("end", "Termination", [("through", "Through all"), ("blind", "Blind")]),
        _num("depth", "Hole depth", visible=lambda p: p.get("end") == "blind"),
        _check("tip", "Drill point (118°)", visible=lambda p: p.get("end") == "blind"),
        {"t": "info", "key": "_info", "text": lambda p: _hole_info(p)},
    ],
}


def params_to_fields(ftype, p):
    """Selection-field contents for a feature's params."""
    f = {}
    if ftype.startswith("plugin:"):
        from . import plugins
        for spec in plugins.dialog_schema(ftype):
            if spec["t"] == "sel":
                f[spec["key"]] = [tuple(it) for it in p.get(spec["key"]) or []]
        return f
    if ftype in ("mirror", "linear_pattern", "circular_pattern"):
        f["features"] = [("feature", i) for i in p.get("features", [])]
    if ftype in ("extrude", "revolve"):
        u = p.get("up_to") or {}
        f["upto_face"] = [(u["kind"], u["ref"])] if u.get("kind") in ("face", "plane") else []
        f["upto_vertex"] = [("vertex", u["ref"])] if u.get("kind") == "vertex" else []
        f["upto_part"] = [("part", u["id"])] if u.get("kind") == "part" else []
    if ftype in ("extrude", "revolve", "sweep"):
        f["profiles"] = [("region", r) for r in p.get("regions", [])] + [("face", r) for r in p.get("faces", [])]
    if ftype in ("extrude", "revolve", "sweep", "loft"):
        f["curves"] = [("path", r) for r in p.get("curves", [])]
    if ftype in SCOPE_FEATURES:
        f["scope"] = [("part", i) for i in p.get("scope", [])]
    if ftype in ("sm_base", "sm_tab"):
        f["profiles"] = [("region", r) for r in p.get("regions", [])]
    if ftype in ("sm_flange", "sm_hem", "sm_jog"):
        f["edges"] = [("edge", r) for r in p.get("edges", [])]
    if ftype == "sm_convert":
        f["faces"] = [("face", r) for r in p.get("faces", [])]
    if ftype == "sweep":
        f["path"] = [("path", r) for r in p.get("path", [])]
        d = p.get("lock_dir") or {}
        f["lock_dir"] = [("axis", d)] if d and d.get("kind") != "std" else []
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
    if ftype == "move":
        a = p.get("axis") or {}
        f["axis_sel"] = [("axis", a)] if a and a.get("kind") != "std" else []
        f["center"] = [("vertex", p["center"])] if p.get("center") else []
    if ftype == "revolve":
        ax = p.get("axis") or {}
        f["axis_sel"] = [("axis", ax)] if ax and ax.get("kind") != "std" else []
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
        f["scope"] = [("part", i) for i in p.get("scope", [])]
    if ftype == "fill":                 # one field holds model edges and sketch curves; guides are vertices
        f["edges"] = [_fill_item(e) for e in p.get("edges", [])]
        f["guides"] = [("vertex", r) for r in p.get("guides", [])]
        f["scope"] = [("part", i) for i in p.get("scope", [])]
    if ftype == "enclose":              # one field holds parts, faces and planes, one entity each
        f["entities"] = [(e["kind"], e["ref"]) for e in p.get("entities", [])]
        f["scope"] = [("part", i) for i in p.get("scope", [])]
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
        d2 = p.get("dir2") or {}
        f["dir2_sel"] = [("axis", d2)] if d2 and d2.get("kind") != "std" else []
    if ftype == "circular_pattern":
        f["parts"] = [("part", i) for i in p.get("parts", [])]
        a = p.get("axis") or {}
        f["axis_sel"] = [("axis", a)] if a and a.get("kind") != "std" else []
    if ftype == "boolean":
        f["tools"] = [("part", i) for i in p.get("tools", [])]
        f["targets"] = [("part", i) for i in p.get("targets", [])]
    return f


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


def fields_to_params(ftype, fields, p):
    if ftype.startswith("plugin:"):
        from . import plugins
        for spec in plugins.dialog_schema(ftype):
            if spec["t"] == "sel":
                p[spec["key"]] = [[k, r] for k, r in fields.get(spec["key"], [])]
        return
    if ftype in SCOPE_FEATURES:
        p["scope"] = [r for k, r in fields.get("scope", [])]
    if ftype in ("sm_base", "sm_tab"):
        p["regions"] = [r for k, r in fields.get("profiles", []) if k == "region"]
    if ftype in ("sm_flange", "sm_hem", "sm_jog"):
        p["edges"] = [r for k, r in fields.get("edges", []) if k == "edge"]
    if ftype == "sm_convert":
        p["faces"] = [r for k, r in fields.get("faces", []) if k == "face"]
    if ftype in ("mirror", "linear_pattern", "circular_pattern"):
        p["features"] = [r for k, r in fields.get("features", []) if k == "feature"]
    if ftype in ("extrude", "revolve"):
        key = {"up_to_face": "upto_face", "up_to_vertex": "upto_vertex", "up_to_part": "upto_part"}.get(p.get("end"))
        sel = fields.get(key, []) if key else []
        if sel:
            k, r = sel[0]
            p["up_to"] = {"kind": "part", "id": r} if k == "part" else {"kind": k, "ref": r}
        else:
            p.pop("up_to", None)             # no target picked, or an end that has none: keep no stale reference
    if ftype in ("extrude", "revolve", "sweep"):
        p["regions"] = [r for k, r in fields.get("profiles", []) if k == "region"]
        p["faces"] = [r for k, r in fields.get("profiles", []) if k == "face"]
    if ftype in ("extrude", "revolve", "sweep", "loft"):
        curves = [r for k, r in fields.get("curves", [])]
        if curves:
            p["curves"] = curves
        else:
            p.pop("curves", None)            # a solid feature saves no curves key
    if ftype == "sweep":
        p["path"] = [r for k, r in fields.get("path", [])]
        lock = [r for k, r in fields.get("lock_dir", [])]
        if p.get("control") == "lock" and lock:
            p["lock_dir"] = lock[0]
        else:
            p.pop("lock_dir", None)
        if not p.get("control"):
            p.pop("control", None)           # None saves no key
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
            p["axis"] = {"kind": "std", "name": p.get("axis_std") or "Z"}
        sel = fields.get("center", [])
        if sel:
            p["center"] = sel[0][1]
        else:
            p.pop("center", None)
    if ftype == "revolve":
        sel = fields.get("axis_sel", [])
        if sel:
            p["axis"] = sel[0][1]
            p["axis_std"] = ""
        elif p.get("axis_std"):
            p["axis"] = {"kind": "std", "name": p["axis_std"]}
        else:
            p["axis"] = {}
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
    if ftype in ("mirror", "linear_pattern", "circular_pattern"):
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
            p["dir2"] = sel2[0][1]
            p["dir2_std"] = ""
        else:
            p["dir2"] = {"kind": "std", "name": p.get("dir2_std") or "Y"}
    if ftype == "circular_pattern":
        sel = fields.get("axis_sel", [])
        if sel:
            p["axis"] = sel[0][1]
            p["axis_std"] = ""
        else:
            p["axis"] = {"kind": "std", "name": p.get("axis_std") or "Z"}
    if ftype == "boolean":
        p["tools"] = [r for k, r in fields.get("tools", [])]
        p["targets"] = [r for k, r in fields.get("targets", [])]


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


def _describe_field(spec, p):
    kind = spec["t"]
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
        out["options"] = _plain(spec.get("options") or [])
        if "default" in spec:
            out["default"] = spec["default"]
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
    ModelState the feature is built on; no rule needs it yet."""
    p = dict(params or {})
    fields = [_describe_field(s, p) for s in _schema_for(ftype, p)]
    return {"type": ftype, "fields": fields, "custom": [f["key"] for f in fields if not f["standard"]]}


def custom_feature_types():
    """The feature types in SCHEMAS with at least one hand-built row (a row the schema cannot describe fully), less
    the SERVED_TYPES: their server dialog describes every row with the standard kinds (derived_describe)."""
    return sorted(t for t, rows in SCHEMAS.items()
                  if t not in SERVED_TYPES and any(r["t"] not in STANDARD_KINDS and r["t"] not in SIMPLE_KINDS
                                                   for r in rows))


def startable_feature_types():
    """The feature types a client can start a dialog for (I6.1): those with a schema that also make default
    parameters and have a label (SCHEMAS holds a stub or two that are not features yet), sorted. Python-feature and
    plugin types are never listed: the desktop adds them to SCHEMAS and FEATURE_LABELS when it loads them, so the
    answer would depend on what the process has imported. They are told apart by their type string."""
    from .plugins import is_plugin_type
    from .pyfeature.registry import is_python_type
    return sorted(t for t in SCHEMAS if t in F.FEATURE_LABELS and not is_python_type(t) and not is_plugin_type(t))


# ---------------------------------------------------------------------- Derived in the Browser client (I10.2)
# The desktop draws SCHEMAS["derived"] with its own widgets (freeshape/ui/dialogs.py `_make_derived_*`). The server's
# dialog describes the same rows with standard kinds, filled from the Document the dialog is on (a DerivedContext the
# session makes), and changes the params with the desktop's rules, in the desktop's order of keys, so a Derived made
# in the browser saves the bytes the desktop saves for the same choices. Folder mode offers only a source in this
# Document: another Document and a Version pin stay on the desktop. Hosted mode (a context with `cross`) also offers
# another Document at one of its Versions.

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
    cross: object = None    # hosted: the LinkRows of the source (studios, package and configs are then of its Version)


def _scoped(src):
    return bool(src.get("document") or src.get("version"))


# ------------------------------------------------------------------ another Document's rows (hosted-versions I4.1)
# Shared by every dialog whose source can be another hosted Document (Derived; the Variable Studio reference).

class LinkRows(NamedTuple):
    documents: list         # [(id, name)] the person may view, never the linking Document
    versions: list          # Version names of the source's Document, newest first ([]: none, or it may not be viewed)
    viewable: bool          # False: the source names a Document the person may not view (its name is not told)
    newest: object          # callable document id -> its newest Version name, "" for none


def link_rows(rows, src):
    """The "source_document" and "source_version" choice rows of the source `src`, visible when it names another
    Document."""
    doc, version = src.get("document") or "", src.get("version") or ""
    docs = [[i, n] for i, n in rows.documents]
    if doc and doc not in dict(rows.documents):
        docs.append([doc, "A Document you cannot view"])
    vers = [[v, v] for v in rows.versions]
    if version not in rows.versions:
        vers.append([version, version or "— no Versions —"])

    def row(key, label, options):
        return {"key": key, "kind": "choice", "standard": True, "visible": bool(doc), "label": label,
                "options": options}
    return [row("source_document", "Document name", docs), row("source_version", "Version", vers)]


def link_values(rows, src):
    return {"source_document": {"value": src.get("document") or ""},
            "source_version": {"value": src.get("version") or ""}}


def link_set(key, value, rows, src):
    """The {"document", "version"} a change of one of link_rows' rows pins: another Document at its newest Version, or
    another Version of the same one."""
    if key == "source_document":
        return {"document": value, "version": rows.newest(value)}
    return {"document": src.get("document"), "version": value}


def _other(src, ctx):
    """Whether the source is another Document the dialog can show (hosted only)."""
    return ctx.cross is not None and bool(src.get("document"))


def _locked(src, ctx):
    """Whether the source is one only the desktop changes."""
    return _scoped(src) and not _other(src, ctx)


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


def _cross_studio(tab, name, document, version):
    """studio_source for a Part Studio of another Document; `tab` "" until one is chosen."""
    from . import links as L
    return L.studio_source(SimpleNamespace(id=tab, name=name), document=document, version=version)


def derived_note(params, ctx):
    """The note under the Part Studio chooser when nothing was just refused or unticked (the desktop's fill)."""
    src = params.get("source") or {}
    if _locked(src, ctx):
        return DERIVED_SCOPED
    err = ctx.why or (ctx.package or {}).get("error") or ""
    if err:
        return "⚠ " + err
    return "" if ctx.studios or _other(src, ctx) else DERIVED_NO_SOURCE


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
        base        choice: "origin" or one of the ticked connectors; shown once a Location is chosen
    Hosted (ctx.cross): Another Document is enabled, link_rows' Document and Version rows follow `document`, and
    `source` then lists the Part Studios of that Version."""
    p = params or {}
    src = p.get("source") or {}
    place = p.get("placement") or {}

    def row(key, kind, label, **more):
        return {"key": key, "kind": kind, "standard": True, "visible": True, "label": label, **more}
    tab = src.get("tab")
    studios = [[t, n] for t, n in ctx.studios]
    locked = _locked(src, ctx)
    if tab and (locked or tab not in dict(ctx.studios)):
        suffix = DESKTOP_ONLY if locked else "not in this Version" if _other(src, ctx) else "not in this Document"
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
            disabled={"version": DESKTOP_ONLY, **({} if ctx.cross is not None else {"other": DESKTOP_ONLY})}),
        *(link_rows(ctx.cross, src) if ctx.cross is not None else ()),
        row("source", "choice", "Part Studio", options=[["", "— choose a Part Studio —"], *studios], picker="studio",
            disabled={tab: DESKTOP_ONLY} if tab and locked else {}),
        row("config", "choice", "Configuration", options=[["", DERIVED_ACTIVE_CONFIG], *cfgs],
            visible=bool(cfgs) and not locked),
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
    return {**(link_values(ctx.cross, src) if ctx.cross is not None else {}),
            "document": {"value": doc}, "source": {"value": src.get("tab") or ""},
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
    if key == "document" and value == "other" and ctx.cross is not None:
        if src.get("document"):
            return DerivedSet("", None, False)
        if not ctx.cross.documents:
            return DerivedSet("There is no other Document you can view", None, False)
        pins = [(i, ctx.cross.newest(i)) for i, _n in ctx.cross.documents]
        doc, version = next((pin for pin in pins if pin[1]), pins[0])
        for k in DERIVED_TICKS:
            p[k] = []
        p["source"] = _cross_studio("", "", doc, version)
        _write_placement(p, ctx)
        return DerivedSet("", None, True)
    if key in ("source_document", "source_version") and _other(src, ctx):
        pin = link_set(key, value, ctx.cross, src)
        if (pin["document"], pin["version"]) == (src.get("document"), src.get("version")):
            return DerivedSet("", None, False)
        if pin["document"] == src.get("document"):     # another Version: the same studio, ticks and configuration
            p["source"] = {**src, **pin}
        else:
            for k in DERIVED_TICKS:
                p[k] = []
            p["source"] = _cross_studio("", "", pin["document"], pin["version"])
        _write_placement(p, ctx)
        return DerivedSet("", None, True)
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
        if value and value == src.get("tab") and not _locked(src, ctx):
            return DerivedSet("", None, False)
        names = dict(ctx.studios)
        if value and value not in names:
            return DerivedSet(DESKTOP_ONLY if _locked(src, ctx) else "That Part Studio is not in this Document",
                              None, False)
        for k in DERIVED_TICKS:               # another source: its own parts and sketches
            p[k] = []
        from . import links as L
        if _other(src, ctx):
            p["source"] = _cross_studio(value, names.get(value, ""), src["document"], src.get("version"))
        else:
            p["source"] = L.studio_source(SimpleNamespace(id=value, name=names[value])) if value else {}
        _write_placement(p, ctx)
        return DerivedSet("", None, True)
    if key == "config":
        # I1.8: the desktop's way of naming a configuration (ui/assembly_ui.py insert_studio_parts, the drawing
        # sources): the source dict as studio_source writes it, then "config"; none named: no key. The tick lists
        # stay (a part keeps its id across configurations); the package is read again in the new configuration.
        if _locked(src, ctx):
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
    for spec in (s for s in schema if s["t"] == "sel"):
        k = spec["key"]
        if k not in out:
            continue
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
    if key == "type" and ftype in ("mirror", "linear_pattern", "circular_pattern"):
        fk = "features" if value == "features" else "parts"
        if fk in out:
            active = fk
    if key == "end" and ftype in ("extrude", "revolve"):
        fk = _UPTO_FIELD.get(value)
        if fk in out:
            active = fk
    if key == "creation" and ftype in ("extrude", "revolve", "sweep", "loft") and value == "surface" \
            and p.get("op", "add") not in ("new", "add"):
        p["op"] = "add"
    if key == "creation" and ftype == "loft" and value == "surface" and "curves" in out:
        active = "curves"
    if key == "creation" and ftype in ("extrude", "revolve", "sweep") and value == "thin":
        for k, v in (("thickness1", 1.0), ("thickness2", 0.0)):
            p.setdefault(k, v)
        if "curves" in out:
            active = "curves"
    if key == "control" and ftype == "sweep" and value == "lock" and "lock_dir" in out:
        active = "lock_dir"
    if key == "draft" and value and ftype == "extrude" and not p.get("draft_angle"):
        p["draft_angle"] = 5.0
    if key in _STD_AXIS_FIELD and value and _STD_AXIS_FIELD[key] in out:
        out[_STD_AXIS_FIELD[key]] = []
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
    `built` (before the first preview) it is worked out from the profile as the runner starts out."""
    if p.get("end") == "through":
        return None
    profs = F._profiles(base_state, p)
    if not profs:
        return None
    infos = [K.face_info(f) for f in profs]
    area = sum(i["area"] for i in infos) or 1.0
    origin = sum(np.array(i["c"]) * i["area"] for i in infos) / area
    depth, flip = F.signed_extent(p.get("depth", 10), p.get("flip"))
    got = getattr(built, "extrude_dirs", {}).get(fid) if built is not None and fid is not None else None
    if got is not None:
        went = np.asarray(got, float)
    else:
        n = np.asarray(F._profile_normal(base_state, p, profs), float)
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
# Folder mode offers only a Studio in this Document: another Document and a Version pin stay on the desktop. Hosted mode
# (a context with `cross`) also offers another Document at one of its Versions, as a Derived does.

VSREF_NO_STUDIO = "— no Variable Studio in this Document —"
VSREF_SCOPED = ("⚠ This reference reads another Document or a Version of this one: change that on the desktop. "
                "Choose a Variable Studio here to read this Document instead.")
VSREF_GROUP = "vsref_names"


class VsrefContext(NamedTuple):
    studios: list           # [(tab id, name)]: the Variable Studio tabs of this Document, in manifest order
    names: list             # the variable names the chosen Studio defines now, in table order (none: no Studio chosen)
    why: str = ""           # hosted: why the other Document's Version cannot be read, "" when it can
    cross: object = None    # hosted: the LinkRows of the source (studios and names are then of its Version)


def vsref_source(tab_id, name, document=None, version=None):
    """The source dict of a Variable Studio tab (the desktop's `_ref_source`): of this Document, or of another one at
    `version`."""
    src = {"kind": "variables", "tab": tab_id, "name": name}
    if document:
        src.update(document=document, version=version)
    return src


def vsref_names_of(rows, values):
    """The names a Variable Studio defines, in table order: each distinct row name that evaluated."""
    return [n for n in dict.fromkeys(str(r.get("name") or "").strip() for r in rows) if n in values]


def vsref_default(params, ctx):
    """The desktop's start: a reference with no Studio takes the first Variable Studio tab of this Document, or of
    the other Document's Version it names. True when it chose one."""
    src = params.get("source") or {}
    if src.get("tab") or not ctx.studios:
        return False
    params["source"] = vsref_source(*ctx.studios[0], src.get("document"), src.get("version"))
    return True


def _vsref_name_options(params, ctx):
    listed = params.get("names") or []
    return [[n, n] for n in ctx.names] + [[n, f"{n}  (not in the Studio)"] for n in listed if n not in ctx.names]


def vsref_describe(params, ctx):
    """The Variable Studio reference dialog, every row a standard kind:
        source  choice of this Document's Variable Studio tabs; a source in another Document is listed with
                `disabled` {tab: "Desktop only for now"}
        _note   info: the desktop's words when the source is in another Document or a Version
        names   ticks: the chosen Studio's variable names, every one ticked when `names` is not stored
    Hosted (ctx.cross): a `document` choice (This Document / Another Document) and link_rows' Document and Version rows
    come first, and `source` then lists the Variable Studios of that Version."""
    p = params or {}
    src = p.get("source") or {}
    tab = src.get("tab")
    studios = [[t, n] for t, n in ctx.studios]
    locked, other = _locked(src, ctx), _other(src, ctx)
    if tab and (locked or tab not in dict(ctx.studios)):
        where = DESKTOP_ONLY if locked else "not in this Version" if other else "not in this Document"
        studios.append([tab, f"{src.get('name') or tab} ({where})"])
    if not studios:
        none = VSREF_NO_STUDIO
        if other:
            none = "— no Variable Studio in this Version —" if src.get("version") else "— choose a Version first —"
        studios = [["", none]]
    rows = []
    if ctx.cross is not None:
        rows = [{"key": "document", "kind": "choice", "standard": True, "visible": True, "label": "Document",
                 "options": [["this", "This Document"], ["other", "Another Document"],
                             ["version", "A Version of this Document"]], "disabled": {"version": DESKTOP_ONLY}},
                *link_rows(ctx.cross, src)]
    note = VSREF_SCOPED if locked else f"⚠ {ctx.why}" if ctx.why else ""
    fields = [
        *rows,
        {"key": "source", "kind": "choice", "standard": True, "visible": True, "label": "Variable Studio",
         "options": studios, "disabled": {tab: DESKTOP_ONLY} if tab and locked else {}},
        {"key": "_note", "kind": "info", "standard": True, "visible": True, "text": note},
        {"key": "names", "kind": "ticks", "standard": True, "visible": True, "label": "Variables",
         "options": _vsref_name_options(p, ctx), "group": VSREF_GROUP},
    ]
    return {"type": "variable_studio_ref", "fields": fields, "custom": []}


def vsref_values(params, ctx):
    """{key: {"value"}} of the reference dialog's rows."""
    p = params or {}
    listed = p.get("names")
    src = p.get("source") or {}
    linked = {}
    if ctx.cross is not None:
        scope = "other" if src.get("document") else "version" if src.get("version") else "this"
        linked = {"document": {"value": scope}, **link_values(ctx.cross, src)}
    return {**linked, "source": {"value": src.get("tab") or ""},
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
    other = _other(src, ctx)
    if key == "document" and ctx.cross is not None:
        if value == "version":
            return VsrefSet(DESKTOP_ONLY, False)
        if value == "other":
            if src.get("document"):
                return VsrefSet("", False)
            if not ctx.cross.documents:
                return VsrefSet("There is no other Document you can view", False)
            pins = [(i, ctx.cross.newest(i)) for i, _n in ctx.cross.documents]
            doc, version = next((pin for pin in pins if pin[1]), pins[0])
            p.pop("names", None)
            p["source"] = vsref_source("", "", doc, version)
            return VsrefSet("", True)
        if not _scoped(src):
            return VsrefSet("", False)
        p.pop("names", None)
        p["source"] = {}
        return VsrefSet("", True)
    if key in ("source_document", "source_version") and other:
        pin = link_set(key, value, ctx.cross, src)
        if (pin["document"], pin["version"]) == (src.get("document"), src.get("version")):
            return VsrefSet("", False)
        if pin["document"] == src.get("document"):     # another Version: the same Studio and ticks
            p["source"] = {**src, **pin}
        else:
            p.pop("names", None)
            p["source"] = vsref_source("", "", pin["document"], pin["version"])
        return VsrefSet("", True)
    if key == "source":
        if value and value == src.get("tab") and not _locked(src, ctx):
            return VsrefSet("", False)
        names = dict(ctx.studios)
        if value not in names:
            where = "Version" if other else "Document"
            return VsrefSet(DESKTOP_ONLY if _locked(src, ctx) else f"That Variable Studio is not in this {where}",
                            False)
        p.pop("names", None)
        pin = (src.get("document"), src.get("version")) if other else ()
        p["source"] = vsref_source(value, names[value], *pin)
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
