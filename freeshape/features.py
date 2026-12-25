"""Parametric features and the regeneration engine.

A feature is a plain dict: {"id", "type", "name", "suppressed", "params": {...}}.
Rebuilding replays features in order into a ModelState. Geometry references
(faces, edges, sketch regions) are stored as geometric signatures and re-found
after every rebuild, so editing an earlier feature doesn't break later ones
in the common cases.
"""
from __future__ import annotations

import base64
import json
import math
import os
import re
import tempfile
import types
from dataclasses import dataclass, field

import numpy as np

from . import kernel as K
from . import naming as N
from .i18n import N_, filled
from .sketch import Sketch
from .expr import parse_number, var_names

DEFAULT_COLOR = (0.60, 0.74, 0.85)      # Onshape-style steel blue

# Muted colours for new parts, in creation order (the first is DEFAULT_COLOR). Mid-light so they read on light and dark themes.
PART_PALETTE = (
    DEFAULT_COLOR,              # steel blue
    (0.93, 0.66, 0.45),         # apricot
    (0.55, 0.78, 0.60),         # sage green
    (0.84, 0.58, 0.68),         # dusty rose
    (0.72, 0.66, 0.88),         # lavender
    (0.90, 0.80, 0.45),         # mustard
    (0.50, 0.78, 0.78),         # teal
    (0.80, 0.62, 0.52),         # clay
    (0.66, 0.76, 0.46),         # olive
    (0.62, 0.68, 0.80),         # slate blue
)


def palette_color(n):
    """Colour for the n-th part (1-based) created in a replay."""
    return PART_PALETTE[(n - 1) % len(PART_PALETTE)]

# Front doors (I7.9): a named way in to a feature type, stored as the type plus a `front` marker in its params.
# A Boundary surface is a surface loft; `run_loft` ignores the marker. This is the one place that reads it:
# a label, icon, dialog or error that depends on the door asks `front_kind`.
FRONT_DOORS = {"boundary_surface": ("loft", "Boundary surface")}


def front_kind(feature):
    """The front door a feature was made through ("boundary_surface"), or None for a plain feature."""
    kind = (feature.get("params") or {}).get("front") if isinstance(feature, dict) else None
    return kind if kind in FRONT_DOORS and FRONT_DOORS[kind][0] == feature.get("type") else None


def door_kind(feature):
    """What to show for a feature: its front door when it has one, else its type. Picks labels, icons, schemas."""
    return front_kind(feature) or feature["type"]


def boundary_wording(msg):
    """A surface loft's error in the Boundary surface's words (U curves are the loft's curves, V curves its guides)."""
    for old, new in (("Add a second guide: a surface loft with guides needs at least two",
                      "Add a second V curve: a Boundary surface with V curves needs at least two"),
                     ("Loft guides need OpenCascade 8.0 or newer",
                      "Boundary surface with V curves needs OpenCascade 8.0 or newer"),
                     ("Select at least two profiles, in order", "Select at least two U curves, in order"),
                     ("Select sketch curves to loft", "Select the U curves"),
                     ("Guides need a smooth loft — untick Straight sides (ruled)",
                      "V curves need a smooth surface — untick Straight sides (ruled)"),
                     ("A closed surface loft and guides cannot be combined yet",
                      "A Boundary surface cannot have V curves and be closed")):
        msg = msg.replace(old, new)
    msg = re.sub(r"\b[Gg]uide (\d+)", r"V curve \1", msg)
    return re.sub(r"\b[Pp]rofile (\d+)", r"U curve \1", msg)


FEATURE_LABELS = {
    "sketch": "Sketch", "extrude": "Extrude", "revolve": "Revolve", "fillet": "Fillet",
    "chamfer": "Chamfer", "shell": "Shell", "plane": "Plane", "axis": "Axis", "mirror": "Mirror",
    "linear_pattern": "Linear pattern", "circular_pattern": "Circular pattern",
    "curve_pattern": "Curve pattern", "point_pattern": "Point pattern",
    "boolean": "Boolean", "import": "Import", "hole": "Hole", "variable": "Variable", "measure_value": "Variable",
    "variable_studio_ref": "Variable Studio reference",
    "derived": "Derived",
    "mate_connector": "Mate connector",
    "context": "Context",
    "sweep": "Sweep", "rib": "Rib", "loft": "Loft", "draft": "Draft", "split": "Split", "move": "Transform", "thread": "Thread",
    "sm_base": "Sheet metal", "sm_flange": "Flange", "sm_hem": "Hem", "sm_jog": "Jog", "sm_tab": "Tab",
    "sm_convert": "Convert to sheet metal", "delete_face": "Delete face", "move_face": "Move face", "offset_surface": "Offset surface",
    "thicken": "Thicken", "enclose": "Enclose", "fill": "Fill",
    "delete_part": "Delete part",
    "canvas": "Canvas",
}

# ISO metric screw data (coarse threads).  clearance: close / normal / loose (ISO 273)
HOLE_SIZES = ["M1.6", "M2", "M2.5", "M3", "M4", "M5", "M6", "M8", "M10", "M12", "M14", "M16", "M18", "M20", "M22", "M24"]
CLEARANCE = {"M1.6": (1.7, 1.8, 2.0), "M2": (2.2, 2.4, 2.6), "M2.5": (2.7, 2.9, 3.1), "M3": (3.2, 3.4, 3.6), "M4": (4.3, 4.5, 4.8),
             "M5": (5.3, 5.5, 5.8), "M6": (6.4, 6.6, 7.0), "M8": (8.4, 9.0, 10.0), "M10": (10.5, 11.0, 12.0),
             "M12": (13.0, 13.5, 14.5), "M14": (15.0, 15.5, 16.5), "M16": (17.0, 17.5, 18.5),
             "M18": (19.0, 20.0, 21.0), "M20": (21.0, 22.0, 24.0), "M22": (23.0, 24.0, 26.0),
             "M24": (25.0, 26.0, 28.0)}
TAP_DRILL = {"M1.6": 1.25, "M2": 1.6, "M2.5": 2.05, "M3": 2.5, "M4": 3.3, "M5": 4.2, "M6": 5.0, "M8": 6.8, "M10": 8.5,
             "M12": 10.2, "M14": 12.0, "M16": 14.0, "M18": 15.5, "M20": 17.5, "M22": 19.5, "M24": 21.0}
COUNTERBORE = {"M1.6": (3.5, 1.7), "M2": (4.4, 2.2), "M2.5": (5.5, 2.7), "M3": (6.5, 3.3), "M4": (8.0, 4.4), "M5": (10.0, 5.4),
               "M6": (11.0, 6.4), "M8": (15.0, 8.6), "M10": (18.0, 10.8), "M12": (20.0, 13.0), "M14": (24.0, 14.6), "M16": (26.0, 16.6), "M18": (30.0, 18.6),
               "M20": (33.0, 20.6), "M22": (36.0, 22.8), "M24": (40.0, 24.8)}  # socket head
COUNTERSINK = {"M1.6": 3.6, "M2": 4.4, "M2.5": 5.5, "M3": 6.3, "M4": 9.4, "M5": 10.4, "M6": 12.6, "M8": 17.3, "M10": 20.0,
               "M12": 24.0, "M14": 30.8, "M16": 33.6, "M20": 40.3}  # 90° flat head; no standard value above M20 (ISO 10642)
# nuts: (width across flats, thickness) — hex ISO 4032, square DIN 562
HEX_NUT = {"M2": (4.0, 1.6), "M2.5": (5.0, 2.0), "M3": (5.5, 2.4), "M4": (7.0, 3.2), "M5": (8.0, 4.7),
           "M6": (10.0, 5.2), "M8": (13.0, 6.8), "M10": (16.0, 8.4), "M12": (18.0, 10.8)}
SQUARE_NUT = {"M2": (4.0, 1.2), "M2.5": (5.0, 1.6), "M3": (5.5, 1.8), "M4": (7.0, 2.2), "M5": (8.0, 2.7),
              "M6": (10.0, 3.2), "M8": (13.0, 4.0), "M10": (17.0, 5.0), "M12": (19.0, 6.0)}
NUT_TYPES = [("none", "None"), ("hex", "Hex nut"), ("square", "Square nut")]

# Thread feature: flank angle (included, degrees) and radial room for printed threads (mm per part)
THREAD_PROFILES = [("iso", "60° ISO / UN"), ("bsp", "55° BSP / Whitworth"), ("custom", "Custom angle")]
THREAD_PROFILE_ANGLE = {"iso": 60.0, "bsp": 55.0}
THREAD_FITS = [("none", "Exact size"), ("close", "Close (0.1 mm)"), ("normal", "Normal (0.15 mm)"),
               ("loose", "Loose (0.25 mm)"), ("custom", "Custom")]
THREAD_FIT_CLEARANCE = {"none": 0.0, "close": 0.1, "normal": 0.15, "loose": 0.25}


def thread_angle(p):
    """Included flank angle a Thread feature's params ask for (60° for threads from before the option)."""
    prof = p.get("profile", "iso")
    return float(p.get("angle", 60.0)) if prof == "custom" else THREAD_PROFILE_ANGLE.get(prof, 60.0)


def thread_clearance(p):
    """Radial clearance (mm) a Thread feature's params ask for. Threads from before the presets have
    no "fit" and keep their own clearance number."""
    fit = p.get("fit", "custom")
    if fit in THREAD_FIT_CLEARANCE:
        return THREAD_FIT_CLEARANCE[fit]
    return float(p.get("clearance", 0) or 0)


def hole_centres(sketch):
    """Hole positions in a sketch: its points and the centres of its circles.
    Returns ([(u, v)], [circle diameter or None])."""
    centres, sizes = [], []
    for eid, e in sketch.entities.items():
        if e["type"] == "point" and not e.get("virtual"):
            centres.append(tuple(sketch.points[e["p"]]))
            sizes.append(None)
        elif e["type"] == "circle":
            centres.append(tuple(sketch.points[e["c"]]))
            sizes.append(None if e.get("construction") else 2 * float(e["r"]))
    return centres, sizes


def hole_dims(p):
    """(drill diameter, counterbore (dia, depth) or None, countersink dia or None, label). An ISO hole with "Own
    counterbore / countersink sizes" ticked takes those sizes from the boxes, like a custom one."""
    std = p.get("standard", "custom")
    if std in ("clearance", "tapped") and p.get("own_dims") and p.get("size", "M4") in TAP_DRILL:
        d, _cb, _cs, label = hole_dims(dict(p, own_dims=False))
        style = p.get("style", "simple")
        cb = (float(p.get("counterbore_dia", 9)), float(p.get("counterbore_depth", 3))) if style == "counterbore" else None
        cs = float(p.get("countersink_dia", 10)) if style == "countersink" else None
        return d, cb, cs, label
    if std == "sketch":
        style = p.get("style", "simple")
        cb = (float(p.get("counterbore_dia", 9)), float(p.get("counterbore_depth", 3))) if style == "counterbore" else None
        cs = float(p.get("countersink_dia", 10)) if style == "countersink" else None
        return 1.0, cb, cs, N_("Size of the sketch circles")
    size = p.get("size", "M4")
    style = p.get("style", "simple")
    if std == "custom" or size not in TAP_DRILL:
        cb = (float(p.get("counterbore_dia", 9)), float(p.get("counterbore_depth", 3))) if style == "counterbore" else None
        cs = float(p.get("countersink_dia", 10)) if style == "countersink" else None
        return float(p.get("diameter", 5)), cb, cs, f"Ø{float(p.get('diameter', 5)):g}"
    if std == "tapped":
        d = TAP_DRILL[size]
        label = filled(N_("{size} tapped"), size=size)
    else:
        d = CLEARANCE[size][{"close": 0, "normal": 1, "loose": 2}.get(p.get("fit", "normal"), 1)]
        label = filled(N_("{size} clearance"), size=size)
    cb = COUNTERBORE[size] if style == "counterbore" else None
    cs = None
    if style == "countersink":
        if size not in COUNTERSINK:
            raise K.KernelError(f"No standard countersink for {size}: use a counterbore or a custom size")
        cs = COUNTERSINK[size]
    return d, cb, cs, label


@dataclass
class Part:
    id: str
    name: str
    shape: object
    color: tuple = DEFAULT_COLOR
    face_colors: dict = None      # face index -> (r, g, b), e.g. from a coloured STEP file
    reference: bool = False       # a stored neighbour restored by a Context feature: shown, never edited


class PartMap(dict):
    """Part id -> Part, that also accepts a studio's pre-I1.4 <fid>:<counter> ids through `aliases`
    (old id -> new id): a direct lookup by a stale id -- baked into an assembly instance, a drawing source,
    or any other code that looks a part up by id -- still finds it, with no caller needing to know about
    the rename. Iteration (keys/values/items/len) only ever sees the current ids; aliases are consulted
    only when a direct lookup misses."""
    def __init__(self, *args, aliases=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.aliases = dict(aliases) if aliases else {}

    def __missing__(self, key):
        new = self.aliases.get(key)
        if new is not None and new != key and dict.__contains__(self, new):
            return dict.__getitem__(self, new)
        raise KeyError(key)

    def get(self, key, default=None):
        try:
            return self[key]
        except KeyError:
            return default

    def __contains__(self, key):
        if dict.__contains__(self, key):
            return True
        new = self.aliases.get(key)
        return new is not None and new != key and dict.__contains__(self, new)


def _surface_key_match(a, b, tol):
    """Do two faces lie on the same underlying surface (same plane, or same cylinder)?"""
    if a["type"] != b["type"]:
        return False
    if "n" in a and "n" in b:
        na, nb = np.array(a["n"]), np.array(b["n"])
        if na @ nb < 1 - 1e-6:
            return False
        return abs(na @ np.array(a["c"]) - nb @ np.array(b["c"])) < tol
    if "r" in a and "r" in b:
        if abs(a["r"] - b["r"]) > tol or abs(abs(np.dot(a["axis"], b["axis"])) - 1) > 1e-6:
            return False
        d = np.array(b["axis_p"]) - np.array(a["axis_p"])
        ax = np.array(a["axis"])
        return np.linalg.norm(d - (d @ ax) * ax) < tol
    return False


def carry_face_colors(old: Part, new_shape):
    """After a feature changes a part, keep the colours of faces that are still there —
    including faces that were trimmed (they stay on the same plane or cylinder)."""
    if not old.face_colors:
        return None
    old_faces = K.faces(old.shape)
    lo, hi = K.bbox(old.shape)
    tol = 1e-6 * (1 + float(np.linalg.norm(hi - lo)))
    sigs = []
    for i, col in old.face_colors.items():
        if i < len(old_faces):
            f = old_faces[i]
            flo, fhi = K.bbox(f)
            sigs.append((K.face_info(f), flo - tol * 10, fhi + tol * 10, col))
    out = {}
    for j, f in enumerate(K.faces(new_shape)):
        inf = K.face_info(f)
        c = np.array(inf["c"])
        # 1) unchanged face: same centre and area
        for oi, flo, fhi, col in sigs:
            if abs(oi["area"] - inf["area"]) <= 1e-6 * max(oi["area"], 1) and np.linalg.norm(np.array(oi["c"]) - c) < tol * 10:
                out[j] = col
                break
        else:
            # 2) trimmed face: same surface, and it sits within the old face's extent
            nlo, nhi = K.bbox(f)
            for oi, flo, fhi, col in sigs:
                if _surface_key_match(oi, inf, tol * 10) and np.all(nlo >= flo) and np.all(nhi <= fhi):
                    out[j] = col
                    break
    return out or None


@dataclass
class SketchResult:
    plane: K.Plane
    sketch: Sketch
    regions: list            # TopoDS_Face list
    region_info: list        # signature per region (see region_signature)
    bb: tuple = None         # (lo, hi) of all regions, for position-relative matching
    # Element names built from the sketch entity ids (naming.name_sketch): `named` names every region
    # face, edge and vertex, `region_names[i]` is the name of regions[i] (None if it has none).
    named: object = None
    region_names: list = field(default_factory=list)
    # the part whose face the sketch is drawn on (None on a datum or standard plane): a mate connector on the
    # sketch's geometry belongs to that part unless another owner is chosen
    face_part: str = None

    def region_index(self, face):
        """The position of a region face in `regions`, or None."""
        for i, r in enumerate(self.regions):
            if r.IsSame(face):
                return i
        return None


@dataclass
class ModelState:
    parts: dict = field(default_factory=dict)        # id -> Part (ordered)
    sketches: dict = field(default_factory=dict)     # feature id -> SketchResult
    planes: dict = field(default_factory=dict)       # feature id -> Plane
    part_counter: int = 0
    vars: dict = field(default_factory=dict)        # variable name -> value (mm / degrees / plain)
    sheet: dict = field(default_factory=dict)       # part id -> sheetmetal.SheetModel (sheet metal parts)
    feature_part_counts: dict = field(default_factory=dict)   # feature id -> parts it has created so far
    # new part id (<fid>/<n>) -> the <fid>:<counter> id it would have had before I1.4 (replay-wide counter).
    # Never pruned, so it keeps every id ever assigned across a whole replay -- used to build the alias
    # table a v1 studio is migrated with, and to rekey the part ids baked into tests/golden/.
    old_ids: dict = field(default_factory=dict)
    # ids of the features that found a reference only through the geometric signature matcher, because
    # the reference carries no element name (a legacy reference). Their result is a best guess.
    recovered: set = field(default_factory=set)
    # part id -> naming.NamedShape: the element map of that part's shape (docs/reference/element-naming.md).
    # The one place a part's names live; Part itself carries none, so a Part rebuilt with a new name or
    # colour keeps its map. Read it through `named()`, write it through `set_named()`.
    names: dict = field(default_factory=dict)
    # mate_connector feature id -> {name, part, frame {o, z, x}}: the connectors a Part Studio publishes,
    # in the coordinates of the studio (the frames are plain lists, so the mapping is JSON-ready).
    # `connector_frame(state, fid)` gives one as upstream's {o, x, y, z, name} for Transform and patterns.
    connectors: dict = field(default_factory=dict)
    # feature id -> (state before it, state after it): what a "features" pattern or mirror repeats (upstream 2.0)
    history: dict = field(default_factory=dict)
    # axis feature id -> {o, d, span}: a construction axis (origin, unit direction, stretch of the source along d).
    axes: dict = field(default_factory=dict)
    # surface bodies made through new_part(surface=True) so far: numbers `Surface n`, apart from `Part n`
    surface_counter: int = 0
    # canvas feature id -> the placed image (run_canvas, I12.1): plain values, in feature order. No part.
    canvases: dict = field(default_factory=dict)
    # extrude feature id -> the unit direction its first end went, after every flip the runner applies (a negative
    # depth, Opposite direction, a cut going into the part). The dialog's drag arrow reads it from the preview.
    extrude_dirs: dict = field(default_factory=dict)
    measured: dict = field(default_factory=dict)    # Measure value feature id -> its value
    var_kinds: dict = field(default_factory=dict)   # variable name -> length | angle | area | volume | number | any
    # the last fillet(s) done to each part: part id -> {"base": the shape before them, "specs": [(edge of base,
    # radius, radius2)], "result": the shape they made}. A later fillet that runs into their corner is redone
    # together with them (see run_fillet).
    blends: dict = field(default_factory=dict)
    # frames (see frames.py): part id -> what a frame segment, gusset or end cap is (profile, cut length, end
    # angles, axis …), for Frame trim and the cut list
    frames: dict = field(default_factory=dict)
    # sketch feature id -> its Tag profile (standard, description, columns, alignment points)
    profile_tags: dict = field(default_factory=dict)
    # Extrude cuts that missed everything the way they were set, so went the other way (run_extrude): feature ids.
    # The Extrude dialog turns its "Opposite direction" on for one, so its arrow shows where the cut goes (#143).
    # extrude_dirs above records the same turn as the direction used.
    turned: set = field(default_factory=set)
    # features that worked but left something out: feature id -> what (#111: a fillet's edges that are gone)
    warnings: dict = field(default_factory=dict)
    # Cut list feature id -> its table
    cut_lists: dict = field(default_factory=dict)

    def copy(self):
        return ModelState(dict(self.parts), dict(self.sketches), dict(self.planes), self.part_counter,
                          dict(self.vars), dict(self.sheet), feature_part_counts=dict(self.feature_part_counts),
                          old_ids=dict(self.old_ids), recovered=set(self.recovered),
                          names={k: v for k, v in self.names.items() if k in self.parts},
                          connectors=dict(self.connectors), history=dict(self.history), axes=dict(self.axes),
                          surface_counter=self.surface_counter, canvases=dict(self.canvases),
                          extrude_dirs=dict(self.extrude_dirs), measured=dict(self.measured),
                          var_kinds=dict(self.var_kinds), blends=dict(self.blends), frames=dict(self.frames),
                          profile_tags=dict(self.profile_tags), cut_lists=dict(self.cut_lists),
                          turned=set(self.turned), warnings=dict(self.warnings))

    def named(self, pid):
        """The element map of part `pid`, or None when it has none or the part's shape has since been
        replaced by something that did not rename it (the map then describes a shape that is gone)."""
        part, named = self.parts.get(pid), self.names.get(pid)
        if part is None or named is None or named.shape is None or not named.shape.IsSame(part.shape):
            return None
        return named

    def set_named(self, pid, named):
        if named is None:
            self.names.pop(pid, None)
        else:
            self.names[pid] = named

    def new_part(self, shape, fid, color=None, surface=False):
        """A new part for `shape`. With `surface` it is a surface body, named `Surface n` (counted apart from
        `Part n`, which it leaves alone)."""
        if surface:
            self.surface_counter += 1
            if color is None:
                color = palette_color(self.part_counter + self.surface_counter)
            n = self.feature_part_counts.get(fid, 0) + 1
            self.feature_part_counts[fid] = n
            pid = f"{fid}/{n}"
            p = Part(pid, f"Surface {self.surface_counter}", shape, color)
            self.parts[pid] = p
            return p
        self.part_counter += 1
        if color is None:
            color = palette_color(self.part_counter)
        n = self.feature_part_counts.get(fid, 0) + 1
        self.feature_part_counts[fid] = n
        pid = f"{fid}/{n}"
        self.old_ids[pid] = f"{fid}:{self.part_counter}"
        p = Part(pid, f"Part {self.part_counter}", shape, color)
        self.parts[pid] = p
        return p


# --------------------------------------------------------------------------- reference resolution

def ref_outward(ref) -> bool:
    """Does this face pick mean the way the face really looks? On a mirrored face, picks made before that was put
    right (#150) went the other way, into the part: the sketches and extrudes made from them stay as they were."""
    return bool(ref.get("out"))


def make_ref(part_id, sub, kind, part_shape=None, named=None):
    """A reference to one face or edge: its signature (flat fields) and, when `named` (the part's
    NamedShape, i.e. `state.named(part_id)`) holds a name for `sub`, that name under `name`.
    A reference without a name is a legacy reference (docs/reference/element-naming.md, section 6)."""
    info = K.face_info(sub) if kind == "face" else K.edge_info(sub)
    ref = {"part": part_id, **info}
    name = named.name_of(sub) if named is not None else None
    if name:
        ref["name"] = name
    if kind == "face" and "n" in info:
        ref["out"] = True
    if part_shape is not None:
        lo, hi = K.bbox(part_shape)
        ref["bb"] = [lo.tolist(), hi.tolist()]
        try:                                   # where it sits in the part (see kernel.edge_context)
            ref["ctx"] = K.face_context(part_shape, sub) if kind == "face" else K.edge_context(part_shape, sub)
        except Exception:
            pass
    return ref


def _same_curve(a, b, tol) -> bool:
    """Do two edges (K.edge_info of each) run along the same line or the same circle?"""
    if a["type"] != b["type"]:
        return False
    if "d" in a and "d" in b:
        d = np.asarray(a["d"], float)
        off = np.asarray(b["c"], float) - np.asarray(a["c"], float)
        return abs(abs(float(np.dot(a["d"], b["d"]))) - 1) <= 1e-9 and np.linalg.norm(off - (off @ d) * d) <= tol
    if "r" in a and "r" in b:
        return (abs(a["r"] - b["r"]) <= tol and np.linalg.norm(np.subtract(a["center"], b["center"])) <= tol
                and abs(abs(float(np.dot(a["axis"], b["axis"]))) - 1) <= 1e-9)
    return False


def _split_edge_pieces(state, ref, fid):
    """The pieces of a named edge whose exact element is gone because a sketch edit cut the curve it came from
    in pieces (a notch drawn across it; naming.split_pieces), [(part id, edge)]: only when every piece runs along
    one line or circle. Marks the feature recovered. Empty when there are none."""
    own = ref.get("part")
    pids = [own] if own in state.parts else [p for p, pt in state.parts.items() if not pt.reference]
    pid, pieces = None, []
    for pid in pids:
        pieces = N.split_pieces(state.named(pid), str(ref["name"]), N.EDGE)
        if pieces:
            break
    if not pieces:
        return []
    edges = [K._as_edge(s) for s, _n in pieces]
    infos = [K.edge_info(e) for e in edges]
    tol = 1e-6 * (1.0 + float(np.linalg.norm(np.subtract(*K.bbox(state.parts[pid].shape)))))
    if not all(_same_curve(infos[0], b, tol) for b in infos[1:]):
        return []
    _mark_recovered(state, fid)
    return [(pid, e) for e in edges]


def resolve_pieces(state, ref, kind, fid=None):
    """Like resolve, but an edge split in two since it was picked gives every piece (upstream #111): the other
    edges of the part that are pieces of the picked one by name, run along the same line or circle, and lie
    within the stretch the picked edge covered (so one piece picked from an edge already split stays one piece).
    Pieces by name: a split by a later boolean names them `<name>` and `<name>;D<n>` (naming.DUP); a notch drawn
    across the sketch curve leaves the first piece the name and marks the rest (naming.split_siblings). When the
    exact name is gone: naming.split_pieces, the feature marked recovered. [(part id, edge)]."""
    if (kind == "edge" and isinstance(ref, dict) and ref.get("name") and ref.get("kind") != "sketch_curve"
            and _named_lookup(state, ref, N.EDGE) is None):
        got = _split_edge_pieces(state, ref, fid)
        if got:
            return got
    best = resolve(state, ref, kind, fid)
    if kind != "edge" or not ref.get("name") or best[0] is None:
        return [best]
    nm = state.named(best[0])
    if nm is None:
        return [best]
    prefix = str(ref["name"]) + N.DUP
    same = [K._as_edge(s) for s, name in nm.named(N.EDGE) if str(name).startswith(prefix)]
    same += [K._as_edge(s) for s, _n in N.split_siblings(nm, str(ref["name"]), N.EDGE)]
    if not same:
        return [best]
    a = K.edge_info(best[1])
    tol = 1e-6 * (1.0 + float(np.linalg.norm(np.subtract(*K.bbox(state.parts[best[0]].shape)))))
    out = [best]
    for e in same:
        b = K.edge_info(e)
        if any(e.IsSame(x) for _p, x in out) or not _same_curve(a, b, tol):
            continue
        if "c" in ref and "len" in ref:       # where the picked edge was: a piece outside it was never picked
            if np.linalg.norm(np.subtract(b["c"], ref["c"])) > 0.5 * float(ref["len"]) + tol:
                continue
        out.append((best[0], e))
    return out


# how much each unit of (1 - cos) between a stored edge's face normals and a candidate's adds to its score: faces
# turned right round add 0.6 each (no match); turned 45° (an edited rotation upstream), about 0.18 in all
_ADJ_WEIGHT = 0.3


def context_penalty(shape, sub, kind, ref) -> float:
    """What a candidate face / edge adds to its match score for not sitting in the part the way the picked one did:
    0 when it agrees (or the reference is from before references kept their context), 1e9 when it can't be the same
    one — an outside corner for an inside one, a pocket floor for a top face, a face pointing the other way."""
    ctx = ref.get("ctx")
    if kind == "face":
        if "n" in ref:
            info = K.face_info(sub)
            if "n" in info and float(np.dot(info["n"], ref["n"])) < -0.5:
                return 1e9
        if not ctx or ctx.get("outline") not in ("convex", "concave"):
            return 0.0
        got = K.face_context(shape, sub).get("outline")
        return 1e9 if got in ("convex", "concave") and got != ctx["outline"] else 0.0
    if not ctx:
        return 0.0
    got = K.edge_context(shape, sub)
    if ctx.get("convex") is not None and got["convex"] is not None and got["convex"] != ctx["convex"]:
        return 1e9
    pen = 0.0
    if ctx.get("adj") and got["adj"]:
        for n in ctx["adj"]:
            best = max(float(np.dot(n, m)) for m in got["adj"])
            pen += (1.0 - best) * _ADJ_WEIGHT
    return pen


def _norm_pos(c, bb):
    lo, hi = np.array(bb[0]), np.array(bb[1])
    span = np.maximum(hi - lo, 1e-6)
    return (np.array(c) - lo) / span


def _score(info, ref, scale, bb=None):
    if info["type"] != ref["type"]:
        return 1e9
    s = np.linalg.norm(np.array(info["c"]) - np.array(ref["c"])) / scale
    if bb is not None and "bb" in ref:
        # position relative to the part's bounding box survives resizing
        s = min(s, 0.5 * np.linalg.norm(_norm_pos(info["c"], bb) - _norm_pos(ref["c"], ref["bb"])))
    size_key = "area" if ref["kind"] == "face" else "len"
    a, b = info[size_key], ref[size_key]
    s += abs(a - b) / max(a, b, 1e-9)
    for key in ("n", "d", "axis"):
        if key in ref and key in info:
            dot = abs(float(np.dot(info[key], ref[key])))
            s += (1 - dot) * 5
    if "r" in ref and "r" in info:
        s += abs(info["r"] - ref["r"]) / max(ref["r"], 1e-9)
    return s


def _mark_recovered(state, fid=None):
    """Flag the feature being run as having found a reference only by signature. `fid` defaults to
    the feature `prepare` last set up on this state (runners do not pass their id)."""
    fid = fid or getattr(state, "current_fid", None)
    if fid is not None:
        state.recovered.add(fid)


def _named_lookup(state, ref, letter):
    """(part id, sub-shape or vertex) of the element a name refers to, or None when no part's element
    map has that name. A reference's own part is searched first when it still exists, then the other
    pieces a cut severed from the same solid (`set_part_shape` ids `<pid>.<i>`): the element may now
    be on any of them. Every part but a Context body is searched when the reference's own part is gone."""
    own = ref.get("part")
    if own in state.parts:
        head, slash, tail = own.rpartition("/")
        root = head + slash + tail.split(".")[0]          # "<fid>/<n>.<i>.<j>" -> "<fid>/<n>"
        pids = [own] + [p for p in state.parts if slash and p != own and (p == root or p.startswith(root + "."))]
    else:       # a Context body is never a stand-in: twin neighbours carry the same names (I6.3)
        pids = [p for p, pt in state.parts.items() if not pt.reference]
    for pid in pids:
        nm = state.named(pid)
        if nm is None:
            continue
        for sub, name in nm.named(letter):
            if name == ref["name"]:
                return pid, sub
    return None


def _lost_element(kind, ref, state=None):
    """The error for a named reference whose element is no longer in the model (ADR 0003: an error that names
    the lost element, never a nearest match). The first line is for a person: which kind of element, on which
    part, and what to do. The element name is long and internal, so it goes on a second line, whole, for bug
    reports; it is also on the exception as `element_name`."""
    part = state.parts.get(ref.get("part")) if state is not None else None
    where = f" on {part.name}" if part is not None and getattr(part, "name", "") else ""
    name = str(ref["name"])
    err = K.KernelError(f"The {kind} this feature uses{where} is gone: a change earlier in the model removed or "
                        f"replaced it. Edit this feature and pick the {kind} again.\nElement: {name}")
    err.element_name = name
    return err


def resolve(state: ModelState, ref, kind, fid=None):
    """The face/edge a reference points at. Returns (part_id, subshape) or raises KernelError.

    Policy (ADR 0003, docs/reference/element-naming.md, section 6): a reference that carries a name
    resolves to the element of that name and to nothing else; a name missing from the rebuilt maps is
    an error naming the lost element, never a nearest match. One exception, from upstream: an edge whose
    sketch curve was cut in pieces resolves to a piece of it (naming.split_pieces), the feature flagged
    recovered. Only a legacy reference with no name uses the geometric `_score` matcher, and then feature
    `fid` (default: the feature running) is flagged recovered."""
    if kind == "edge" and ref.get("kind") == "sketch_curve":
        # a sketch curve picked where an edge is wanted (a plane's line, #89): no part, the curve itself
        k2, shp = resolve_sketch_curve(state, ref)
        es = K.edges(shp) if k2 == "edge" else []
        if not es:
            raise K.KernelError("That sketch curve is gone — pick it again")
        return None, es[0]
    if ref.get("name"):
        hit = _named_lookup(state, ref, N.FACE if kind == "face" else N.EDGE)
        if hit is None:
            # an edge a sketch edit cut in pieces (upstream #111): every piece is on the picked line or circle, so
            # a caller that wants one edge gets the piece nearest where the picked one was (resolve_pieces: all)
            got = _split_edge_pieces(state, ref, fid) if kind == "edge" else []
            if not got:
                raise _lost_element(kind, ref, state)
            if "c" not in ref:
                return got[0]
            at = np.asarray(ref["c"], float)
            return min(got, key=lambda pe: float(np.linalg.norm(np.asarray(K.edge_info(pe[1])["c"], float) - at)))
        pid, sub = hit
        return pid, (K._as_face(sub) if kind == "face" else K._as_edge(sub))
    parts = [state.parts[ref["part"]]] if ref.get("part") in state.parts else list(state.parts.values())
    if not parts:
        raise K.KernelError("Missing reference: no parts")
    best, best_s = None, 1e9
    lo, hi = np.full(3, 1e18), np.full(3, -1e18)
    for p in parts:
        a, b = K.bbox(p.shape)
        lo, hi = np.minimum(lo, a), np.maximum(hi, b)
    scale = max(float(np.linalg.norm(hi - lo)), 1e-6)
    for p in parts:
        lo_p, hi_p = K.bbox(p.shape)
        bb = [lo_p, hi_p]
        subs = K.faces(p.shape) if kind == "face" else K.edges(p.shape)
        for s in subs:
            info = K.face_info(s) if kind == "face" else K.edge_info(s)
            sc = _score(info, ref, scale, bb)
            if sc < min(best_s, 0.6):
                sc += context_penalty(p.shape, s, kind, ref)      # only worked out for close candidates
            if sc < best_s:
                best, best_s = (p.id, s), sc
    if best is None or best_s > 0.6:
        raise K.KernelError(f"Missing {kind} reference")
    _mark_recovered(state, fid)
    return best


def resolve_plane(state: ModelState, ref, out=None) -> K.Plane:
    """The plane `ref` names. For a face, `out` (a dict, when given) gets "part": the id of the face's part."""
    kind = ref.get("kind")
    if kind == "std":
        return K.std_plane(ref["name"])
    if kind == "plane":
        if ref["fid"] not in state.planes:
            raise K.KernelError("Missing plane reference")
        return state.planes[ref["fid"]]
    if kind == "face":
        pid, f = resolve(state, ref["face"], "face")
        if out is not None:
            out["part"] = pid
        pl = K.planar_face_plane(f, ref_outward(ref["face"]))
        if pl is None:
            raise K.KernelError("Face is not planar")
        # keep the stored sketch origin/x so sketches don't jump when the face changes size
        if "origin" in ref:
            o = np.array(ref["origin"], float)
            o = o - ((o - pl.origin) @ pl.normal) * pl.normal
            x = np.array(ref["xdir"], float)
            x = x - (x @ pl.normal) * pl.normal
            if np.linalg.norm(x) > 1e-6:
                pl = K.Plane(o, x / np.linalg.norm(x), pl.normal)
        return pl
    raise K.KernelError("Unknown plane reference")


def make_vertex_ref(part_id, pos, part_shape=None, named=None):
    """A reference to a vertex at `pos`; carries the vertex's name when `named` has one there."""
    ref = {"kind": "vertex", "part": part_id, "c": [float(x) for x in pos]}
    if named is not None:
        for v, name in named.named(N.VERTEX):
            if np.linalg.norm(_vertex_pos(v) - np.asarray(pos, float)) < 1e-7:
                ref["name"] = name
                break
    if part_shape is not None:
        lo, hi = K.bbox(part_shape)
        ref["bb"] = [lo.tolist(), hi.tolist()]
    return ref


def _vertex_pos(v):
    return K._np(K.BRep_Tool.Pnt_s(K._as_vertex(v)))


def sketch_point_ref(sr, fid, point_id) -> dict:
    """A vertex reference to a point of a sketch (a line end, a circle centre, a sketch point). It follows the
    sketch point by its id; "c" is where it was when picked."""
    return {"kind": "sketch_point", "sketch": fid, "point": point_id,
            "c": [float(x) for x in sr.plane.to_world(*sr.sketch.points[point_id])]}


def resolve_sketch_curve(state: ModelState, ref):
    """("edge", TopoDS_Edge or compound) for one curve of a sketch, or ("vertex", TopoDS_Vertex) for a sketch
    point entity. ref = {"sketch": fid, "entity": eid}."""
    sr = state.sketches.get(ref.get("sketch"))
    if sr is None or ref.get("entity") not in sr.sketch.entities:
        raise K.KernelError("A measured sketch curve no longer exists")
    e = sr.sketch.entities[ref["entity"]]
    if e["type"] == "point":
        from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeVertex
        from OCP.gp import gp_Pnt
        p = sr.plane.to_world(*sr.sketch.points[e["p"]])
        return "vertex", BRepBuilderAPI_MakeVertex(gp_Pnt(*[float(x) for x in p])).Vertex()
    tmp = Sketch.from_dict(sr.sketch.to_dict())
    tmp.entities = {ref["entity"]: dict(e, construction=False)}
    edges = K.make_sketch_edges(sr.plane, tmp.curves())
    if not edges:
        raise K.KernelError("Couldn't make an edge from this sketch curve")
    if len(edges) == 1:
        return "edge", edges[0]
    from OCP.BRep import BRep_Builder
    from OCP.TopoDS import TopoDS_Compound
    comp, b = TopoDS_Compound(), BRep_Builder()
    b.MakeCompound(comp)
    for x in edges:
        b.Add(comp, x)
    return "edge", comp


def resolve_point(state: ModelState, ref, fid=None) -> np.ndarray:
    """The position of the vertex a stored vertex reference points at. Same policy as `resolve`: a
    name is found or the feature errors; a nameless reference is matched by position and flagged."""
    if ref.get("kind") == "sketch_point":
        sr = state.sketches.get(ref.get("sketch"))
        if sr is None or ref.get("point") not in sr.sketch.points:
            raise K.KernelError("Missing vertex reference: the sketch point is gone")
        return np.asarray(sr.plane.to_world(*sr.sketch.points[ref["point"]]), float)
    if ref.get("name"):
        hit = _named_lookup(state, ref, N.VERTEX)
        if hit is None:
            raise _lost_element("vertex", ref, state)
        return _vertex_pos(hit[1])
    parts = [state.parts[ref["part"]]] if ref.get("part") in state.parts else list(state.parts.values())
    if not parts:
        raise K.KernelError("Missing vertex reference: no parts")
    lo, hi = np.full(3, 1e18), np.full(3, -1e18)
    for p in parts:
        a, b = K.bbox(p.shape)
        lo, hi = np.minimum(lo, a), np.maximum(hi, b)
    scale = max(float(np.linalg.norm(hi - lo)), 1e-6)
    c0 = np.array(ref["c"], float)
    best, best_s = None, 1e9
    for p in parts:
        a, b = K.bbox(p.shape)
        for v in K.vertex_points(p.shape):
            sc = float(np.linalg.norm(v - c0)) / scale
            if "bb" in ref:
                sc = min(sc, 0.5 * float(np.linalg.norm(_norm_pos(v, [a, b]) - _norm_pos(c0, ref["bb"]))))
            if sc < best_s:
                best, best_s = v, sc
    if best is None or best_s > 0.6:
        raise K.KernelError("Missing vertex reference")
    _mark_recovered(state, fid)
    return np.asarray(best, float)


# --------------------------------------------------------------------------- planes
# A plane feature takes any mix of planes / planar faces, curved faces, edges and vertices; the plane type is
# either chosen by the user or worked out from what was selected ("auto"), as in Onshape.

PLANE_TYPES = [
    ("auto", "Automatic"), ("offset", "Offset"), ("plane_point", "Plane + point"), ("line_angle", "Line + angle"),
    ("point_normal", "Point + edge normal"), ("three_point", "Three points"), ("mid_plane", "Mid plane"),
    ("curve_point", "Curve point"), ("tangent", "Tangent"),
]
PLANE_TYPE_NAMES = dict(PLANE_TYPES)


def plane_items(p):
    """[(kind, ref)] a plane feature was built from: kind is plane | face | edge | vertex."""
    refs = p.get("refs")
    if refs:
        return [(r["k"], r["ref"]) for r in refs]
    if p.get("ref"):
        return [("plane", p["ref"])]
    return []


def plane_role(kind, ref):
    if kind in ("vertex", "sketch"):    # a sketch point is a point
        return "point"
    if kind == "plane":
        return "plane"
    if kind == "sketch_line":       # a sketch line is straight; an arc, circle, spline or ellipse is a curve
        return "line" if ref.get("etype", "line") == "line" else "curve"
    if kind == "axis":              # an axis feature stands where a straight edge does
        return "line"
    if kind == "face":
        return "plane" if ref.get("type") == int(K.GeomAbs_Plane) else "surface"
    if kind == "edge":
        return "line" if ref.get("type") == int(K.GeomAbs_Line) else "curve"
    return "?"


def detect_plane_type(roles):
    """The plane type that fits a selection (a list of roles from plane_role), or None."""
    n = {r: roles.count(r) for r in ("plane", "surface", "line", "curve", "point", "?")}
    total = len(roles)
    if total == 0:
        return "offset"
    if n["?"]:
        return None
    if n["point"] == 3 and total == 3:
        return "three_point"
    if n["point"] == 1 and n["plane"] == 1 and total == 2:
        return "plane_point"
    if n["point"] == 1 and n["line"] == 1 and total == 2:
        return "point_normal"
    if n["point"] == 1 and n["curve"] == 1 and total == 2:
        return "curve_point"
    if n["plane"] == 2 and total == 2:
        return "mid_plane"
    if n["line"] == 1 and total - n["line"] - n["plane"] == 0 and n["plane"] <= 1:
        return "line_angle"
    if n["surface"] == 1 and n["point"] <= 1 and total == 1 + n["point"]:
        return "tangent"
    if n["plane"] == 1 and total == 1:
        return "offset"
    return None


def plane_type(p):
    """The effective type of a plane feature's params (resolves 'auto'); None when the selection fits nothing."""
    t = p.get("type") or "auto"
    if t == "auto":
        return detect_plane_type([plane_role(k, r) for k, r in plane_items(p)])
    return t


def _frame(origin, normal, xhint=None):
    n = np.asarray(normal, float)
    n = n / np.linalg.norm(n)
    o = np.asarray(origin, float)
    if xhint is not None:
        x = np.asarray(xhint, float)
        x = x - (x @ n) * n
        if np.linalg.norm(x) > 1e-6:
            return K.Plane(o, x / np.linalg.norm(x), n)
    for c in (np.array([1.0, 0, 0]), np.array([0, 1.0, 0]), np.array([0, 0, 1.0])):
        x = c - (c @ n) * n
        if np.linalg.norm(x) > 0.3:
            return K.Plane(o, x / np.linalg.norm(x), n)
    raise K.KernelError("Can't orient that plane")


def _sketch_entity_edge(state, ref):
    """The OCC edge of the one sketch entity a `sketch_line` reference names (not its chain). A construction
    entity counts: the user picked it. A deleted sketch or entity is an error (ADR 0011), never a near match."""
    import copy
    res = state.sketches.get(ref["sketch"])
    eid = ref["line"]
    if res is None:
        raise K.KernelError(f"Sketch {ref['sketch']} is gone: the plane has no curve to stand on")
    if eid not in res.sketch.entities:
        raise K.KernelError(f"Sketch entity {eid} is gone: the plane has no curve to stand on")
    one = copy.copy(res.sketch)
    one.entities = {eid: {**res.sketch.entities[eid], "construction": False}}
    edges = K.make_sketch_edges(res.plane, one.curves())
    if len(edges) != 1:
        raise K.KernelError(f"Sketch entity {eid} has no usable curve")
    return edges[0]


def build_plane(state, p):
    """The datum plane a plane feature describes."""
    items = plane_items(p)
    typ = plane_type(p)
    if typ is None:
        raise K.KernelError("That selection doesn't fit a plane type — pick a plane or face, an edge, or points")
    flip = bool(p.get("flip"))
    by = {"plane": [], "surface": [], "line": [], "curve": [], "point": []}
    for k, ref in items:
        by.setdefault(plane_role(k, ref), []).append((k, ref))

    def face_plane(k, ref):
        return resolve_plane(state, ref if k == "plane" else {"kind": "face", "face": ref})

    def point_of(k, ref):               # the world point of a vertex or a sketch point
        return resolve_point(state, ref) if k == "vertex" else _axis_point(state, k, ref)

    def edge_of(k, ref):                # the OCC edge of an edge or of the single picked sketch entity
        return resolve(state, ref, "edge")[1] if k == "edge" else _sketch_entity_edge(state, ref)

    def one(role, what, n=1):
        got = by[role] if isinstance(role, str) else [x for r in role for x in by[r]]
        if len(got) < n:
            raise K.KernelError(f"Select {what}")
        return got[:n]

    def done(pl):
        return K.Plane(pl.origin, pl.xdir, -pl.normal) if flip and typ != "offset" else pl

    if typ == "offset":
        base = face_plane(*by["plane"][0]) if by["plane"] else K.std_plane("Top")
        return base.offset(float(p.get("offset", 10)) * (-1 if flip else 1))
    if typ == "plane_point":
        base = face_plane(*one("plane", "a plane or planar face")[0])
        pt = point_of(*one("point", "a vertex for the plane to pass through")[0])
        return done(K.Plane(pt, base.xdir, base.normal))
    if typ in ("point_normal", "curve_point"):
        ek, eref = one(("line", "curve"), "an edge")[0]
        pt = point_of(*one("point", "a vertex")[0])
        if ek == "axis":                                       # perpendicular to the axis, through the point
            return done(_frame(pt, resolve_axis(state, eref)[1]))
        e = edge_of(ek, eref)
        if typ == "point_normal" and plane_role(ek, eref) == "line":
            n = np.array(K.edge_info(e)["d"], float)          # perpendicular to a straight edge, through the point
            return done(_frame(pt, n))
        on, n = K.edge_closest(e, pt)                          # perpendicular to the curve where the point lies on it
        return done(_frame(on, n))
    if typ == "three_point":
        pts = [point_of(k, r) for k, r in one("point", "three vertices", 3)]
        n = np.cross(pts[1] - pts[0], pts[2] - pts[0])
        if np.linalg.norm(n) < 1e-9 * max(1.0, float(np.linalg.norm(pts[1] - pts[0]))):
            raise K.KernelError("The three points are in a straight line")
        x = pts[1] - pts[0]
        return done(_frame(pts[0], n / np.linalg.norm(n), x / np.linalg.norm(x)))
    if typ == "mid_plane":
        a, b = [face_plane(*it) for it in one("plane", "two planes or planar faces", 2)]
        na, nb = a.normal, b.normal
        if abs(float(na @ nb)) > 1 - 1e-9:                    # parallel: halfway between them
            d = float(na @ (b.origin - a.origin)) / 2
            return done(_frame(a.origin + d * na, na, a.xdir))
        nm = na + nb if float(na @ nb) >= 0 else na - nb      # not parallel: the plane bisecting them
        nm = nm / np.linalg.norm(nm)
        M = np.array([na, nb, np.cross(na, nb)])
        o = np.linalg.solve(M, np.array([na @ a.origin, nb @ b.origin, 0.0]))
        return done(_frame(o, nm))
    if typ == "line_angle":
        ek, eref = one("line", "a straight edge")[0]
        if ek == "axis":
            a, d = resolve_axis(state, eref)
        else:
            _, e = resolve(state, eref, "edge")
            info = K.edge_info(e)
            a, d = np.array(info["p0"], float), np.array(info["d"], float)
        d = d / np.linalg.norm(d)
        u0 = None
        if by["plane"]:                                       # zero degrees: parallel to the chosen plane
            u0 = np.cross(face_plane(*by["plane"][0]).normal, d)
        if u0 is None or np.linalg.norm(u0) < 1e-6:           # otherwise: the plane holding the edge and world Z
            for c in (np.array([0, 0, 1.0]), np.array([1.0, 0, 0])):
                u0 = c - (c @ d) * d
                if np.linalg.norm(u0) > 1e-6:
                    break
        u0 = u0 / np.linalg.norm(u0)
        ang = math.radians(float(p.get("angle", 45)))
        u = math.cos(ang) * u0 + math.sin(ang) * np.cross(d, u0)
        return done(K.Plane(a, d, np.cross(d, u)))
    if typ == "tangent":
        faces_ = by["surface"] + [it for it in by["plane"] if it[0] == "face"]
        if not faces_:
            raise K.KernelError("Select a curved face")
        face = resolve(state, faces_[0][1], "face")[1]
        pt = resolve_point(state, by["point"][0][1]) if by["point"] else None
        on, n = K.surface_point_normal(face, pt)
        return done(_frame(on, n))
    raise K.KernelError("Unknown plane type")


# --------------------------------------------------------------------------- axes
# An axis feature copies the plane feature's shape: a list of selected items, a type chosen or detected from
# them ("auto"), and a result kept in ModelState.axes. Its types follow FreeCAD's datum line attachment modes
# (Part/App/AttachExtension: Axis, Line / TwoPointLine / ObjectXY / Normal to surface...).

AXIS_TYPES = [
    ("auto", "Automatic"), ("edge", "Through edge"), ("round_face", "Through cylinder / cone / torus"),
    ("two_points", "Through two points"), ("two_planes", "Two planes"),
    ("point_normal", "Perpendicular to face through point"), ("face_center", "Perpendicular to face at centre"),
    ("face_point", "Perpendicular to face at click"),
    ("point_parallel", "Parallel to line through point"), ("connector", "Mate connector axis"),
]
AXIS_TYPE_NAMES = dict(AXIS_TYPES)


def axis_items(p):
    """[(kind, ref)] an axis feature was built from: kind is face | edge | vertex | plane | axis | sketch_line |
    sketch | connector."""
    return [(r["k"], r["ref"]) for r in p.get("refs") or []]


def axis_role(kind, ref):
    if kind in ("vertex", "sketch"):
        return "point"
    if kind in ("plane", "axis", "connector"):
        return kind
    if kind == "sketch_line":
        return "line"
    if kind == "face":
        t = ref.get("type")
        if t == int(K.GeomAbs_Plane):
            return "plane"
        return "round" if t in (int(K.GeomAbs_Cylinder), int(K.GeomAbs_Cone), int(K.GeomAbs_Torus)) else "surface"
    if kind == "edge":
        t = ref.get("type")
        return "line" if t == int(K.GeomAbs_Line) else "circle" if t == int(K.GeomAbs_Circle) else "curve"
    return "?"


def detect_axis_type(roles, click=False):
    """The axis type that fits a selection (a list of roles from axis_role; `click` says the feature has a click
    point), or None. The order matters: a point and a plane is point_normal, not face_point. A flat face or plane
    alone is face_center, as a mate connector on it would sit; with a click point it is face_point (the axis goes
    where the click was), which is what a file saved before face_center existed holds."""
    n = {r: roles.count(r) for r in ("point", "plane", "round", "surface", "line", "axis", "circle", "curve",
                                      "connector")}
    total = len(roles)
    if total == 2 and n["point"] == 2:
        return "two_points"
    if total == 2 and n["plane"] == 2:
        return "two_planes"
    if total == 2 and n["point"] == 1 and n["line"] + n["axis"] == 1:
        return "point_parallel"
    if total == 2 and n["point"] == 1 and n["plane"] + n["round"] + n["surface"] == 1:
        return "point_normal"
    if total == 1 and n["connector"] == 1:
        return "connector"
    if total == 1 and n["round"] == 1:
        return "round_face"
    if total == 1 and n["line"] + n["circle"] + n["curve"] == 1:
        return "edge"
    if total == 1 and click and n["plane"] + n["surface"] == 1:
        return "face_point"
    if total == 1 and n["plane"] == 1:
        return "face_center"
    return None


def axis_type(p):
    """The effective type of an axis feature's params (resolves 'auto'); None when the selection fits nothing."""
    t = p.get("type") or "auto"
    if t == "auto":
        return detect_axis_type([axis_role(k, r) for k, r in axis_items(p)], bool(p.get("click")))
    return t


def _axis_span(o, d, ends):
    ts = sorted(float((np.asarray(e, float) - o) @ d) for e in ends)
    return None if ts[1] - ts[0] < 1e-9 else [ts[0], ts[1]]


def _axis_point(state, kind, ref):
    if kind == "vertex":
        return resolve_point(state, ref)
    from . import sketchref
    res = state.sketches.get(ref["sketch"])
    if res is None:
        raise K.KernelError(f"Sketch {ref['sketch']} is gone: the axis has no point to pass through")
    sk = res.sketch.to_dict() if hasattr(res.sketch, "to_dict") else res.sketch
    sketchref.check(sk, ref)
    plane = {"origin": res.plane.origin, "xdir": res.plane.xdir, "normal": res.plane.normal}
    return np.array(sketchref.frame(plane, sk, ref["entity"], ref["role"])["o"], float)


def _axis_plane(state, kind, ref):
    return resolve_plane(state, ref if kind == "plane" else {"kind": "face", "face": ref})


def _axis_surface_normal(state, kind, ref, pt):
    """(point on the face or plane nearest `pt`, unit normal there): a plane gives its own normal, a curved face
    the normal where `pt` projects onto it (for a cylinder that line crosses the centre line)."""
    if kind == "plane" or (kind == "face" and ref.get("type") == int(K.GeomAbs_Plane)):
        pl = _axis_plane(state, kind, ref)
        return pt - ((pt - pl.origin) @ pl.normal) * pl.normal, pl.normal
    _, face = resolve(state, ref, "face")
    return K.surface_point_normal(face, pt)


def _axis_line(state, kind, ref):
    """(point, unit direction) of a straight edge, sketch line or axis feature."""
    if kind == "edge":
        _, e = resolve(state, ref, "edge")
        ln = K.edge_line(e)
        if ln is None:
            raise K.KernelError("Pick a straight edge")
        o, d = ln
    else:
        o, d = resolve_axis(state, ref)
    d = np.asarray(d, float)
    return np.asarray(o, float), d / np.linalg.norm(d)


def connector_frame(state, fid):
    """A mate connector built above this feature as upstream's flat frame {o, x, y, z, name} (plain lists), or None.
    ModelState.connectors keeps the fork's record {name, part, frame {o, z, x}}; upstream's Transform by connectors,
    point pattern and axis-by-connector code read the flat form through this."""
    c = state.connectors.get(fid)
    if c is None:
        return None
    fr = c.get("frame") if "frame" in c else c
    if fr is None or "o" not in fr or "z" not in fr:
        return None
    z, x = np.asarray(fr["z"], float), np.asarray(fr["x"], float)
    y = np.asarray(fr["y"], float) if "y" in fr else np.cross(z, x)
    return {"o": [float(v) for v in fr["o"]], "x": [float(v) for v in x], "y": [float(v) for v in y],
            "z": [float(v) for v in z], "name": c.get("name", "")}


def _connector_axis(state, fid, which="z"):
    """(origin, unit direction) of one axis of a mate connector's frame: z, x, or y = z cross x."""
    c = state.connectors.get(fid)
    if c is None or "frame" not in c:
        raise K.KernelError("Missing mate connector")
    if which not in ("z", "x", "y"):
        raise K.KernelError("Unknown connector axis")
    fr = c["frame"]
    z, x = np.asarray(fr["z"], float), np.asarray(fr["x"], float)
    d = {"z": z, "x": x, "y": np.cross(z, x)}[which]
    return np.asarray(fr["o"], float), d / np.linalg.norm(d)


def build_axis(state, p):
    """The construction axis an axis feature describes: {o, d, span}."""
    t = axis_type(p)
    if t is None:
        raise K.KernelError("That selection does not fit an axis type")
    if t not in AXIS_TYPE_NAMES or t == "auto":
        raise K.KernelError("Unknown axis type")
    items = axis_items(p)
    if t == "two_planes":
        if len(items) != 2 or any(axis_role(k, r) != "plane" for k, r in items):
            raise K.KernelError("Pick two planes or planar faces")
        a, b = (_axis_plane(state, k, r) for k, r in items)
        d = np.cross(a.normal, b.normal)
        if np.linalg.norm(d) < 1e-9:
            raise K.KernelError("Those planes are parallel")
        d = d / np.linalg.norm(d)
        M = np.array([a.normal, b.normal, d])               # the point of the line nearest the first plane's origin
        o = np.linalg.solve(M, np.array([a.normal @ a.origin, b.normal @ b.origin, d @ a.origin]))
        span = None
    elif t == "point_normal":
        pts = [(k, r) for k, r in items if axis_role(k, r) == "point"]
        rest = [(k, r) for k, r in items if axis_role(k, r) in ("plane", "round", "surface")]
        if len(items) != 2 or len(pts) != 1 or len(rest) != 1:
            raise K.KernelError("Pick one point and one face or plane")
        o = _axis_point(state, *pts[0])
        o_on, d = _axis_surface_normal(state, rest[0][0], rest[0][1], o)
        span = None
    elif t == "face_point":
        if len(items) != 1 or items[0][0] not in ("face", "plane"):
            raise K.KernelError("Pick one face")
        if not p.get("click"):
            raise K.KernelError("Click the face where the axis should be")
        o, d = _axis_surface_normal(state, items[0][0], items[0][1], np.asarray(p["click"], float))
        span = None
    elif t == "face_center":
        if len(items) != 1 or axis_role(*items[0]) != "plane":
            raise K.KernelError("Pick one flat face or plane")
        kind, ref = items[0]
        if kind == "plane":
            pl = _axis_plane(state, kind, ref)
            o, d = pl.origin, pl.normal
        else:                               # where a mate connector on the face sits: its centre, Z out of the part
            from . import assembly as AS
            pid, face = resolve(state, ref, "face")
            shape = state.parts[pid].shape
            index = next(i for i, s in enumerate(K.faces(shape)) if s.IsSame(face))
            fr = AS.connector_frame(shape, "face", index)
            o, d = fr["o"], fr["z"]
        span = None
    elif t == "point_parallel":
        pts = [(k, r) for k, r in items if axis_role(k, r) == "point"]
        lines = [(k, r) for k, r in items if axis_role(k, r) in ("line", "axis")]
        if len(items) != 2 or len(pts) != 1 or len(lines) != 1:
            raise K.KernelError("Pick one point and one straight line")
        o = _axis_point(state, *pts[0])
        d = _axis_line(state, *lines[0])[1]
        span = None
    elif t == "connector":
        if len(items) != 1 or items[0][0] != "connector":
            raise K.KernelError("Pick one mate connector")
        ref = items[0][1]
        o, d = _connector_axis(state, ref.get("fid"), p.get("connector_axis") or ref.get("axis") or "z")
        span = None
    elif t == "edge":
        if len(items) != 1:
            raise K.KernelError("Pick one edge")
        kind, ref = items[0]
        if kind == "sketch_line":
            o, d = resolve_axis(state, ref)
            sk = state.sketches[ref["sketch"]]
            e = sk.sketch.entities[ref["line"]]
            ends = [sk.plane.to_world(*sk.sketch.points[e[k]]) for k in ("p1", "p2")]
        elif kind == "edge":
            _, e = resolve(state, ref, "edge")
            ln = K.edge_line(e)
            info = K.edge_info(e)
            if ln is not None:
                o, d = ln
                ends = [info["p0"], info["p1"]]
            elif "axis" in info:
                o, d, ends = np.array(info["center"]), np.array(info["axis"]), []
            else:
                raise K.KernelError("Pick a straight or circular edge")
        else:
            raise K.KernelError("Pick a straight or circular edge")
        span = _axis_span(o, d, ends) if ends else None
    elif t == "round_face":
        if len(items) != 1 or items[0][0] != "face":
            raise K.KernelError("Pick one cylindrical, conical or toroidal face")
        _, face = resolve(state, items[0][1], "face")
        hit = K.face_axis(face)
        if hit is None:
            raise K.KernelError("Pick a cylindrical, conical or toroidal face")
        o, d, (t0, t1) = hit
        span = None if t1 - t0 < 1e-9 else [t0, t1]
    else:
        if len(items) != 2 or any(k not in ("vertex", "sketch") for k, _ in items):
            raise K.KernelError("Pick two points")
        a, b = (_axis_point(state, k, r) for k, r in items)
        if np.linalg.norm(b - a) < 1e-7:
            raise K.KernelError("Those two points are in the same place")
        o, d = a, (b - a) / np.linalg.norm(b - a)
        span = [0.0, float(np.linalg.norm(b - a))]
    o, d = np.asarray(o, float), np.asarray(d, float)
    d = d / np.linalg.norm(d)
    if p.get("flip"):
        d = -d
        span = None if span is None else [-span[1], -span[0]]
    return {"o": [float(x) for x in o], "d": [float(x) for x in d], "span": span}


def region_signature(face, outer=None):
    """What identifies a sketch region: where it is and how big, and — when known — `outer`, the ids of the sketch
    curves its outside boundary runs along. Curve ids survive edits to the sketch, so a region keeps being found
    after holes are drawn inside it or it is resized, as in Onshape."""
    info = K.face_info(face)
    sig = {"c": info["c"], "area": info["area"], "loops": K.face_loops(face), "edges": len(K.edges(face))}
    if outer:
        sig["outer"] = outer
        lo, hi = K.bbox(face)
        sig["box"] = [[float(x) for x in lo], [float(x) for x in hi]]      # where it was, for a later split
    return sig


def _split_pieces(r, pairs):
    """The region of ref r after a line was drawn across it: the regions that each run along some of its old
    outline curves, lie where it was, and between them run along all of those curves with about its area (less
    for any holes drawn at the same time). Nearest first, so a neighbour that merely shares an edge is left out.
    None if no such set."""
    want = set(r["outer"])
    box = r.get("box")
    pad = 0.0
    if box:
        lo, hi = np.asarray(box[0], float), np.asarray(box[1], float)
        pad = 0.02 * float(np.linalg.norm(hi - lo)) + 1e-6
    cands = []
    for f, info in pairs:
        o = set(info.get("outer") or ())
        if not (o & want):
            continue
        c = np.asarray(info["c"], float)
        if box and (np.any(c < lo - pad) or np.any(c > hi + pad)):
            continue
        cands.append((float(np.linalg.norm(c - np.asarray(r["c"], float))), f, info))
    cands.sort(key=lambda t: t[0])
    got, area, covered = [], 0.0, set()
    for _d, f, info in cands:
        if area + info["area"] > r["area"] * 1.02 + 1e-9:
            continue
        got.append(f)
        area += info["area"]
        covered |= set(info["outer"])
        if want <= covered:
            break
    return got if len(got) > 1 and want <= covered else None


def _joined(faces_):
    """Pieces of a split region as the one face they make together (the line across it dropped), or None."""
    try:
        sh = faces_[0]
        for q in faces_[1:]:
            sh = K.fuse(sh, q)
        fs = K.faces(K.clean(sh))
        total = sum(K.face_info(q)["area"] for q in faces_)
        if len(fs) == 1 and abs(K.face_info(fs[0])["area"] - total) < 1e-6 * max(total, 1.0):
            return fs[0]
    except Exception:
        pass
    return None


def region_outers(sk, plane, regions):
    """For each region face: the sorted ids of the sketch curves its outer boundary runs along, or None when an
    edge of it can't be put down to one curve (text outlines, say)."""
    from OCP.BRepAdaptor import BRepAdaptor_Curve
    from OCP.BRepTools import BRepTools
    from .naming import CurveLocator
    loc = CurveLocator(sk)
    if not loc.owners or not regions:
        return [None] * len(regions)
    out = []
    for face in regions:
        ids = set()
        for e in K.edges(BRepTools.OuterWire_s(face)):
            ad = BRepAdaptor_Curve(e)
            mid = ad.Value((ad.FirstParameter() + ad.LastParameter()) / 2)
            cid = loc.find(plane.to_local(np.array([mid.X(), mid.Y(), mid.Z()])))
            if cid is None:
                ids = None
                break
            ids.add(cid)
        out.append(sorted(ids) if ids else None)
    return out


def _region_score(info, r, bb):
    scale = math.sqrt(max(info["area"], r["area"], 1e-9))
    s = np.linalg.norm(np.array(info["c"]) - np.array(r["c"])) / scale
    if bb is not None and r.get("bb"):
        s = min(s, np.linalg.norm(_norm_pos(info["c"], bb) - _norm_pos(r["c"], r["bb"])))
    s += abs(info["area"] - r["area"]) / max(info["area"], r["area"], 1e-9)
    if "loops" in r:
        s += abs(info["loops"] - r["loops"]) * 1.0
        s += min(abs(info["edges"] - r["edges"]), 4) * 0.15
    return s


def _note_twins(infos):
    """Regions bounded by the very same curves (the two halves of a circle with a line across it) can only be told
    apart by where they lie: each is given all their places, so that when the sketch is resized they can be matched
    up together (#150)."""
    groups = {}
    for info in infos:
        if info.get("outer"):
            groups.setdefault(tuple(info["outer"]), []).append(info)
    for same in groups.values():
        if len(same) > 1:
            places = [[*map(float, i["c"]), float(i["area"])] for i in same]
            for i, info in enumerate(same):
                info["twins"], info["twin"] = places, i
    return infos


def _match_twins(places, bb0, infos, bb1):
    """Which region each of `places` ([x, y, z, area], as they were picked) is now, matched all together so that no
    two get the same one, as indices into infos. Squared distances: the best match then keeps the regions in the same
    order however far they all moved."""
    from scipy.optimize import linear_sum_assignment
    old, new = np.array([q[:3] for q in places], float), np.array([i["c"] for i in infos], float)
    a0, a1 = np.array([q[3] for q in places], float), np.array([i["area"] for i in infos], float)
    size = ((a0[:, None] - a1[None, :]) / np.maximum(np.maximum(a0[:, None], a1[None, :]), 1e-9)) ** 2
    scale = max(float(np.mean(a0)), 1e-9)
    costs = [((old[:, None] - new[None, :]) ** 2).sum(2) / scale + size]
    if bb0 is not None and bb1 is not None:                  # (or by where they lie within the whole sketch)
        u, v = np.array([_norm_pos(q, bb0) for q in old]), np.array([_norm_pos(q, bb1) for q in new])
        costs.append(((u[:, None] - v[None, :]) ** 2).sum(2) + size)
    picks = [(float(c[rows, cols].sum()), cols) for c in costs for rows, cols in [linear_sum_assignment(c)]]
    return [int(i) for i in min(picks, key=lambda t: t[0])[1]]


def _twin_of(r, refs, same, bb):
    """The face for ref r among `same` regions [(face, info)], all bounded by the same curves as it was: matched
    together with the others like it. None when there's nothing to match it with."""
    infos = [info for _f, info in same]
    if len(r.get("twins") or ()) == len(same):
        return same[_match_twins(r["twins"], r.get("bb"), infos, bb)[r["twin"]]][0]
    places = []                                              # (files from before the twins were noted down)
    for q in refs:
        at = [*map(float, q["c"]), float(q["area"])]
        if q["sketch"] == r["sketch"] and q.get("outer") == r["outer"] and at not in places:
            places.append(at)
    if not 1 < len(places) <= len(same):
        return None
    mine = places.index([*map(float, r["c"]), float(r["area"])])
    return same[_match_twins(places, r.get("bb"), infos, bb)[mine]][0]


def _outer_match(r, refs, pairs, bb, guess):
    """The region face whose outside runs along the sketch curves ref r's did (r["outer"]), upstream's matching:
    the same curves (however much it changed inside or in size), else a region whose outside still runs along every
    one of them (a notch cut in, corners filleted), else its pieces joined back into one face (a line drawn across).
    With `guess`, regions that share the same curves are told apart by where they lie (twins). Returns (face or
    None, the pairs a position match should still look at)."""
    same = [(f, info) for f, info in pairs if info.get("outer") == r["outer"]]
    if not same:
        want = set(r["outer"])
        same = [(f, info) for f, info in pairs if info.get("outer") and want <= set(info["outer"])]
    if len(same) == 1:
        return same[0][0], pairs
    if same:
        if guess:
            twin = _twin_of(r, refs, same, bb)
            if twin is not None:
                return twin, same
        return None, same
    pieces = _split_pieces(r, pairs)
    whole = _joined(pieces) if pieces else None
    return whole, pairs


# the sketch entity ids a region name is built from: each edge of its outer loop is seeded `<entity id>;SKT;...`
_REGION_NAME_CURVE = re.compile(r"(?:^|[(|])([^;()|]+);" + N.OP_SKETCH + ";")


def _lost_region(name):
    """The error for a named region reference that the sketch no longer has, worded as `_lost_element` words a
    lost face or edge: the first line is for a person, the region name (long and internal) goes on a second
    line for bug reports and on the exception as `element_name`."""
    err = K.KernelError("The sketch region this feature uses is gone: the sketch changed and its outline is no "
                        "longer there. Edit this feature and pick the region again.\nElement: " + str(name))
    err.element_name = str(name)
    return err


def _outline_curves(name):
    """The ids of the sketch entities a region name is built from: the curves round its outside."""
    return frozenset(_REGION_NAME_CURVE.findall(name or ""))


def _split_region_pieces(sk, ref, refs=()):
    """The regions of sketch result `sk` that tile the region a named reference `ref` was picked as, when no
    region has that name any more; None when the picked region cannot be found exactly.

    A region is named from the pieces of the sketch curves its outer loop runs along (naming.name_sketch), so
    a curve drawn later that crosses the region, or only meets one of those curves, renames it or cuts it into
    several. The curves of the old outline are read back from the name. While every one of them is still in
    the sketch, the regions of those curves alone are built: no other curve cut the picked region's outline
    there, so it is one of them, the one whose outside runs along the same curves. Every region of the whole
    sketch lies inside it or outside it, and the ones inside are the picked region, cut up.

    The stored name itself is not looked up among them: the suffix of a curve's piece depends on the other
    curves of the sketch. Regions the same curves bound (the two sides of a chord) can therefore not be told
    apart, and are used only when `refs`, the feature's references, pick every one of them. Nothing is matched
    by position or size (ADR 0003): a curve of the outline deleted, an outline that no longer closes, or one
    twin of several gives None.

    A region picked with a hole in it is not looked for. Its name covers the outer loop only, so once the
    hole's curve is joined to the outline nothing in the reference says which pieces were the hole."""
    if ref.get("loops", 1) != 1:
        return None
    ids = _outline_curves(ref["name"])
    every = sk.sketch.curves()
    curves = [c for c in every if c.get("id") in ids]
    if not ids or {c["id"] for c in curves} != ids or len(curves) == len(every):
        return None                      # a curve of the outline is gone, or no other curve could have cut it
    try:
        joins = []
        regions, history, edges = K.sketch_regions(sk.plane, curves, with_history=True, joins=joins)
        named = N.name_sketch(regions, history, edges, ref["sketch"], joins)
        whole = [r for r in regions if _outline_curves(named.name_of(r)) == ids]
        picked = {q["name"] for q in refs if q.get("name") and q["sketch"] == ref["sketch"]
                  and q.get("loops", 1) == 1 and _outline_curves(q["name"]) == ids} | {ref["name"]}
        if not whole or (len(whole) > 1 and len(picked) != len(whole)):
            return None                  # no such outline now, or twins of which only some were picked
        pieces = [r for r in sk.regions if any(K.point_inside_face(w, K.interior_point(r)) for w in whole)]
        area = sum(K.face_info(r)["area"] for r in pieces)
        want = sum(K.face_info(w)["area"] for w in whole)
    except (N.NamingError, K.KernelError):
        return None
    if not pieces or abs(area - want) > 1e-6 * max(want, 1.0):
        return None                      # the pieces do not cover it exactly: not the same region
    return pieces


def _picked_twins(ref, refs):
    """How many different regions among `refs` (named, one loop, in ref's sketch) have the outline ref has: more
    than one when the feature picked several regions the same curves bound (see `_split_region_pieces`). One
    region listed twice is still one."""
    ids = _outline_curves(ref["name"])
    return len({q["name"] for q in refs if q.get("name") and q["sketch"] == ref["sketch"] and q.get("loops", 1) == 1
                and _outline_curves(q["name"]) == ids})


def _same_area(face, pieces):
    """Does `face` cover what `pieces` (region faces that do not overlap) cover? Both lie inside one old region,
    so equal area is equal extent."""
    a, b = K.face_info(face)["area"], sum(K.face_info(f)["area"] for f in pieces)
    return abs(a - b) <= 1e-6 * max(a, b, 1.0)


def resolve_regions(state: ModelState, refs, fid=None, split=False):
    """The region faces a list of region references point at.

    A reference that carries a name resolves to the region of that name first (ADR 0003,
    docs/reference/element-naming.md § 6), never to a nearest match. When no region has that name any more:
    1. a caller that asks with `split` gets the regions that tile it, when curves drawn since have cut the region
       up or cut the curves of its outline (`_split_region_pieces`). One reference can then give several faces,
       and no face is returned twice. That suits a feature that merges its profiles (extrude, revolve, sweep:
       `_profiles`), not one that treats each region on its own (a thin wall round each outline, a loft profile,
       a sheet per region). It is an exact tiling, so the feature is not flagged recovered.
    2. for a reference that carries `outer`, the region whose outline still runs along the same sketch curves is
       looked for (a containing outline, or the pieces of a split region joined back: card 2 of the upstream
       merge); a hit flags feature `fid` recovered.
    3. without either the reference is an error (`_lost_region`).
    Where both 1 and 2 answer, they cover the same area unless a curve drawn since cut a piece out of the region
    while its outline still runs along every old curve (a notch): the tiling then still holds the notch, the
    containing outline does not. The tiling is used where they agree, the containing outline where they differ
    (card 2 names the notch; tests/test_face_edge_names.py pins it). Regions the same curves bound are a case
    apart: when the references pick more than one of them, the tiling answers for them all together, so its area
    says nothing about one of them, and the outline match cannot tell them apart. The tiling is used.
    A legacy reference with no name falls back to the curve matching and then to the geometric `_region_score`
    matcher, and feature `fid` is flagged recovered."""
    out = []
    for r in refs:
        sk = state.sketches.get(r["sketch"])
        if sk is None:
            raise K.KernelError("Missing sketch")
        pairs = list(zip(sk.regions, sk.region_info))
        name = r.get("name")
        if name:
            if name in sk.region_names:
                out.append(sk.regions[sk.region_names.index(name)])
                continue
            pieces = _split_region_pieces(sk, r, refs) if split else None
            face = _outer_match(r, refs, pairs, sk.bb, guess=False)[0] if r.get("outer") else None
            if pieces is not None and (face is None or _same_area(face, pieces) or _picked_twins(r, refs) > 1):
                out += pieces
                continue
            if face is None:
                raise _lost_region(name)
            if fid is not None:
                state.recovered.add(fid)
            out.append(face)
            continue
        if fid is not None:
            state.recovered.add(fid)
        if r.get("outer"):
            face, pairs = _outer_match(r, refs, pairs, sk.bb, guess=True)
            if face is not None:
                out.append(face)
                continue
        best, best_s = None, 1e9
        for f, info in pairs:
            s = _region_score(info, r, sk.bb)
            if s < best_s:
                best, best_s = f, s
        if best is None or best_s > 1.5:
            raise K.KernelError("Missing sketch region")
        out.append(best)
    if split:                            # a piece may also be picked by its own name, or lie in two references
        out = [f for i, f in enumerate(out) if not any(f.IsSame(g) for g in out[:i])]
    return out


def region_ref(state_or_result, sketch_fid, face):
    """Signature of a sketch region. Accepts a ModelState or the SketchResult itself."""
    sr = state_or_result
    if isinstance(sr, ModelState):
        sr = sr.sketches.get(sketch_fid)
    info, i = None, sr.region_index(face) if sr is not None else None
    if i is not None and i < len(sr.region_info):
        info = dict(sr.region_info[i])
    ref = {"sketch": sketch_fid, **(info or region_signature(face))}
    if i is not None and i < len(sr.region_names) and sr.region_names[i]:
        ref["name"] = sr.region_names[i]
    if sr is not None and sr.bb is not None:
        ref["bb"] = [list(map(float, sr.bb[0])), list(map(float, sr.bb[1]))]
    return ref


def round_face_axis(face):
    """(point, unit direction) of the axis of a round face, or None when the face has none.

    A cylinder, cone or torus gives the surface's own axis. A flat face qualifies only when every edge of its
    outer wire is a circle or arc and they all share one centre (disc, annulus, arc-bounded face); the axis then
    runs through that centre along the outward normal, not through the centroid."""
    fa = K.face_axis(face)
    if fa is not None:
        return np.array(fa[0], float), np.array(fa[1], float)
    if K.planar_face_plane(face) is None:
        return None
    from OCP.BRepTools import BRepTools
    centres = []
    for e in K.edges(BRepTools.OuterWire_s(face)):
        info = K.edge_info(e)
        if "center" not in info:
            return None
        centres.append(np.array(info["center"], float))
    if not centres or any(np.linalg.norm(c - centres[0]) > 1e-6 for c in centres):
        return None
    return centres[0], K.face_outward_normal(face)


def resolve_axis(state: ModelState, ref):
    kind = ref.get("kind")
    if kind == "std":
        d = {"X": [1, 0, 0], "Y": [0, 1, 0], "Z": [0, 0, 1]}[ref["name"]]
        return np.zeros(3), np.array(d, float)
    if kind == "sketch_line":
        sk = state.sketches.get(ref["sketch"])
        if sk is None or ref["line"] not in sk.sketch.entities:
            raise K.KernelError("Missing axis")
        e = sk.sketch.entities[ref["line"]]
        a = sk.plane.to_world(*sk.sketch.points[e["p1"]])
        b = sk.plane.to_world(*sk.sketch.points[e["p2"]])
        d = b - a
        if np.linalg.norm(d) < 1e-9:
            raise K.KernelError("Axis has zero length")
        return a, d / np.linalg.norm(d)
    if kind == "sketch_circle":
        sk = state.sketches.get(ref["sketch"])
        if sk is None or ref["entity"] not in sk.sketch.entities:
            raise K.KernelError("Missing axis")
        e = sk.sketch.entities[ref["entity"]]
        if e.get("type") not in ("circle", "arc"):
            raise K.KernelError("Pick a circle or an arc as the axis")
        return sk.plane.to_world(*sk.sketch.points[e["c"]]), np.array(sk.plane.normal, float)
    if kind == "face":
        _, face = resolve(state, ref["face"], "face")
        ax = round_face_axis(face)
        if ax is None:
            raise K.KernelError("Pick a round face, an edge, a sketch line or an axis")
        return ax
    if kind == "edge":
        _, e = resolve(state, ref["edge"], "edge")
        ln = K.edge_line(e)
        if ln is None:
            info = K.edge_info(e)
            if "axis" in info:
                return np.array(info["center"]), np.array(info["axis"])
            raise K.KernelError("Axis edge must be straight or circular")
        return ln
    if kind == "axis":
        ax = state.axes.get(ref.get("fid"))
        if ax is None:
            raise K.KernelError("Missing axis")
        return np.array(ax["o"], float), np.array(ax["d"], float)
    if kind == "connector":
        return _connector_axis(state, ref.get("fid"), ref.get("axis") or "z")
    if kind == "face":                         # a round face: the axis it turns about
        _, f = resolve(state, ref["face"], "face")
        ax = K.face_axis(f)
        if ax is None:
            raise K.KernelError("Axis face must be round (a cylinder, cone or other turned face)")
        return ax[0], ax[1]                    # (face_axis also gives the face's span along it)
    if kind == "face_normal":                  # a flat face, as a direction (#91): square to it
        _, f = resolve(state, ref["face"], "face")
        pl = K.planar_face_plane(f, ref_outward(ref["face"]))
        if pl is None:
            raise K.KernelError("That face isn't flat — pick a flat face, a plane, an edge or an axis")
        return np.asarray(K.face_info(f)["c"], float), np.asarray(pl.normal, float)
    if kind == "plane_normal":                 # a plane, as a direction (#91): its normal
        pl = resolve_plane(state, ref.get("plane") or {})
        return np.asarray(pl.origin, float), np.asarray(pl.normal, float)
    if kind == "mate_connector":               # its Z axis
        if "inline" in ref:                    # one made in the feature's own dialog (#67)
            fr = inline_connector(state, ref["inline"])
            return np.asarray(fr["o"], float), np.asarray(fr["z"], float)
        fr = connector_frame(state, ref.get("fid"))
        if fr is None:
            raise K.KernelError("Missing axis: the mate connector is gone")
        return np.asarray(fr["o"], float), np.asarray(fr["z"], float)
    raise K.KernelError("Select an axis")


# --------------------------------------------------------------------------- applying a body to the part set

def is_compound_part(part) -> bool:
    """A compound of solids (from the Compound feature): one part made of several solids that share their
    touching faces. Every other part is a single solid."""
    return part is not None and len(K.solids(part.shape)) > 1


def part_kind(part) -> str:
    """"solid", "compound" (several solids), "surface" or "curve" (only edges: a helix, a projected curve …)."""
    n = len(K.solids(part.shape))
    if n:
        return "compound" if n > 1 else "solid"
    return "surface" if K.has_faces(part.shape) else "curve"


def set_part_shape(state: ModelState, part: Part, shape, named=None):
    """Store a new shape for a part; disjoint solids become separate parts (like Onshape) — except a compound,
    which stays one part and is glued again so its solids keep sharing their touching faces.

    `named` is the NamedShape of `shape` (from `name_feature`): each piece keeps the names of its own
    elements. Without it the part has no names until a feature names it. A re-glued compound is a new shape
    the names do not describe, so it keeps none."""
    pieces = K.bodies(shape)
    if is_compound_part(state.parts.get(part.id)) and len(K.solids(shape)) > 1:
        try:
            glued = K.glue_solids(K.solids(shape))
        except K.KernelError:
            glued = K.make_compound(K.solids(shape))
        state.parts[part.id] = Part(part.id, part.name, glued, part.color)
        state.set_named(part.id, named if named is not None and named.shape is not None and named.shape.IsSame(glued) else None)
        return
    if len(pieces) <= 1:
        one = pieces[0] if K.solids(shape) else shape      # an open result with no solid keeps its form
        state.parts[part.id] = Part(part.id, part.name, one, part.color)
        state.set_named(part.id, named.restrict(one) if named is not None and named.shape is not None else None)
        return
    state.parts[part.id] = Part(part.id, part.name, pieces[0], part.color)
    state.set_named(part.id, named.restrict(pieces[0]) if named is not None else None)
    old_base = state.old_ids.get(part.id)
    for i, extra in enumerate(pieces[1:], 1):
        pid = f"{part.id}.{i}"
        if old_base is not None:
            state.old_ids[pid] = f"{old_base}.{i}"
        state.parts[pid] = Part(pid, f"{part.name} ({i + 1})", extra, part.color)
        state.set_named(pid, named.restrict(extra) if named is not None else None)


def _stamp_severed_siblings(state: ModelState, inputs, fid, op):
    """ADR 0008: the other pieces of a severed solid that a stamping feature ran on one piece of get the same
    pass-through stamp (the id without its `.<i>` suffixes and every id that extends it), so the pieces name
    as the one shape they are in FreeCAD. A piece that is itself an input is named by the operation."""
    given = {i for i in inputs or () if isinstance(i, str)}
    for pid in list(given):
        head, slash, tail = pid.rpartition("/")
        if not slash:
            continue
        root = head + slash + tail.split(".")[0]
        for sib in list(state.parts):
            if sib in given or not (sib == root or sib.startswith(root + ".")):
                continue
            nm = state.named(sib)
            if nm is not None and not (nm.stamped_from is not None and nm.stamped_from[0] == fid):
                given.add(sib)      # a family is stamped once, whichever of its pieces were the inputs
                state.set_named(sib, N.stamp_all(nm, fid, op))


def name_feature(state: ModelState, fid, inputs, shape, history, op, part=None, stamp=True, roles=None):
    """The naming step of a feature runner: the NamedShape of `shape`, a kernel helper's result.

    How a feature runner uses naming (docs/reference/element-naming.md, "How a feature runner uses
    naming"): call the kernel helper with `with_history=True`, which returns `(shape, history)`,
    then call this once per helper call with

      state    the ModelState being built;
      fid      the feature's id, which becomes the tag of the fragment it adds to every name;
      inputs   what the helper was given, in its order: part ids (resolved to that part's map, so
               call this BEFORE popping or replacing the part), a sketch's `SketchResult.named`, or
               any NamedShape. None and parts without a map are skipped;
      shape, history   the helper's result and history;
      op       the helper's name (`"extrude"`, `"revolve"`, `"fuse"`, `"cut"`, `"common"`, ...: a key
               of `naming.OP_FOR`) or an op code;
      part     optional part id: the result is also stored as that part's map (`state.names`);
      stamp    False keeps an untouched element's name as it is (what `apply_body` does);
      roles    optional [(element of `shape`, input element, role)] the history cannot name, such
               as the up-to sweep's end cap (`naming.name_result`).

    The map is returned either way. A result that cannot be named (a feature id that cannot go in a
    name) comes back with no names rather than failing the feature; its references then fail loudly
    on the next rebuild, as ADR 0003 asks. To make the result a part, pass the map on:
    `apply_body(..., named=...)`, `set_part_shape(..., named=...)` or `state.set_named(pid, named)`.
    """
    sources = []
    for i in inputs or ():
        n = state.named(i) if isinstance(i, str) else i
        if n is not None and n.stamped_from is not None and n.stamped_from[0] == fid \
                and n.stamped_from[1] is not None:
            n = n.stamped_from[1]        # stamped as a sibling by this feature; it runs on this piece too
        if n is not None:
            sources.append(n)
    try:
        named = N.name_result(shape, history, sources, fid, N.OP_FOR.get(op, op), stamp, roles)
    except N.NamingError:
        named = N.NamedShape(shape, {})
    if stamp:
        named.stamped_from = (fid, None)        # this map carries the feature's stamp; its siblings are stamped too
        _stamp_severed_siblings(state, inputs, fid, op)
    if part is not None:
        state.set_named(part, named)
    return named


REFERENCE_ONLY = "Context bodies are reference only"


def check_reference_parts(before, state):
    """I5.3: a feature may read a Context body but not change it. Raises when a reference part of `before`
    is gone from `state`, has another shape, or lost its flag."""
    for pid, old in before.items():
        if not old.reference:
            continue
        new = state.parts.get(pid)
        if new is None or not new.reference or new.shape is not old.shape:
            raise K.KernelError(REFERENCE_ONLY)


def apply_body(state: ModelState, body, op: str, fid: str, scope=None, named=None):
    """Merge a tool body into the model according to op: new / add / remove / intersect.

    `named` is the body's NamedShape, or a list of them when the body is a compound of named parts
    (a boolean's tools). Every part the body changes gets its element map from the boolean's history;
    an element the body leaves alone keeps its name. With no `named` the body's own elements have no
    names (a feature not yet routed through `name_feature`) but the part's other faces keep theirs."""
    if body is None:
        raise K.KernelError("Feature produced no geometry")
    sols = K.solids(body)
    surfs = [b for b in K.bodies(body) if not K.solids(b)]
    if not sols and not surfs:
        raise K.KernelError("Feature produced no solid")
    tool = [] if named is None else list(named) if isinstance(named, (list, tuple)) else [named]
    # an unscoped feature leaves Context bodies alone (I5.3); curves (helixes) aren't material: never merge into them
    targets = [state.parts[p] for p in (scope or [i for i, q in state.parts.items() if not q.reference])
               if p in state.parts and K.faces(state.parts[p].shape)]
    if not sols:
        if op in ("remove", "intersect"):
            raise K.KernelError("Remove and Intersect are not available for surfaces")
        _apply_surfaces(state, surfs, op, fid, [p for p in targets if K.is_surface(p.shape)], tool)
        return
    targets = [p for p in targets if not K.is_surface(p.shape)]    # parts merge with parts, surfaces with surfaces
    if op == "add":
        # a compound keeps its separate solids: Add would fuse them into one, so new material isn't merged into it
        targets = [p for p in targets if not is_compound_part(p)]
    if op == "new" or (op == "add" and not targets):
        for s in sols:
            state.set_named(state.new_part(s, fid).id, _piece(tool, s))
        _apply_surfaces(state, surfs, op, fid, [p for p in state.parts.values() if K.is_surface(p.shape)
                        and (not scope or p.id in scope) and not p.reference] if op == "add" else [], tool)
        return
    if op == "add":
        remaining = []
        for s in sols:
            hit = [p for p in targets if K.touches_or_intersects(p.shape, s)]
            if not hit:
                remaining.append(s)
                continue
            keep = hit[0]
            shape, maps = keep.shape, [state.named(keep.id)]
            for p in hit[1:]:
                shape, h = K.fuse(shape, p.shape, with_history=True)
                maps = [name_feature(state, fid, maps + [state.named(p.id)], shape, h, "fuse", stamp=False)]
                state.parts.pop(p.id, None)
                targets.remove(p)
            shape, h = K.fuse(shape, s, with_history=True)
            result = name_feature(state, fid, maps + tool, shape, h, "fuse", stamp=False)
            state.parts[keep.id] = Part(keep.id, keep.name, shape, keep.color)
            state.set_named(keep.id, result)
            targets[targets.index(keep)] = state.parts[keep.id]
        for s in remaining:
            state.set_named(state.new_part(s, fid).id, _piece(tool, s))
        _apply_surfaces(state, surfs, op, fid, [p for p in state.parts.values() if K.is_surface(p.shape)
                        and (not scope or p.id in scope) and not p.reference], tool)
        return
    hit_any = False
    for p in list(targets):
        if not K.intersects(p.shape, body):
            continue
        hit_any = True
        make, code = (K.cut, "cut") if op == "remove" else (K.common, "common")
        res, h = make(p.shape, body, with_history=True)
        result = name_feature(state, fid, [state.named(p.id)] + tool, res, h, code, stamp=False)
        if not K.solids(res):
            state.parts.pop(p.id)
            continue
        set_part_shape(state, p, res, result)
    if not hit_any:
        raise K.KernelError("Feature does not intersect any part")


def removed_material(before, after):
    """The solid material in `before` that `after` no longer has, as one shape, or None when nothing went.
    Parts both states share untouched are skipped, so only the parts a feature cut are compared."""
    gone = [p.shape for p in before.parts.values() if not p.reference and K.solids(p.shape)
            and not any(q.shape.IsSame(p.shape) for q in after.parts.values())]
    if not gone:
        return None
    kept = [q.shape for q in after.parts.values() if K.solids(q.shape)
            and not any(p.shape.IsSame(q.shape) for p in before.parts.values())]
    out = K.compound(gone) if not kept else K.cut(K.compound(gone), K.compound(kept))
    return out if out is not None and K.solids(out) else None


def _apply_surfaces(state, surfs, op, fid, targets, tool):
    """The surface bodies of a tool body (new / add): `new` makes one `Surface n` part each; `add` sews each
    to the surface parts in `targets` it shares an edge with (the first keeps its id) and makes a new part
    when it touches none."""
    for s in surfs:
        if op != "add":
            state.set_named(state.new_part(s, fid, surface=True).id, _piece(tool, s))
            continue
        hit = [p for p in targets if p.id in state.parts and len(K.as_surface([p.shape, s])) < 2]
        if not hit:
            state.set_named(state.new_part(s, fid, surface=True).id, _piece(tool, s))
            continue
        keep = hit[0]
        merged = K.as_surface([p.shape for p in hit] + [s])
        for p in hit[1:]:
            state.parts.pop(p.id, None)
            state.names.pop(p.id, None)
            targets.remove(p)
        shape = merged[0] if len(merged) == 1 else K.compound(merged)
        state.parts[keep.id] = Part(keep.id, keep.name, shape, keep.color)
        state.set_named(keep.id, None)
        targets[targets.index(keep)] = state.parts[keep.id]
        if len(merged) > 1:
            set_part_shape(state, state.parts[keep.id], shape)


def _piece(tool, solid):
    """The element map of one solid of a tool body: the names its sub-shapes have in the tool maps."""
    out = N.NamedShape(solid, {})
    for t in tool:
        out.names.update(t.restrict(solid).names)
    return out


# --------------------------------------------------------------------------- feature implementations

# --------------------------------------------------------------------------- variables & expressions

# params that hold numbers — these may also be expressions like "#wall * 2"
NUMERIC_KEYS = {"depth", "depth2", "angle", "radius", "distance", "thickness", "offset", "count", "spacing",
                "diameter", "counterbore_dia", "counterbore_depth", "dx", "dy", "dz", "rotate",
                "draft", "pitch", "twist", "scale_end", "major", "length", "clearance", "thread_clearance",
                "countersink_dia", "k", "relief_scale",
                # second-direction / other-side boxes, transform scale and helix: every number box a feature dialog
                # has must be listed here, or an expression typed in it reaches the geometry as text
                "thickness1", "thickness2", "offset2", "draft_angle", "draft_angle2", "angle2", "radius2", "distance2", "spacing2",
                "count2", "scale", "turns", "height", "start_angle"}

# number boxes that hold a whole count
WHOLE_KEYS = {"count", "count2"}


# what each numeric param holds, for unit checking: angles, plain numbers; the rest are lengths
ANGLE_KEYS = {"angle", "rotate", "draft", "twist", "angle2", "draft2", "start_angle", "pressure_angle",
              "draft_angle", "draft_angle2"}
NUMBER_KEYS = {"count", "count2", "k", "relief_scale", "scale_end", "turns", "ray_index", "teeth", "scale"}
ANY_KEYS = {"round_to", "density", "module"}


def param_kind(key) -> str:
    if key in ANGLE_KEYS:
        return "angle"
    if key in NUMBER_KEYS:
        return "number"
    if key in ANY_KEYS:
        return "any"
    return "length"


# numeric params of plugin features: feature type -> set of keys (filled in by freeshape.plugins)
EXTRA_NUMERIC: dict = {"measure_value": {"round_to", "ray_offset", "ray_index", "density"}, "compound": {"tolerance"},
                       "constrained_surface": {"tolerance"}}


def prepare(f, state):
    """A copy of feature f with every expression evaluated against the variables defined so far.
    Also records which feature is about to run, so `resolve` can flag it recovered."""
    state.current_fid = f.get("id")
    p = f.get("params", {})
    keys = NUMERIC_KEYS | EXTRA_NUMERIC.get(f.get("type"), set())
    if not any(isinstance(p.get(k), str) for k in keys):
        return f
    p2 = dict(p)
    for k in keys:
        v = p2.get(k)
        if isinstance(v, str):
            want = param_kind(k) if k in NUMERIC_KEYS else "any"      # plugin fields: not checked
            from .expr import text_problem
            why = text_problem(v, state.vars)
            if why:
                raise K.KernelError(f"{k.replace('_', ' ').capitalize()} '{v}': {why}")
            val = parse_number(v, angle=(want == "angle"), variables=state.vars)
            if val is None:
                bad = [n for n in var_names(v) if n not in state.vars]
                raise K.KernelError(f"Unknown variable #{bad[0]}" if bad else f"Can't read '{v}'")
            from .expr import check_units
            why = check_units(v, want, state.var_kinds)
            if why:
                raise K.KernelError(f"{k.replace('_', ' ').capitalize()} '{v}': {why}")
            p2[k] = int(round(val)) if k in WHOLE_KEYS else val
    return dict(f, params=p2)


def run_variable(state, f):
    p = f["params"]
    name = str(p.get("name", "")).strip().lstrip("#")
    if not name or not name.replace("_", "a").isalnum() or name[0].isdigit():
        raise K.KernelError("Variable names use letters, digits and _ (not starting with a digit)")
    val = parse_number(p.get("expr", ""), variables=state.vars)
    if val is None:
        bad = [n for n in var_names(p.get("expr", "")) if n not in state.vars]
        raise K.KernelError(f"Unknown variable #{bad[0]}" if bad else "Enter a value or expression")
    state.vars[name] = val
    state.var_kinds[name] = "any"          # (the old Variable feature has no unit: never checked)


def run_measure_value(state, f):
    from . import measure_value as MV
    MV.run(state, f)


def run_variable_studio_ref(state, f):
    """Put a Variable Studio's evaluated variables into state.vars at this point in the history. A later
    "variable" feature of the same name overrides it. PartStudioDoc.compute hands the Studio's values in as
    params["resolved"] (it also hashes them into the rebuild cache key); None means the link found nothing."""
    values = f["params"].get("resolved")
    if values is None:
        src = f["params"].get("source") or {}
        if src.get("document") and not src.get("version"):     # another Document is only ever linked at a Version
            raise K.KernelError(f"Variable Studio reference “{src.get('name') or src.get('tab')}”: the link to "
                                f"Document “{src['document']}” has no Version pinned")
        if src.get("document"):
            raise K.KernelError(f"Variable Studio reference “{src.get('name') or src.get('tab')}”: Document not found: "
                                f"“{src['document']}” (or its Version “{src.get('version')}” or the Variable Studio in it "
                                f"is not there)")
        raise K.KernelError(f"Variable Studio not found: {src.get('name') or src.get('path') or src.get('tab') or '(none linked)'}")
    names = f["params"].get("names")
    if names is not None:       # a subset: only the ticked names; one the Studio no longer has is an error
        missing = [n for n in names if n not in values]
        if missing:
            raise K.KernelError(f"Variable Studio has no variable #{missing[0]}")
        values = {n: values[n] for n in names}
    state.vars.update(values)


# ---- saved copy of a Derived feature (I1.3): what it built, kept as blobs so the part stays when its source is gone
_COPY_PARAMS = ("resolved", "saved", "saved_get")      # params the document hands a feature, never saved


def saved_copy_key(f):
    """What a saved copy was made for: the feature's own params (source with its configuration, ticked parts,
    placement). A copy is shown only while this still matches, so editing the feature drops a stale copy."""
    import hashlib
    import json
    p = {k: v for k, v in (f.get("params") or {}).items() if k not in _COPY_PARAMS}
    return hashlib.sha256(json.dumps(p, sort_keys=True, default=str).encode()).hexdigest()


def saved_copy_record(state, fid, key):
    """(entry, blobs) of the parts feature `fid` made in `state`, for a document's `python_builds`: per part its
    BREP and name map as blobs (pyfeature.host.build_record) plus its name and colour; `key` is saved_copy_key.
    None when a part is not one body, solid or surface (restoring takes one solid per part) or the feature made no part."""
    from .pyfeature import host
    entry, blobs = host.build_record(state, fid, {})
    if not entry["parts"] or any(len(K.bodies(state.parts[r["id"]].shape)) != 1 for r in entry["parts"]):
        return None
    del entry["plugin"]
    entry["key"] = key
    for rec in entry["parts"]:
        part = state.parts[rec["id"]]
        rec["name"], rec["color"] = part.name, list(part.color)
    return entry, blobs


def restore_saved_copy(state, f, entry, get):
    """Put the parts of a saved copy into `state` as run_derived does: part `<fid>/<k>` with its saved name map,
    name and colour. `get(key)` returns a blob's bytes (hash-checked). Raises K.KernelError when it is damaged."""
    from .pyfeature import host

    class _Blobs:
        @staticmethod
        def get(key, max_bytes=None):
            return get(key)
    host.restore(state, f, entry, _Blobs)
    for rec in entry["parts"]:
        part = state.parts[rec["id"]]
        color = tuple(rec["color"]) if isinstance(rec.get("color"), list) else part.color
        state.parts[part.id] = Part(part.id, rec.get("name") or part.name, part.shape, color)
        state.old_ids.pop(part.id, None)
    state.feature_part_counts.pop(f["id"], None)


def saved_copy_notice(f):
    src = (f.get("params") or {}).get("source") or {}
    label = src.get("studio_name") or src.get("tab") or "(none linked)"
    return f"Derived source “{label}” is missing: showing the copy saved with this file, which may be stale"


def run_derived(state, f):
    """Bring parts and sketches of another Part Studio into this one, with their element names (ADR 0003).
    PartStudioDoc.compute hands in the source's links.StudioPackage as params["resolved"] (None: the link found
    nothing) and keys the rebuild on its digest. Nothing else crosses (ADR 0007: no variables).

    Part k (1-based) of params["parts"] becomes part `<fid>/<k>`, so a source that gains parts leaves the ids
    alone. Its names are the source's, each with a DRV fragment under this feature's id (naming.name_derived).
    A ticked sketch becomes sketch `<fid>:<sid>`: its regions are rebuilt from the published plane and solved
    sketch, and must carry the published region names, so extrude takes it like a local sketch."""
    p, fid = f["params"], f["id"]
    pkg = p.get("resolved")
    src = p.get("source") or {}
    label = src.get("studio_name") or src.get("tab") or "(none linked)"
    if src.get("document") and not src.get("version"):         # another Document is only ever linked at a Version
        raise K.KernelError(f"Derived source “{label}”: the link to Document “{src['document']}” has no Version pinned")
    if pkg is None and p.get("saved"):                          # the source is missing: show the saved copy (I1.3)
        try:
            restore_saved_copy(state, f, p["saved"], p["saved_get"])
        except K.KernelError as e:
            raise K.KernelError(f"Derived source “{label}” is missing, and the copy saved with this file "
                                f"cannot be read") from e
        return                                                  # saved after placement: nothing moves again
    if pkg is None and src.get("document"):
        raise K.KernelError(f"Derived source “{label}”: Document not found: “{src['document']}” (or its Version "
                            f"“{src.get('version')}” or the Part Studio in it is not there)")
    if pkg is None and src.get("version"):                      # pinned to a Version of this Document (I1.11)
        raise K.KernelError(f"Derived source “{label}”: Version “{src['version']}” of this Document is not there "
                            f"(or the Part Studio is not in it)")
    if pkg is None:
        raise K.KernelError(f"Derived source “{label}” not found. Derived needs the Part Studio to be in a "
                            f"Document with its source: add this Part Studio to a Document to use Derived")
    if pkg.error:
        raise K.KernelError(f"Derived source “{label}” is in error: {pkg.error}")
    for k, pid in enumerate(p.get("parts") or [], 1):
        pub = pkg.parts.get(pkg.aliases.get(pid, pid))
        if pub is None:
            raise K.KernelError(f"Part {pid} is no longer published by “{label}”")
        new = f"{fid}/{k}"
        state.part_counter += 1
        state.parts[new] = Part(new, pub.name, pub.shape, pub.color)
        state.set_named(new, N.name_derived(pub.shape, pub.names, fid))
    for sid in p.get("sketches") or []:
        out = pkg.sketches.get(sid)
        if out is None:
            raise K.KernelError(f"Sketch {sid} is no longer published by “{label}”")
        state.sketches[f"{fid}:{sid}"] = _derived_sketch(out, fid, label)
    # ---- mate connectors (I3.6): a ticked source connector arrives as state.connectors["<fid>:<cid>"], on the
    # derived part, at its published frame. Placement below moves it with the part.
    for cid in p.get("connectors") or []:
        c = (getattr(pkg, "connectors", None) or {}).get(cid)
        if c is None:
            raise K.KernelError(f"Mate connector {cid} is no longer published by “{label}”")
        ticked = [pkg.aliases.get(pid, pid) for pid in p.get("parts") or []]
        if c["part"] not in ticked:
            raise K.KernelError(f"Mate connector {cid} “{c['name']}” is on part {c['part']}, which this Derived "
                                f"does not bring in: tick that part too")
        state.connectors[f"{fid}:{cid}"] = {"name": str(c["name"]), "part": f"{fid}/{ticked.index(c['part']) + 1}",
                                            "frame": {k: [float(v) for v in c["frame"][k]] for k in ("o", "z", "x")}}
    # ---- placement (I4.1): one rigid move of everything this Derived owns, worked out once, applied last
    trsf = _derived_placement(state, p, pkg, label)
    if trsf is not None:
        _place_derived(state, fid, trsf)


def _derived_placement(state, p, pkg, label):
    """The rigid move (a gp_Trsf) that takes the base frame onto the location frame of params["placement"]
    ({"location": connector id, "base": "origin" | a connector id of the source}), or None when the Derived has no
    placement. The location is looked up in state.connectors, which holds only what is built above this feature:
    a mate_connector of this studio, or a derived connector. One defined below, or missing, is an error."""
    from OCP.gp import gp_Trsf
    from . import assembly as AS
    place = p.get("placement")
    if not place:
        return None
    loc_id, base_id = place.get("location"), place.get("base") or "origin"
    loc = state.connectors.get(loc_id)
    if loc is None:
        raise K.KernelError(f"Placement connector {loc_id} is not defined above this Derived: it is missing, or "
                            f"below the Derived in the feature list. Move it above the Derived or pick another")
    if base_id == "origin":
        base = {"o": np.zeros(3), "z": np.array([0.0, 0.0, 1.0]), "x": np.array([1.0, 0.0, 0.0])}
    else:
        c = pkg.connectors.get(base_id)
        if c is None:
            raise K.KernelError(f"Placement base connector {base_id} is no longer published by “{label}”")
        base = c["frame"]
    M = AS.frame_matrix(loc["frame"]) @ np.linalg.inv(AS.frame_matrix(base))
    t = gp_Trsf()
    t.SetValues(*[float(v) for v in M[:3, :4].reshape(-1)])
    return t


def _place_derived(state, fid, trsf):
    """Move every part, sketch and connector this Derived (`fid`) owns by `trsf`, keeping their names
    (namedbuild.Builder.transformed). A connector counts as owned when its part id starts `<fid>/`, so connectors
    that arrive with a part (I3.6) move with it."""
    from OCP.TopLoc import TopLoc_Location
    from . import assembly as AS
    from .namedbuild import Builder
    b, loc = Builder(fid), TopLoc_Location(trsf)
    M = np.eye(4)
    M[:3, :4] = [[trsf.Value(r, c) for c in range(1, 5)] for r in range(1, 4)]
    for pid in [k for k in state.parts if k.startswith(f"{fid}/")]:
        part, named = state.parts[pid], state.named(pid)
        moved = b.transformed(named, trsf) if named is not None else None
        shape = moved.shape if moved is not None else part.shape.Moved(loc)
        state.parts[pid] = Part(pid, part.name, shape, part.color, part.face_colors)
        state.set_named(pid, moved)
    for key in [k for k in state.sketches if k.startswith(f"{fid}:")]:
        res = state.sketches[key]
        pl = res.plane
        plane = K.Plane(M[:3, :3] @ pl.origin + M[:3, 3], M[:3, :3] @ pl.xdir, M[:3, :3] @ pl.normal)
        if not res.regions:
            state.sketches[key] = SketchResult(plane, res.sketch, [], [], None, None, [])
            continue
        named = b.transformed(res.named, trsf)
        old_faces, new_faces = K.faces(res.named.shape), K.faces(named.shape)      # same order: a rigid move
        regions = [new_faces[next(i for i, g in enumerate(old_faces) if g.IsSame(r))] for r in res.regions]
        state.sketches[key] = SketchResult(plane, res.sketch, regions, [region_signature(r) for r in regions],
                                           K.bbox(named.shape), named, [named.name_of(r) for r in regions])
    for cid, c in list(state.connectors.items()):
        if str(c["part"]).startswith(f"{fid}/"):
            fr = AS.transform_frame(M, {k: np.asarray(c["frame"][k], float) for k in ("o", "z", "x")})
            state.connectors[cid] = dict(c, frame={k: [float(v) for v in fr[k]] for k in ("o", "z", "x")})


def _derived_sketch(out, fid, label):
    """The SketchResult of a published sketch `out` (engine.contract.SketchOut) as run_derived brings it in."""
    pl = out.plane
    plane = K.Plane(np.array(pl["origin"], float), np.array(pl["xdir"], float), np.array(pl["normal"], float))
    sk = Sketch.from_dict(out.sketch)
    regions = K.sketch_regions(plane, sk.curves())
    if not regions:
        return SketchResult(plane, sk, [], [], None, None, [])
    named = N.name_derived(K.compound(regions), out.names, fid)
    names = [named.name_of(r) for r in regions]
    carried = len(regions) == len(out.region_names) and all(
        n is not None and (want is None or n.startswith(f"{want};{N.OP_DERIVED};")) for n, want in
        zip(names, out.region_names))
    if out.names.get("face") and not carried:      # the rebuilt regions are not the published ones, in order
        raise K.KernelError(f"Sketch {out.id} of “{label}” could not be rebuilt as published")
    return SketchResult(plane, sk, regions, [region_signature(r) for r in regions], K.bbox(K.compound(regions)),
                        named, names)


def _connector_adjust(state, p, o, x, z):
    """Upstream's realign (`align_z`, `align_x`, #87), `flip`, `rotate` about Z and offset (`dx`, `dy`, `dz`
    along the frame's own axes) on a connector frame, as mate_connectors.build does them. With none set it only
    flips Z (keeping X), as the fork's connector always did."""
    import math
    from . import mate_connectors as MC
    o, x, z = np.asarray(o, float), np.asarray(x, float), np.asarray(z, float)
    if p.get("align_z"):
        nz = MC._unit(resolve_axis(state, p["align_z"])[1])
        if float(nz @ z) < 0:
            nz = -nz
        xs = x - nz * float(x @ nz)
        if np.linalg.norm(xs) < 1e-6:
            xs = z - nz * float(z @ nz)
        z, x = nz, MC._unit(xs)
    if p.get("align_x"):
        nx = np.asarray(resolve_axis(state, p["align_x"])[1], float)
        nx = nx - z * float(nx @ z)
        if np.linalg.norm(nx) < 1e-6:
            raise K.KernelError("The secondary axis can't lie along the main axis — pick something across it")
        nx = MC._unit(nx)
        x = -nx if float(nx @ x) < 0 else nx
    if p.get("flip"):
        z = -z
    ang = math.radians(float(p.get("rotate", 0) or 0))
    if abs(ang) > 1e-12:
        y = np.cross(z, x)
        x = x * math.cos(ang) + y * math.sin(ang)
    y = np.cross(z, x)
    o = o + x * float(p.get("dx", 0) or 0) + y * float(p.get("dy", 0) or 0) + z * float(p.get("dz", 0) or 0)
    return o, MC._unit(x), MC._unit(z)


def _run_mate_connector_on(state, f):
    """A Mate connector saved in upstream's form (`on` {kind, ref}, `point` = which candidate, flip / rotate /
    offset / realign; on nothing, the studio origin). Stored as the fork's record: the part is the one the
    picked face or edge is on (none for a vertex or the origin), the name the feature's or the candidate's."""
    from . import mate_connectors as MC
    p = f["params"]
    fr = MC.build(state, p)
    pid = None
    on = p.get("on") or {}
    if on.get("kind") in ("face", "edge"):
        pid = resolve(state, on["ref"], on["kind"])[0]
    owner = p.get("owner")
    if owner in state.parts:
        pid = owner
    rec = {"name": str(p.get("name") or f.get("name") or fr.get("name") or ""), "part": pid,
           "frame": {"o": [float(a) for a in fr["o"]], "z": [float(a) for a in fr["z"]],
                     "x": [float(a) for a in fr["x"]]}}
    if owner in state.sketches and owner not in state.parts:
        rec["sketch"] = owner
    state.connectors[f["id"]] = rec


def run_mate_connector(state, f):
    """A Mate connector on a face or edge of a part (or on the studio origin, owned by a part). It belongs to the
    picked element's part (for sketch geometry: the part whose face the sketch is on, else the sketch) unless `owner` names another part or sketch (Onshape's Owner part).
    The element is found by name (`resolve`); the frame comes from assembly.connector_frame (or snap_frame for a
    snap point) and X is rebuilt from the stored `x_ref` (I1.14), so an edit that changes which face edge is
    longest does not turn X round. `flip` reverses Z and keeps X. A missing element or owner part is an error."""
    if "on" in f["params"] and not f["params"].get("ref"):       # card 8: 'on' = upstream's form, 'ref' = the fork's
        return _run_mate_connector_on(state, f)
    return _run_mate_connector_ref(state, f)


def adopt_upstream_connector(params: dict) -> dict:
    """An upstream Mate connector's params (`on` {kind, ref}, `point`, flip / rotate / offset / realign) for this
    fork (migrate_upstream, card 8). run_mate_connector builds that form as it is: `point` (which candidate)
    and a vertex pick have no equal in the fork's `ref` form, so the upstream keys stay, `ref` is never added
    (it would send the feature to the fork's runner), and only the fork's own keys are filled in."""
    out = dict(params or {})
    out.setdefault("name", "")
    out.setdefault("owner", None)
    if "ref" in out and not out["ref"]:
        del out["ref"]
    return out


def _run_mate_connector_ref(state, f):
    """The fork's Mate connector (see run_mate_connector)."""
    from . import assembly as AS
    p = f["params"]
    ref = p.get("ref")
    if not ref:
        raise K.KernelError("Pick a face or edge, or the origin, for the mate connector")
    sketch_fid = None
    if ref.get("origin") and p.get("owner") not in state.parts and p.get("owner") in state.sketches:
        pid, sketch_fid = None, p["owner"]
        fr = {"o": np.zeros(3), "z": np.array([0.0, 0.0, 1.0]), "x": np.array([1.0, 0.0, 0.0])}
    elif ref.get("origin"):
        owner = p.get("owner")
        if owner not in state.parts:
            raise K.KernelError(f"Part {owner} is gone: the origin connector has no owner" if owner
                                else "Pick the part that owns the origin connector")
        pid, fr = owner, {"o": np.zeros(3), "z": np.array([0.0, 0.0, 1.0]), "x": np.array([1.0, 0.0, 0.0])}
    elif ref.get("sketch"):
        # on a sketch drawn on a part's face the connector is that part's, as on the face itself (Onshape's
        # connectors always have an owner part); on a sketch on a plane it is the sketch's
        pid, sketch_fid, fr = None, ref["sketch"], _sketch_connector_frame(state, ref)
        on = getattr(state.sketches.get(ref["sketch"]), "face_part", None)
        if on in state.parts:
            pid, sketch_fid = on, None
        if p.get("x_ref") is not None:
            fr = AS.apply_x_ref(fr, p["x_ref"])
    else:
        kind = p.get("kind", "face")
        pid, sub = resolve(state, ref, kind, f["id"])
        shape = state.parts[pid].shape
        subs = K.faces(shape) if kind == "face" else K.edges(shape)
        index = next(i for i, s in enumerate(subs) if s.IsSame(sub))
        if p.get("snap"):
            fr = AS.snap_frame(shape, kind, index, p["snap"], state.named(pid))
        else:
            fr = AS.connector_frame(shape, kind, index, p.get("click"))
        if p.get("x_ref") is not None:
            fr = AS.apply_x_ref(fr, p["x_ref"])
    owner = p.get("owner")
    if owner and not ref.get("origin"):      # Owner part: the frame stays on the picked element, the owner is chosen
        if owner in state.parts:
            pid, sketch_fid = owner, None
        elif owner in state.sketches:
            pid, sketch_fid = None, owner
        else:
            raise K.KernelError(f"Part {owner} is gone: the mate connector has no owner")
    z = AS.unit(fr["z"])
    x = AS.unit(np.asarray(fr["x"], float) - (np.asarray(fr["x"], float) @ z) * z)
    o, x, z = _connector_adjust(state, p, np.asarray(fr["o"], float), x, z)
    state.connectors[f["id"]] = {"name": str(p.get("name") or f.get("name") or ""), "part": pid,
                                 "frame": {"o": [float(a) for a in o], "z": [float(a) for a in z],
                                           "x": [float(a) for a in x]}}
    if sketch_fid is not None:
        state.connectors[f["id"]]["sketch"] = sketch_fid


def _sketch_connector_frame(state, ref):
    """The frame of the sketch geometry `ref` ({"sketch", "entity", "role", "etype", "sig"}, ADR 0011), in studio
    coordinates, from the solved sketch above this feature. A missing sketch or entity is a KernelError naming it."""
    from . import sketchref
    res = state.sketches.get(ref["sketch"])
    if res is None:
        raise K.KernelError(f"Sketch {ref['sketch']} is gone: the mate connector has nothing to sit on")
    sk = res.sketch.to_dict() if hasattr(res.sketch, "to_dict") else res.sketch
    sketchref.check(sk, ref)
    plane = {"origin": res.plane.origin, "xdir": res.plane.xdir, "normal": res.plane.normal}
    return sketchref.frame(plane, sk, ref["entity"], ref["role"])


def context_blobs(capture):
    """(key, {blob key: bytes}) for a capture from assembly.capture_context: one BREP blob and one names
    blob per neighbour, and the JSON blob `key` that lists them. The feature stores only `key`."""
    import hashlib
    from . import blobstore as B
    from .pyfeature import host
    blobs, listed = {}, []
    for n in capture["neighbours"]:
        rec = {"id": n["id"], "name": n["name"], "hash": n["hash"], "T": n["T"]}
        for field, data in (("brep", n["brep"]),
                            ("names", B.dump_json(host.names_json(types.SimpleNamespace(names=n["names"]))))):
            blobs[hashlib.sha256(data).hexdigest()] = data
            rec[field] = hashlib.sha256(data).hexdigest()
        listed.append(rec)
    top = B.dump_json({"assembly": capture["assembly"], "instance": capture["instance"],
                       "solved": capture["solved"], "neighbours": listed})
    key = hashlib.sha256(top).hexdigest()
    blobs[key] = top
    return key, blobs


def context_listing(get, key):
    """The parsed capture listing behind blob `key`; `get(key)` returns a blob's bytes or raises
    blobstore.BlobError. Raises ValueError when the listing is not the format `context_blobs` writes."""
    from . import blobstore as B
    top = B.load_json(get(key))
    if not isinstance(top, dict) or not isinstance(top.get("neighbours"), list):
        raise ValueError("capture listing has no neighbours")
    for n in top["neighbours"]:
        if not isinstance(n, dict) or not all(isinstance(n.get(k), str) for k in ("id", "name", "brep", "names")):
            raise ValueError("bad neighbour entry")
        T = np.asarray(n.get("T"), float)
        if T.shape != (4, 4) or not np.isfinite(T).all():
            raise ValueError("bad neighbour position")
    return top


def run_context(state, f):
    """Restore the neighbours of a stored capture (ADR 0004) as reference parts, each placed as captured
    relative to the edited instance, its element names carried with a CTX fragment. With params["ids"] ==
    "instance" a body's id is `<fid>/<Assembly instance id>` (e.g. "F7/I3"), so hidden flags, overrides and
    references stay on the same instance when Update context reorders the capture. Without the key it is
    `<fid>/<k>`, k the neighbour's position in the capture (Contexts made before I6.1). Reads only blobs
    (PartStudioDoc.compute hands in `get` as params["resolved"]) and never the Assembly or its source studios."""
    from . import blobstore as B
    from .pyfeature import host
    p, fid = f["params"], f["id"]
    get = p.get("resolved")
    if not p.get("capture") or get is None:
        raise K.KernelError("Context has no stored capture")
    by_instance = p.get("ids") is not None
    if by_instance and p["ids"] != "instance":
        raise K.KernelError(f"Context has an unknown ids setting {p['ids']!r}")
    try:
        top = context_listing(get, p["capture"])
        loaded = []
        for n in top["neighbours"]:
            shape = K.located(B.shape_from_brep(get(n["brep"])), np.asarray(n["T"], float))
            named = N.NamedShape(shape, {})
            host._load_names(get(n["names"]), named)
            loaded.append((n, shape, named))
    except Exception as e:      # BlobError, a malformed listing or names blob, or a parser failure
        raise K.KernelError(f"Context capture is missing or damaged ({e})") from e
    if by_instance:
        # an instance id becomes the middle of a part id: "/" or "." would break the "<fid>/<n>.<i>" parse
        iids = [n["id"] for n, _s, _n in loaded]
        if len(set(iids)) != len(iids) or not all(i and all(c.isalnum() or c == "_" for c in i) for i in iids):
            raise K.KernelError("Context capture is missing or damaged (bad or repeated instance ids)")
    for n, shape, named in loaded:
        part = state.new_part(shape, fid)       # numbering and colour as before, whatever the id
        pid = part.id
        if by_instance:
            del state.parts[pid]
            state.old_ids[f"{fid}/{n['id']}"] = state.old_ids.pop(pid)
            pid = f"{fid}/{n['id']}"
        state.parts[pid] = Part(pid, n["name"], shape, part.color, None, True)
        label = "".join(c for c in n["id"] if c.isalnum() or c == "_") + "_"
        state.set_named(pid, N.name_context(shape, named.names, fid, label))


# Param keys that name parts of this Part Studio by id (I6.2): a string under one of these keys is a part id, and so
# is each string in a list under one (a dict in such a list, a Split tool say, is walked like any other). A
# {"kind": "part", "id": ...} dict (an extrude's up_to) names one by "id". Every other string is left alone.
PART_ID_KEYS = ("part", "owner", "parts", "scope", "tools", "targets")
# Feature types whose params name no part of this studio: a Derived and a Variable Studio reference name ids of
# their source studio, a Context names an Assembly instance.
NO_PART_REFS = ("derived", "variable_studio_ref", "context")


def renamed_part_id(pid, ids):
    """`pid` under the map `ids` (old part id -> new one): a mapped id, or a piece `<old>.<i>[.<j>...]` a cut
    severed from one as `<new>.<i>...`. Any other value is returned unchanged."""
    if not isinstance(pid, str):
        return pid
    if pid in ids:
        return ids[pid]
    root, dot, tail = pid.partition(".")
    if dot and root in ids and all(t.isdigit() for t in tail.split(".")):
        return ids[root] + dot + tail
    return pid


def rename_part_refs(feature, ids):
    """A copy of `feature` whose params name each part of the map `ids` by its new id: every part id under a
    PART_ID_KEYS key, at any depth (a face or edge reference's "part", a sketch entity's Use source, a Boolean's
    tools and targets, a pattern's parts, a Split's tools, a mate connector's ref and owner, an extrude's scope and
    up-to part). The one walker Update context uses to convert a Context's positional body ids. `feature` is not
    changed; a feature of a NO_PART_REFS type comes back as it is."""
    def one(v):
        return renamed_part_id(v, ids) if isinstance(v, str) else walk(v)

    def walk(x):
        if isinstance(x, list):
            return [walk(v) for v in x]
        if not isinstance(x, dict):
            return x
        out = {}
        for k, v in x.items():
            if k in PART_ID_KEYS:
                out[k] = [one(i) for i in v] if isinstance(v, list) else one(v)
            elif k == "id" and x.get("kind") == "part":
                out[k] = renamed_part_id(v, ids)
            else:
                out[k] = walk(v)
        return out

    f = dict(feature)
    if f.get("type") not in NO_PART_REFS and isinstance(f.get("params"), dict):
        f["params"] = walk(f["params"])
    return f


def project_edge(plane, edge):
    """What a part edge looks like on a sketch plane, in sketch coordinates:

      ("circle", c, r)      a whole circle facing the plane
      ("arc", c, p1, p2)    part of one, counter-clockwise from p1 to p2
      ("line", a, b)        anything whose outline on the plane is straight (a straight edge, or a curve
                            seen edge-on, like the rim of a cylinder from the side)
      ("point", p)          an edge that points straight at the plane
      ("curve",)            an outline that is neither straight nor a circle: it cannot be used
      None                  an edge with no points

    The Use tool of the sketcher and `refresh_used_edges` both go through here, so a used edge is projected
    the same way when it is made and each time the sketch is rebuilt."""
    from .sketch_ops import _ccw_contains
    info = K.edge_info(edge)
    n = np.asarray(plane.normal, float)
    poly = np.asarray(K.discretize_edge(edge), float)
    uvs = np.array([plane.to_local(q) for q in poly]) if len(poly) else np.zeros((0, 2))
    if "r" in info and abs(abs(np.asarray(info["axis"]) @ n) - 1) < 1e-6:
        c = np.array(plane.to_local(info["center"]), float)
        if not (len(poly) > 1 and np.linalg.norm(poly[0] - poly[-1]) > 1e-6):
            return "circle", c, float(info["r"])
        p0, p1, mid = uvs[0], uvs[-1], uvs[len(uvs) // 2]
        if not _ccw_contains(c, p0, p1, mid):
            p0, p1 = p1, p0
        return "arc", c, p0, p1
    if len(uvs) < 2:
        return None
    ctr = uvs.mean(axis=0)
    _u, _sv, vt = np.linalg.svd(uvs - ctr)
    d = vt[0]
    off = np.abs((uvs - ctr) @ np.array([-d[1], d[0]]))
    size = max(float(np.ptp(uvs, axis=0).max()), 1e-9)
    if float(off.max()) > 1e-4 * max(size, 1.0) + 1e-7:
        return ("curve",)
    t = (uvs - ctr) @ d
    a, b = ctr + d * t.min(), ctr + d * t.max()
    if np.linalg.norm(b - a) < 1e-7:
        return "point", a
    return "line", a, b


_USED_POINTS = {"line": ("p1", "p2"), "circle": ("c",), "arc": ("c", "p1", "p2")}
_USED_TOL = 1e-9     # a used edge that moved less than this is left exactly as stored


def refresh_used_edges(state, plane, sk, lost=None) -> bool:
    """Project the part edges a sketch uses again, from the model in `state`. Returns True when any of them
    moved, and the caller then solves the sketch so the rest of it follows.

    The Use tool copies a part edge into the sketch as a line, circle or arc whose points are held by `fix`
    constraints (and a circle by a `radius`), and stores a reference to the edge on the entity under `src`.
    Here that reference is resolved and the fixed values are set from the edge as it is now. An entity
    without `src` (every used edge of an older file) stays the frozen copy it always was, and so does one
    whose points are no longer all fixed: the user has trimmed or freed it and it is theirs.

    A reference that no longer resolves, or an edge that now projects to a different kind of curve, is an
    error (ADR 0003: never a nearest match). With `lost` (a list) the entity id is appended to it instead
    and the entity is left where it is; the sketch editor uses that to open a sketch it can then repair."""
    fixes = {c["refs"][0]: c for c in sk.constraints if c["type"] == "fix" and c.get("refs")}
    moved = False

    def put(pid, uv):
        nonlocal moved
        uv = [float(uv[0]), float(uv[1])]
        if float(np.linalg.norm(np.asarray(sk.points[pid], float) - uv)) > _USED_TOL \
                or float(np.linalg.norm(np.asarray(fixes[pid]["value"], float) - uv)) > _USED_TOL:
            sk.points[pid] = uv
            fixes[pid]["value"] = list(uv)
            moved = True

    for eid, e in sk.entities.items():
        src = e.get("src")
        keys = _USED_POINTS.get(e["type"])
        if not src or keys is None or any(e[k] not in fixes for k in keys):
            continue
        try:
            try:
                _, edge = resolve(state, src, "edge")
            except K.KernelError as err:
                name = getattr(err, "element_name", None)
                new = K.KernelError(
                    f"A part edge used in this sketch is gone: a change earlier in the model removed or replaced "
                    f"it. Edit the sketch, delete the {e['type']} that was projected from it and use the edge "
                    f"again." + (f"\nElement: {name}" if name else ""))
                new.element_name = name
                raise new from None
            got = project_edge(plane, edge)
            kind = got[0] if got else None
            if kind != e["type"]:
                raise K.KernelError(
                    f"A part edge used in this sketch as a {e['type']} no longer looks like one from the sketch "
                    f"plane. Edit the sketch, delete the {e['type']} and use the edge again.")
        except K.KernelError:
            if lost is None:
                raise
            lost.append(eid)
            continue
        if kind == "circle":
            put(e["c"], got[1])
            if abs(float(e["r"]) - got[2]) > _USED_TOL:
                e["r"] = got[2]
                moved = True
            for c in sk.constraints:
                if c["type"] == "radius" and c.get("refs") and c["refs"][0] == eid \
                        and not isinstance(c.get("expr"), str) and abs(float(c.get("value", 0.0)) - got[2]) > _USED_TOL:
                    c["value"] = got[2]
                    moved = True
        elif kind == "arc":
            put(e["c"], got[1])
            put(e["p1"], got[2])
            put(e["p2"], got[3])
        else:
            # which end is which is not part of a projection: keep each stored end at the end nearer to it
            a, b = got[1], got[2]
            p, q = np.asarray(sk.points[e["p1"]], float), np.asarray(sk.points[e["p2"]], float)
            if np.linalg.norm(p - a) + np.linalg.norm(q - b) > np.linalg.norm(p - b) + np.linalg.norm(q - a):
                a, b = b, a
            put(e["p1"], a)
            put(e["p2"], b)
    return moved


def run_sketch(state, f):
    p = f["params"]
    on = {}
    plane = resolve_plane(state, p["plane"], on)
    sk = Sketch.from_dict(p["sketch"])
    # projected part edges go where their edges are now (#123)
    from .sketch_links import follow_links
    linked = follow_links(sk, state, plane)
    # dimensions driven by variables are re-evaluated and the sketch re-solved
    driven = [c for c in sk.constraints if isinstance(c.get("expr"), str)]
    from .expr import eval_text, text_problem
    for c in driven:
        why = text_problem(c["expr"], state.vars)
        if why:
            raise K.KernelError(f"Dimension '{c['expr']}': {why}")
        val = parse_number(c["expr"], angle=(c["type"] == "angle"), variables=state.vars)
        if val is None:
            bad = [n for n in var_names(c["expr"]) if n not in state.vars]
            raise K.KernelError(f"Unknown variable #{bad[0]}" if bad else f"Can't read '{c['expr']}'")
        c["value"] = val
    # part edges used in the sketch through the fork's Use tool (`src` on the entity) are projected again from the
    # model as it is now; upstream's projected edges (`src` on their fix constraints, #123) followed above
    used = refresh_used_edges(state, plane, sk)
    if (driven or linked or used) and not sk.solve():
        # a variable gave a dimension a value the sketch can't take (it would break its other constraints): say so,
        # rather than building regions from geometry that doesn't match its own dimensions. (A clash the sketch
        # already had, among dimensions no variable drives, is left as it was before.)
        failing = [c for c in driven if c["id"] in sk.status.get("bad", ())]
        if failing:
            dims = ", ".join(f"'{c['expr']}'" for c in failing[:3]) + (" …" if len(failing) > 3 else "")
            raise K.KernelError(f"The sketch can't be solved with these variable values — check dimension {dims}")
        if linked:
            raise K.KernelError("The sketch can't follow the part edges it projects — check its dimensions and "
                                "constraints")
    for e in sk.entities.values():             # text that comes from variables: "PN-" + #part
        if e["type"] == "text" and e.get("expr"):
            try:
                e["text"] = eval_text(e["expr"], state.vars)
            except ValueError as err:
                raise K.KernelError(f"Sketch text {e['expr']}: {err}")
            if not e["text"].strip():
                raise K.KernelError(f"Sketch text {e['expr']} is empty")
    sk.update_driven()                          # driven (reference) dimensions show the sizes as they are now (#131)
    state.sketches[f["id"]] = sketch_result(f["id"], plane, sk)
    state.sketches[f["id"]].face_part = on.get("part")


def sketch_result(fid, plane, sk) -> SketchResult:
    """The SketchResult of the solved sketch `sk` on `plane`: its region faces, their signatures (with the ids of
    the sketch curves each one's outside runs along, and twins noted: upstream's region matching) and names."""
    joins = []
    regions, history, edges = K.sketch_regions(plane, sk.curves(), with_history=True, joins=joins)
    bb = K.bbox(K.compound(regions)) if regions else None
    try:
        named = N.name_sketch(regions, history, edges, fid, joins)
        names = [named.name_of(r) for r in regions]
    except N.NamingError:
        named, names = None, [None] * len(regions)     # unnameable ids: references fall back to signatures
    outers = region_outers(sk, plane, regions)
    infos = _note_twins([region_signature(r, o) for r, o in zip(regions, outers)])
    return SketchResult(plane, sk, regions, infos, bb, named, names)


def _profiles(state, p, fid=None, labels=None):
    if p.get("creation", "solid") == "surface":      # a surface extrude takes sketch curves: one wire per chain
        return _curve_wires(state, p.get("curves", []), labels)
    profs = resolve_regions(state, p.get("regions", []), fid, split=True)
    for fr in p.get("faces", []):
        _, face = resolve(state, fr, "face")
        profs.append(face)
    return profs


def _thin_thicknesses(p):
    """(thickness 1, thickness 2) of a thin feature. Mid plane splits thickness 1 half each side; Flip wall swaps
    the two."""
    t1, t2 = float(p.get("thickness1", 1.0)), float(p.get("thickness2", 0.0))
    if p.get("mid_plane"):
        return t1 / 2, t1 / 2
    return (t2, t1) if p.get("flip_wall") else (t1, t2)


def _thin_profiles(state, p, fid=None):
    """The profile faces of a thin extrude or revolve, in place of `_profiles`: (faces, history, seeded names).

    Each sketch chain of `p["curves"]` (open or closed), the outer loop of each region of `p["regions"]` and
    the outer loop of each planar face of `p["faces"]` becomes one thin face in its own plane
    (K.thin_profile). `history` chains each wire's offset (the part's names reach the face's edges through
    it) ahead of the sweep's history; `seeded` are the NamedShapes of what no sketch region names: each
    sketch curve (named `<sketch fid>_<curve id>`) and the two end-cap edges of an open chain. Thickness 1 is
    on the right of the curve's direction of travel, outside a closed one (docs/reference/document-format.md)."""
    t1, t2 = _thin_thicknesses(p)
    wires, curve_labels, seen, by_sketch = [], [], set(), {}
    for r in p.get("curves", []):
        if r.get("kind") != "sketch_chain":
            raise K.KernelError("A thin feature needs sketch curves, not a model edge")
        key, pairs = _ref_edges(state, r)
        if key is not None and key not in seen:
            seen.add(key)
            by_sketch.setdefault(r["sketch"], []).extend(pairs)
    for sid, pairs in by_sketch.items():
        curve_labels += [(lab, e) for lab, e in pairs if lab]
        wires += [(state.sketches[sid].plane, w, True) for w in K.chain_wires([e for _, e in pairs])]
    faces = resolve_regions(state, p.get("regions", []), fid) + [resolve(state, fr, "face")[1]
                                                                   for fr in p.get("faces", [])]
    for face in faces:
        plane = K.planar_face_plane(face)
        if plane is None:
            raise K.KernelError("Profile face must be planar")
        wires.append((plane, K.BRepTools_OuterWire(face), False))
    out, hists, seeds, cap_labels = [], [], [], []
    for i, (plane, wire, _curve) in enumerate(wires):
        face, hist, caps = K.thin_profile(plane, wire, t1, t2)
        out.append(face)
        hists.append(hist)
        cap_labels += [(f"{fid}_thin{i}{'ab'[j]}", c) for j, c in enumerate(caps)]
    if fid:
        for names in (_curve_names(fid, [w for _, w, curve in wires if curve], curve_labels) if curve_labels else None,
                      _curve_names(fid, [c for _, c in cap_labels], cap_labels) if cap_labels else None):
            if names is not None:
                seeds.append(names)
    return out, K._chain(*hists), seeds


def _profile_names(state, p):
    """The NamedShapes the profile faces of `_profiles` are named in: each sketch whose regions are
    used (its edges name the side faces, its region names the end faces, § 4) and each part a profile
    face was picked from. Part ids are passed as such so the map is read when the step runs."""
    out = []
    for r in p.get("regions", []):
        sk = state.sketches.get(r["sketch"])
        if sk is not None and sk.named is not None and all(o is not sk.named for o in out):
            out.append(sk.named)
    out.extend(dict.fromkeys(fr["part"] for fr in p.get("faces", []) if fr.get("part") in state.parts))
    for r in p.get("curves", []) if p.get("creation") in ("surface", "thin") else []:
        sk = state.sketches.get(r.get("sketch"))
        if sk is not None and sk.named is not None and all(o is not sk.named for o in out):
            out.append(sk.named)
    return out


def _curve_normal(state, p):
    """The extrude direction of a surface extrude's curves: the normal of their sketch plane. The curves of
    several sketches must lie on parallel planes. A model edge has no plane, so it needs an explicit
    direction, which this card does not offer."""
    refs = p.get("curves", [])
    if any(r.get("kind") != "sketch_chain" for r in refs):
        raise K.KernelError("A surface extrude of a model edge needs a direction: pick sketch curves")
    normals = []
    for r in refs:
        sr = state.sketches.get(r["sketch"])
        if sr is None:
            raise K.KernelError("Missing sketch")
        normals.append(np.asarray(sr.plane.normal, float))
    if any(abs(float(np.dot(normals[0], m))) < 1 - 1e-6 for m in normals[1:]):
        raise K.KernelError("The curves are on sketches that are not parallel")
    return normals[0]


def _profile_normal(state, p, profs):
    if p.get("creation", "solid") == "surface":
        return _curve_normal(state, p)
    if p.get("regions"):
        return state.sketches[p["regions"][0]["sketch"]].plane.normal
    pl = K.planar_face_plane(profs[0], bool(p.get("faces")) and ref_outward(p["faces"][0]))
    if pl is None:
        raise K.KernelError("Profile face must be planar")
    return pl.normal


def signed_extent(value, flip=False):
    """Onshape-style signed distance: a negative value means the other way. Returns (abs value, flip)."""
    v = float(value)
    if v < 0:
        return -v, not flip
    return v, flip


UP_TO = ("up_to_face", "up_to_vertex", "up_to_part", "up_to_next")
UP_TO_LABELS = [("up_to_next", "Up to next"), ("up_to_face", "Up to face"), ("up_to_part", "Up to part"),
                ("up_to_vertex", "Up to vertex")]


def legacy_up_to(p):
    """Extrude params in the up-to shape of upstream 2.0. Before the 2.0 merge this fork saved an up-to end
    as end "upto" with the target in p["upto"] (a vertex reference, or a plane / planar-face reference); that
    becomes end "up_to_vertex" / "up_to_face" with p["up_to"] = {"kind", "ref"}. Other params are returned
    unchanged (the same dict). Used by the document migration and by run_extrude, so a feature dict built in
    the old shape still runs."""
    if p.get("end") != "upto":
        return p
    q = {k: v for k, v in p.items() if k != "upto"}
    ref = p.get("upto")
    if ref and ref.get("kind") == "vertex":
        q["end"], q["up_to"] = "up_to_vertex", {"kind": "vertex", "ref": ref}
    else:
        q["end"], q["up_to"] = "up_to_face", ({"kind": "plane", "ref": ref} if ref else {})
    return q


def _up_to_blind(state, p, profs, n):
    """The signed distance along the profile normal `n` when an up-to end is the same as a blind extrude:
    up to a vertex, or up to a plane or planar face parallel to the profile. None for every other target
    (a curved or slanted face, a part, the next part), which `_sweep_up_to` cuts to shape. The blind case
    is built by K.extrude with its history, so its faces get the names of a blind extrude, and the sign
    picks the direction: the target decides which way, not Flip."""
    end, target = p.get("end"), p.get("up_to") or {}
    kind = target.get("kind")
    curve_sketch = next((r.get("sketch") for r in p.get("curves") or [] if r.get("sketch") in state.sketches), None)
    if p.get("regions"):
        origin = state.sketches[p["regions"][0]["sketch"]].plane.origin
    elif K.faces(profs[0]):
        origin = K.planar_face_plane(profs[0]).origin
    elif curve_sketch is not None:                   # a surface's curve profile (a wire): its sketch plane
        origin = state.sketches[curve_sketch].plane.origin
    else:
        return None
    if end == "up_to_vertex" and kind == "vertex":
        q = resolve_point(state, target["ref"])
    elif end == "up_to_face" and kind in ("plane", "face"):
        if kind == "plane":
            pl = resolve_plane(state, target["ref"])
        else:
            pl = K.planar_face_plane(resolve(state, target["ref"], "face")[1])
        if pl is None or abs(float(np.dot(pl.normal, n))) < 1 - 1e-9:
            return None
        q = pl.origin
    else:
        return None
    dist = float(np.dot(np.asarray(q, float) - np.asarray(origin, float), n))
    offset = float(p.get("offset", 0.0) or 0.0)
    if abs(dist) < 1e-9:
        raise K.KernelError("Up to target is in the sketch plane: the distance is zero")
    if abs(dist) - offset <= 1e-9:
        raise K.KernelError("The offset is more than the distance to the target")
    return dist - offset if dist > 0 else dist + offset


def _drafted_tool(profs, direction, body, hist, angle, flip):  # hist: the extrude's, names the side faces
    """The extrude tool body with its side faces drafted, and the draft's history.

    Onshape's meaning: the sketch plane is the neutral plane and the extrude direction is the pull
    direction. A positive angle makes the far end smaller; `flip` makes it larger. The side faces are the
    ones the extrude history generates from the profile edges, so inner loops are drafted by the same
    call (a hole grows where the outside shrinks). The draft runs on the tool body, before the boolean."""
    from OCP.BRepAdaptor import BRepAdaptor_Surface
    from OCP.GeomAbs import GeomAbs_Plane, GeomAbs_Cylinder, GeomAbs_Cone
    angle = float(angle)
    if angle < 0:                                    # upstream's sign: a negative angle drafts the other way
        angle, flip = -angle, not flip
    if not 0 < angle < 90:
        raise K.KernelError("Draft angle must be more than 0 and less than 90 degrees")
    made = [g for pf in profs for e in K.edges(pf) for g in hist.Generated(e)]
    side = [f for f in K.faces(body) if any(f.IsSame(g) for g in made)]
    if not side:
        raise K.KernelError("Draft found no side faces to draft")
    for f in side:
        if BRepAdaptor_Surface(f).GetType() not in (GeomAbs_Plane, GeomAbs_Cylinder, GeomAbs_Cone):
            raise K.KernelError("Draft works on straight and circular profile edges")
    neutral = K.planar_face_plane(profs[0])
    if neutral is None:
        raise K.KernelError("Draft needs a flat profile")
    body, h2 = K.draft(body, side, np.asarray(direction, float), -angle if flip else angle, neutral,
                       with_history=True)
    return body, h2


def _named_after_draft(named, body, draft_hist):
    """`named` (the extrude's map of the undrafted tool body) carried one to one onto the drafted `body`.

    Chaining the draft's history into the extrude's would name every drafted face a modification of the
    extrude's (":M" and a new fragment), so turning draft on would rename the side faces and break what
    refers to them. The draft only reshapes the faces, so each keeps its name."""
    out = N.NamedShape(body, {})
    for letter in N.KINDS:
        for sub, name in named.named(letter):
            images = list(draft_hist.Modified(sub)) + list(draft_hist.Generated(sub))
            for img in images or [sub]:
                key = out.el.key(img)
                if key is not None:
                    out.names.setdefault(key, name)
    out.stamped_from = named.stamped_from
    return out


def _drafted_two_ways(state, fid, p, profs, direction, depth, depth2, symmetric, thin=(None, ())):
    """Draft with Symmetric, or with a second blind direction: (body, its element map).

    One prism across the sketch plane cannot be drafted in one call, since the plane is the neutral plane
    and the draft grows away from it. So each half is extruded from the plane (half the depth each when
    symmetric; the first depth along `direction` and the second against it otherwise), drafted away from
    the plane by I1.4's `_drafted_tool` with the one angle, named like a plain extrude (`_named_after_draft`)
    and the halves fused with their history. A side face is two faces here, one per half."""
    da, db = (depth / 2, depth / 2) if symmetric else (depth, depth2)
    if da <= 1e-9 or db <= 1e-9:
        raise K.KernelError("Draft with two directions needs both depths to be more than 0")
    sources = _profile_names(state, p) + list(thin[1])
    pieces = []
    for d, dist in ((np.asarray(direction, float), da), (-np.asarray(direction, float), db)):
        half, hist = K.extrude(profs, d, dist, with_history=True)
        named = name_feature(state, fid, sources, half, K._chain(thin[0], hist) if thin[0] is not None else hist,
                             "extrude")
        half, h2 = _drafted_tool(profs, d, half, hist, p.get("draft_angle", 5.0), p.get("draft_flip", False))
        pieces.append((half, _named_after_draft(named, half, h2)))
    body, fused = K.fuse_all([b for b, _ in pieces], with_history=True)
    return body, name_feature(state, fid, [n for _, n in pieces], body, fused, "fuse_all", stamp=False)


def _unit_tuple(v):
    v = np.asarray(v, float)
    return tuple(float(x) for x in v / (np.linalg.norm(v) or 1.0))
def extrude_way(state, p, n):
    """The way an Extrude goes before any flip: the profile's normal, or (Onshape's Direction, #77) along the
    edge / sketch line / axis picked, turned to the profile's side."""
    n = np.asarray(n, float) / np.linalg.norm(n)
    ref = p.get("direction") if p.get("own_direction") else None
    if not ref:
        return n
    _a, dv = resolve_axis(state, ref)
    dv = np.asarray(dv, float)
    dv = dv / np.linalg.norm(dv)
    if abs(float(dv @ n)) < 1e-6:
        raise K.KernelError("That direction lies in the sketch plane — pick an edge, axis, face or plane that "
                            "leaves it")
    return dv if float(dv @ n) > 0 else -dv


def extrude_start_shift(p, way):
    """How far the profiles move before extruding: Onshape's Starting offset (#77), along the way the extrusion
    goes (extrude_way: the profile's normal, or the Direction picked — so a slanted extrusion slides along its
    direction rather than lifting off it)."""
    if not p.get("start_offset"):
        return np.zeros(3)
    dist = float(p.get("start_dist", 0.0) or 0.0)
    way = np.asarray(way, float) / np.linalg.norm(way)
    return way * (-dist if p.get("start_flip") else dist)


def _fork_thin(p) -> bool:
    """A Thin body in the fork's form (Thickness 1 / Thickness 2 / Mid plane / Flip wall, `_thin_profiles`), not
    upstream's body_options form (thickness / thin_side / thickness2). The fork's dialog always writes thickness1."""
    return "thickness1" in p or "mid_plane" in p or "flip_wall" in p


def _fork_curves(p) -> bool:
    """A Surface body the fork's `_curve_wires` builds (sketch chains, whole or the curves listed in `only`, and
    model edges, named curve by curve); region outlines, region edges or picked regions need upstream's
    body_options, and so does a surface that carries upstream's own `surface_op` (this fork's surfaces say Add or
    New with `op`). A network of such curves is upstream's too, but only the geometry tells: `_surface_profiles`."""
    return "surface_op" not in p and not (p.get("regions") or p.get("faces")) and all(
        r.get("kind") in ("sketch_chain", "edge") for r in p.get("curves") or [])


def _surface_profiles(state, p, fid, curve_labels):
    """(profiles, fork-built?) of a Surface extrude / revolve / sweep. Curves in the fork's form are joined into
    one named wire per chain. Upstream's forms, and curves that branch or cross (a +, a T: a network, which is
    one surface per arm), are upstream's body_options profiles, without names."""
    from . import body_options as BO
    if _fork_curves(p):
        try:
            profs = _profiles(state, p, fid, curve_labels)
        except K.KernelError as exc:
            del curve_labels[:]
            try:
                return BO.profiles(state, p, []), False
            except K.KernelError:
                raise exc from None
        try:
            net = BO.split_network(BO.curve_wires(state, p)) if p.get("curves") else profs
        except Exception:
            net = profs
        if len(net) == len(profs):
            return profs, True
        del curve_labels[:]
        return BO.profiles(state, p, []), False
    faces = resolve_regions(state, p.get("regions", []), fid) + [resolve(state, fr, "face")[1]
                                                                 for fr in p.get("faces", [])]
    return BO.profiles(state, p, faces), False


def _sewn_sheets(body):
    """A surface body built by upstream's code, its sheets that meet edge to edge sewn into one (the two ends of
    a two-sided extrude, the runs of a chain), as upstream's body_options.apply does; sheets that meet three to
    an edge stay apart. The same body when there is nothing to sew."""
    from . import body_options as BO
    if K.solids(body) or len(K.bodies(body)) < 2:
        return body
    pieces = BO._surface_pieces(body)
    return body if len(pieces) >= len(K.bodies(body)) else K.compound(pieces)


def _draft_angles(p):
    """(first end's draft angle, second end's) in degrees, signed: positive narrows away from the sketch (Draft the
    other way negates both). A file without `draft2` (the fork's, I1.4) drafts a second end with the first angle."""
    if not p.get("draft"):
        return 0.0, 0.0
    sign = -1.0 if p.get("draft_flip") else 1.0
    a1 = sign * float(p.get("draft_angle", 5.0))
    if "draft2" not in p:
        return a1, a1
    return a1, (sign * float(p.get("draft_angle2", 0.0)) if p.get("draft2") else 0.0)


def _extrude_needs_ends(p, end, surface) -> bool:
    """Does an Extrude use one of upstream's per-end options (v2.3-3.4: start offset, a second end that is not a
    plain blind one, its own Opposite direction or draft angle, Direction with an up-to end, a draft through all)?
    Those are built by upstream's per-end runner; everything else by the fork's runner, which names every face
    from the kernel's history."""
    if p.get("start_offset") and abs(float(p.get("start_dist", 0.0) or 0.0)) > 1e-12:
        return True
    if p.get("own_direction") and p.get("direction") and end not in ("blind", "symmetric", "through"):
        return True
    second = bool(p.get("second")) and end not in ("symmetric", "through") and (end == "blind" or "end2" in p)
    if second:
        a1, a2 = _draft_angles(p)
        if end != "blind" or p.get("end2", "blind") != "blind" or p.get("flip2") or abs(a1 - a2) > 1e-12:
            return True
    return bool(p.get("draft")) and end == "through" and not surface


def run_extrude(state, f):
    """Extrude (card 4 of the upstream merge). The profiles come from the fork's Thin / Surface code or upstream's
    body_options (see `_fork_thin`, `_fork_curves`); the body from the fork's runner, or upstream's per-end runner
    for its extra options (`_extrude_needs_ends`). Either way a negative depth goes the other way, a blind cut that
    misses everything turns round (noted in `state.turned`, #143), and `state.extrude_dirs` records the way the first
    end went, so the drag arrow, the cut ghost and the result agree (#57)."""
    from . import body_options as BO
    p = legacy_up_to(f["params"])
    creation = BO.creation(p)
    thin = creation == "thin" and _fork_thin(p)      # the fork's thin face: every end, op and up-to works
    surface = creation == "surface"
    end = p.get("end", "blind")
    if surface:
        if p.get("op", "add") in ("remove", "intersect"):
            raise K.KernelError("Remove and Intersect are not available for surfaces")
        if end == "to_face":                         # (the up-to ends work on a surface since the v3.4 merge)
            raise K.KernelError("A surface extrude needs a Blind, Symmetric, Through all or Up to end")
        if p.get("draft"):
            raise K.KernelError("Draft is not available for a surface extrude")
    curve_labels = []
    thin_hist, thin_seeds = None, []
    forked = False                                   # a surface the fork's curve code built
    if thin:
        profs, thin_hist, thin_seeds = _thin_profiles(state, p, f["id"])
    elif surface:
        profs, forked = _surface_profiles(state, p, f["id"], curve_labels)
    elif creation in ("surface", "thin"):           # upstream's body options (thin_side, outlines, networks)
        faces = resolve_regions(state, p.get("regions", []), f["id"]) + [resolve(state, fr, "face")[1]
                                                                         for fr in p.get("faces", [])]
        profs = BO.profiles(state, p, faces)
    else:
        profs = _profiles(state, p, f["id"], curve_labels)
    if not profs:
        raise K.KernelError("Select sketch curves to extrude" if surface or thin
                            else "Select sketch regions or a planar face")
    if creation == "thin" and not thin or surface and not forked:
        n = BO.profile_normal(state, p, profs)
    else:
        n = _profile_normal(state, p, profs)
    n = np.asarray(n, float)
    way = extrude_way(state, p, n)                   # the normal, or the Direction picked (#77)
    op = _body_op(p, surface, forked)
    depth, flip = signed_extent(p.get("depth", 10), p.get("flip", False))
    cutting = op in ("remove", "intersect")
    from_sketch = bool(p.get("regions") or (thin and p.get("curves")))
    if cutting and not from_sketch:
        # cutting from a face goes into the part by default
        flip = not flip
    sources = _profile_names(state, p) + thin_seeds
    if _extrude_needs_ends(p, end, surface):
        body, used = _extrude_ends(state, f["id"], p, profs, n, way, depth, flip, end, cutting, from_sketch)
        if surface:
            body = _sewn_sheets(body)
        state.extrude_dirs[f["id"]] = _unit_tuple(used)
        named = name_feature(state, f["id"], sources, body, None, "extrude")
        apply_body(state, body, op, f["id"], p.get("scope"), named)
        return
    symmetric = end == "symmetric"

    drafted = {}     # set by make() when the tool body was drafted: the undrafted body and the draft's history
    #                  (the two-halves path stores its finished `named` map instead)
    if p.get("draft") and end not in ("blind", "symmetric"):
        raise K.KernelError("Draft works with Blind and Symmetric ends")

    def make(direction):
        if end == "to_face":     # up to a planar face (any part, a Context body included), measured along `direction`
            _, tf = resolve(state, p["to"], "face")
            pl, fp = K.planar_face_plane(profs[0]), K.planar_face_plane(tf)
            if pl is None or fp is None:
                raise K.KernelError("Up to face needs a planar face")
            cos = float(np.dot(direction, fp.normal))
            dist = float(np.dot(fp.origin - pl.origin, fp.normal)) / cos if abs(cos) > 1e-9 else -1.0
            if dist <= 1e-9:
                raise K.KernelError("The face is not ahead of the profile")
            return K.extrude(profs, direction, dist, with_history=True)
        if end == "through":
            lo, hi = np.full(3, 1e18), np.full(3, -1e18)
            for part in state.parts.values():
                a, b = K.bbox(part.shape)
                lo, hi = np.minimum(lo, a), np.maximum(hi, b)
            dd = float(np.linalg.norm(hi - lo)) * 2 + 10 if state.parts else depth
            both = p.get("both", False) or (cutting and from_sketch)
            return K.extrude(profs, direction, dd, depth2=dd if both else 0.0, with_history=True)
        depth2 = float(p.get("depth2", 0)) if p.get("second", False) and not symmetric else 0.0
        if depth + depth2 <= 0 and depth2:
            raise K.KernelError("The second depth cancels the first")
        drafted.clear()
        if p.get("draft") and (symmetric or depth2):
            body, named = _drafted_two_ways(state, f["id"], p, profs, direction, depth, depth2, symmetric,
                                            (thin_hist, thin_seeds))
            drafted.update(named=named)
            return body, None
        body, hist = K.extrude(profs, direction, depth, symmetric=symmetric, depth2=depth2, with_history=True)
        if p.get("draft") and not symmetric and not depth2:
            undrafted = body
            body, h2 = _drafted_tool(profs, direction, body, hist, p.get("draft_angle", 5.0),
                                     p.get("draft_flip", False))
            drafted.update(undrafted=undrafted, history=h2)
        return body, hist

    d = -way if flip else way
    if end in UP_TO:
        dist = _up_to_blind(state, p, profs, n)
        if dist is not None:
            state.extrude_dirs[f["id"]] = _unit_tuple(n if dist > 0 else -n)
            body, hist = K.extrude(profs, n if dist > 0 else -n, abs(dist), with_history=True)
            seeded = _curve_names(f["id"], profs, curve_labels) if surface and curve_labels else None
            named = name_feature(state, f["id"], sources + ([seeded] if seeded else []), body,
                                 K._chain(thin_hist, hist) if thin else hist, "extrude")
            apply_body(state, body, op, f["id"], p.get("scope"), named)
            return
        state.extrude_dirs[f["id"]] = _unit_tuple(d)
        body, named = _named_up_to(state, f["id"], p, profs, "extrude", d, (thin_hist, thin_seeds))
        apply_body(state, body, op, f["id"], p.get("scope"), named)
        return
    body, hist = make(d)
    used = d
    if cutting and end == "blind" and not p.get("second") and state.parts:
        # like Onshape, a cut that misses everything is tried in the other direction
        targets = [state.parts[i] for i in (p.get("scope") or state.parts) if i in state.parts]
        if not any(K.intersects(t.shape, body) for t in targets):
            first = dict(drafted)
            alt, alt_hist = make(-d)
            if any(K.intersects(t.shape, alt) for t in targets):
                body, hist, used = alt, alt_hist, -d
                state.turned.add(f["id"])
            else:
                drafted.clear()
                drafted.update(first)
    state.extrude_dirs[f["id"]] = _unit_tuple(used)
    if "named" in drafted:
        named = drafted["named"]
    else:
        seeded = _curve_names(f["id"], profs, curve_labels) if surface and curve_labels else None
        named = name_feature(state, f["id"], sources + ([seeded] if seeded else []),
                             drafted.get("undrafted", body), K._chain(thin_hist, hist) if thin else hist,
                             "extrude")
        if drafted:
            named = _named_after_draft(named, body, drafted["history"])
    if surface and not forked:
        sewn = _sewn_sheets(body)
        if sewn is not body:                         # (sewing made new faces: the history's names are not theirs)
            body, named = sewn, name_feature(state, f["id"], sources, sewn, None, "extrude")
    apply_body(state, body, op, f["id"], p.get("scope"), named)


def _extrude_ends(state, fid, p, profs, n, way, depth, flip, end, cutting, from_sketch):
    """Upstream's per-end Extrude runner (v3.4 run_extrude): a starting offset, the second end's own end type,
    Opposite direction and draft, a Direction with an up-to end, a draft through all. The body is built from
    composite operations without one kernel history, so its faces get no history names (`name_feature` with no
    history): picks on them are matched by signature. Returns (body, the way the first end went)."""
    from . import body_options as BO
    shift = extrude_start_shift(p, way)
    if np.linalg.norm(shift) > 1e-12:
        profs = [K.translate(fc, shift) for fc in profs]

    def origin():
        return _profile_origin(state, p, profs) + (shift if p.get("regions") else 0.0)
    symmetric = end == "symmetric"
    # (files from before per-end options only had a Blind second end, and only after a Blind first end)
    second = bool(p.get("second")) and end not in ("symmetric", "through") and (end == "blind" or "end2" in p)
    end2 = p.get("end2", "blind") if second else None
    # the second end's own Opposite direction: it goes out the same way as the first end, and the extrusion is
    # what lies between the two ends (like a starting offset)
    same_side = second and bool(p.get("flip2")) and end2 not in ("symmetric", "through")
    a1, a2 = _draft_angles(p)
    a1 = a1 if end not in UP_TO else 0.0
    a2 = a2 if end2 not in UP_TO else 0.0
    through_both = end == "through" and (p.get("both", False) or (cutting and from_sketch))

    def through_len():
        lo, hi = np.full(3, 1e18), np.full(3, -1e18)
        for part in state.parts.values():
            a, b = K.bbox(part.shape)
            lo, hi = np.minimum(lo, a), np.maximum(hi, b)
        return float(np.linalg.norm(hi - lo)) * 2 + 10 if state.parts else depth

    def one_side(direction, end_type, length, up_to, offset, angle):
        """One end of the extrusion, from the sketch outwards: blind, through all or up to something — the
        same code for the first and the second end."""
        if end_type in UP_TO:
            q = dict(p, end=end_type, up_to=up_to, offset=offset)
            body = K.swept_together(profs, lambda prof: _sweep_up_to(state, q, prof, "extrude", direction)[0])
        else:
            body = K.extrude(profs, direction, through_len() if end_type == "through" else length)
        if angle:
            body = BO.taper(body, origin(), n, direction, angle)
        return body

    mirror_end = second and end2 == "symmetric"

    def mirror_plane():
        nn = np.asarray(n, float) / np.linalg.norm(n)
        x = np.cross(nn, [0, 0, 1] if abs(nn[2]) < 0.9 else [1, 0, 0])
        return K.Plane(origin(), x / np.linalg.norm(x), nn)

    def make(direction):
        if mirror_end:
            # second end "Symmetric": whatever the first end is (up to a vertex, a draft…), the other side is its
            # mirror image over the sketch plane — like extruding one way then Mirror → Add
            body = one_side(direction, end, depth, p.get("up_to"), p.get("offset", 0.0), a1)
            return K.combine([body, K.mirror(body, mirror_plane())])
        side1 = ("blind" if symmetric else end, depth / 2 if symmetric else depth, p.get("up_to"),
                 p.get("offset", 0.0), a1)
        if symmetric:
            side2 = ("blind", depth / 2, None, 0.0, a1)
        elif through_both:
            side2 = ("through", 0.0, None, 0.0, a1)
        elif second:
            side2 = (end2, float(p.get("depth2", 0)), p.get("up_to2"), p.get("offset2", 0.0), a2)
        else:
            side2 = None
        if same_side:
            # both start at the sketch and go the same way, so the one that goes further holds the other
            solid = all(f.ShapeType() == 4 for f in profs)
            size = (lambda b: K.volume(b)) if solid else (lambda b: K.mass_props(b)["area"])
            near, far = sorted((one_side(direction, *side1), one_side(direction, *side2)), key=size)
            if size(far) - size(near) <= 1e-9 * max(size(far), 1.0):
                raise K.KernelError("Both ends are in the same place — the second end has to stop short of the "
                                    "first (or turn its arrow round)")
            body = K.cut(far, near)
            if body is None or (all(f.ShapeType() == 4 for f in profs) and K.volume(body) <= 1e-9):
                raise K.KernelError("Nothing is left between the two ends")
            return body
        plain = not (a1 or a2) and end not in UP_TO and (side2 is None or side2[0] in ("blind", "through"))
        if plain:
            # one prism from end to end (as files made before per-end options always did)
            if end == "through":
                dd = through_len()
                return K.extrude(profs, direction, dd, depth2=dd if through_both else 0.0)
            depth2 = float(p.get("depth2", 0)) if second else 0.0
            return K.extrude(profs, direction, depth, symmetric=symmetric, depth2=depth2)
        body = one_side(direction, *side1)
        start = crossing_start(direction)
        if start is not None:
            # the second end's vertex is on the first end's side (Onshape's trick: both ends up to the same
            # vertex, the second stopping short by X → a slab X thick ending at the vertex): the extrusion
            # starts out there instead of at the sketch
            if start > 0:
                body = K.cut(body, K.extrude(profs, direction, start))
            elif start < 0:
                body = K.combine([body, K.extrude(profs, -direction, -start)])
            if body is None or (all(f.ShapeType() == 4 for f in profs) and K.volume(body) <= 1e-9):
                raise K.KernelError("The second end is past the first end — make it stop short by less")
            return body
        if side2 is not None:
            body = K.combine([body, one_side(-direction, *side2)])
        return body

    def crossing_start(direction):
        """Where the extrusion starts (along `direction`, from the sketch) when the second end is up to a vertex
        that lies on the first end's side; None when it doesn't (the usual case)."""
        if same_side or not (second and end2 == "up_to_vertex" and (p.get("up_to2") or {}).get("kind") == "vertex"):
            return None
        q = resolve_point(state, p["up_to2"]["ref"])
        dn = np.asarray(direction, float) / np.linalg.norm(direction)
        reach = float((q - origin()) @ dn)      # how far along the first end's way
        if reach <= 1e-9:
            return None
        return reach - float(p.get("offset2", 0.0) or 0.0)    # stopping short: back towards the sketch

    d = -way if flip else way
    body, used = make(d), d
    if cutting and end == "blind" and not second and state.parts:
        # like Onshape, a cut that misses everything is tried in the other direction
        targets = [state.parts[i] for i in (p.get("scope") or state.parts) if i in state.parts]
        if not any(K.intersects(t.shape, body) for t in targets):
            alt = make(-d)
            if any(K.intersects(t.shape, alt) for t in targets):
                body, used = alt, -d
                state.turned.add(fid)
    return body, used


def _profile_origin(state, p, profs):
    """A point on the plane the profiles lie in (where an extrusion starts)."""
    if p.get("regions"):
        return np.asarray(state.sketches[p["regions"][0]["sketch"]].plane.origin, float)
    lo, hi = K.bbox(K.compound(profs))
    return (lo + hi) / 2



def _model_size(state, extra=()):
    lo, hi = np.full(3, 1e18), np.full(3, -1e18)
    for shp in [pt.shape for pt in state.parts.values()] + list(extra):
        a, b = K.bbox(shp)
        lo, hi = np.minimum(lo, a), np.maximum(hi, b)
    return float(np.linalg.norm(hi - lo)) if np.all(hi >= lo) else 100.0


def _named_up_to(state, fid, p, profs, kind, how, thin=(None, ())):
    """The up-to sweep of every profile, fused, and its element map: (body, NamedShape).

    Each profile's piece is named from the profile's map through the sweep-and-trim history, as a blind
    extrude is (op `extrude` / `revolve`); its end cap on the target takes the role `end` under the
    profile face's name, so it keeps its name when the target moves. Several pieces are then fused and
    named from their maps, as `apply_body` names a fuse."""
    sources = _profile_names(state, p) + list(thin[1])
    pieces = []
    for prof in profs:
        body, hist, ends = _sweep_up_to(state, p, prof, kind, how)
        if thin[0] is not None:
            hist = K._chain(thin[0], hist)
        pieces.append((body, name_feature(state, fid, sources, body, hist, kind,
                                          roles=[(e, prof, "end") for e in ends])))
    if len(pieces) == 1:
        return pieces[0]
    body, hist = K.fuse_all([b for b, _ in pieces], with_history=True)
    return body, name_feature(state, fid, [n for _, n in pieces], body, hist, "fuse_all", stamp=False)


def up_to_side(state, ftype, p, which=1) -> int:
    """Which way an Extrude / Revolve "Up to …" end has to go to reach its target: +1 the way it points without
    Opposite direction, -1 the other way, 0 if that can't be told (or either way works). which=2: the extrude's
    second end (its +1 is still the first end's way, as the second end always runs opposite the first). Used by
    the dialog to turn the arrow towards the face / vertex / part picked, as Onshape does."""
    from . import body_options as BO
    end = p.get("end") if which == 1 else p.get("end2")
    target = (p.get("up_to") if which == 1 else p.get("up_to2")) or {}
    if end not in UP_TO:
        return 0
    try:
        profs = BO.profiles(state, p, _profiles(state, p))
        if not profs:
            return 0
        solid_profs = [f for f in profs if f.ShapeType() == 4]

        def target_point():
            if end == "up_to_vertex" and target.get("kind") == "vertex":
                return resolve_point(state, target["ref"])
            if end == "up_to_face" and target.get("kind") == "face":
                return np.asarray(K.face_info(resolve(state, target["ref"], "face")[1])["c"], float)
            if end == "up_to_part" and target.get("kind") == "part" and target.get("id") in state.parts:
                lo, hi = K.bbox(state.parts[target["id"]].shape)
                return (np.asarray(lo, float) + np.asarray(hi, float)) / 2
            return None
        if ftype == "revolve":
            if end == "up_to_next" or not solid_profs:
                return 0
            a, d = resolve_axis(state, p.get("axis", {}))
            q = target_point()
            if q is None and end == "up_to_face" and target.get("kind") == "plane":
                return 0
            if q is None:
                return 0
            ang = K.angle_about(K.interior_point(solid_profs[0]), q, a, d)
            if ang < 1e-6 or abs(ang - 180) < 1e-6:
                return 0
            return 1 if ang < 180 else -1
        n0 = np.asarray(BO.profile_normal(state, p, profs), float)
        n = extrude_way(state, p, n0)
        cutting = p.get("op", "add") in ("remove", "intersect")
        if cutting and not p.get("regions"):
            n = -n                                         # (as run_extrude: cuts from a face go into the part)
        o = _profile_origin(state, p, profs) + extrude_start_shift(p, extrude_way(state, p, n0))
        if end == "up_to_face" and target.get("kind") == "plane":
            pl = resolve_plane(state, target["ref"])
            pn = np.asarray(pl.normal, float)
            den = float(n @ pn)
            if abs(den) < 1e-6:
                return 0
            t = float((np.asarray(pl.origin, float) - o) @ pn) / den
        elif end in ("up_to_face", "up_to_vertex"):
            q = target_point()
            if q is None:
                return 0
            t = float((q - o) @ n)
        else:                                              # up to next / up to a part: which way meets it
            if not solid_profs:
                return 0
            pid = target.get("id") if end == "up_to_part" and target.get("kind") == "part" else None
            if end == "up_to_part" and pid not in state.parts:
                return 0
            parts = [state.parts[pid]] if pid else list(state.parts.values())
            size = _model_size(state, solid_profs) * 2 + 10
            start = K.interior_point(solid_profs[0])
            eps = max(size * 1e-6, 1e-5)

            def meets(direction):
                sweep = K.extrude(solid_profs, direction, size)
                for pt in parts:
                    # building onto a part from its own face: that part isn't "the next one" that way
                    if not cutting and K._point_in(pt.shape, start + direction * eps):
                        continue
                    if K.intersects(pt.shape, sweep):
                        return True
                return False
            fwd, back = meets(n), meets(-n)
            return 0 if fwd == back else (1 if fwd else -1)
        if abs(t) < 1e-7:
            return 0
        return 1 if t > 0 else -1
    except (K.KernelError, KeyError, IndexError, ValueError, TypeError):
        return 0


def _first_point(wire):
    from . import body_options as BO
    return BO._ends(wire)[0]


def _sweep_up_to(state, p, face, kind, how):
    """One profile swept (extrude: along direction `how`; revolve: about axis `how` = (point, dir)) until it
    meets what p["up_to"] names: the next part in the way, a face (or plane), a part, or a vertex.

    Returns (body, history from `face`, end cap faces): the faces that lie on the target, which the
    history does not reach. Up to a vertex is a plain sweep, so it has no such faces."""
    end = p.get("end")
    target = p.get("up_to") or {}
    offset = float(p.get("offset", 0.0) or 0.0)
    sheet = face.ShapeType() != 4             # a curve (wire) making a surface, not a face making a solid
    start = _first_point(face) if sheet else K.interior_point(face)     # a point on the profile
    size = _model_size(state, [face]) * 2 + 10

    if kind == "extrude":
        d = np.asarray(how, float) / np.linalg.norm(how)

        def sweep_long():
            return K.extrude([face], d, size, with_history=True)

        def far_end():
            return K.translate(face, d * size)
        seed = start + d * max(size * 1e-5, 1e-4)
    else:
        ap, ad = np.asarray(how[0], float), np.asarray(how[1], float)

        def sweep_long():
            return K.revolve([face], ap, ad, 359.0, with_history=True)

        def far_end():
            return K.rotate(face, ap, ad, 359.0)
        step = 0.05 if np.linalg.norm(np.cross(start - ap, ad)) > 1e-9 else 0.0
        seed = K.rotate_point(start, ap, ad, step)

    if end == "up_to_vertex":
        if target.get("kind") != "vertex":
            raise K.KernelError("Pick the vertex to go up to")
        q = resolve_point(state, target["ref"])
        if kind == "extrude":
            depth = float((q - start) @ d) - offset
            if depth <= 1e-9:
                raise K.KernelError("That vertex is behind the profile — click the direction arrow to flip it")
            return (*K.extrude([face], d, depth, with_history=True), [])
        ang = K.angle_about(start, q, ap, ad)
        if ang <= 1e-6:
            raise K.KernelError("That vertex is behind the profile — click the direction arrow to flip it")
        return (*K.revolve([face], ap, ad, ang, with_history=True), [])

    if end == "up_to_face":
        if target.get("kind") == "face":
            _pid, tf = resolve(state, target["ref"], "face")
            tool = K.termination_face(tf, offset, start)
        elif target.get("kind") == "plane":
            tool = K.termination_plane(resolve_plane(state, target["ref"]), offset, start)
        else:
            raise K.KernelError("Pick the face or plane to go up to")
    elif end == "up_to_part":
        pid = target.get("id") if target.get("kind") == "part" else None
        if pid not in state.parts:
            raise K.KernelError("Pick the part to go up to")
        tool = state.parts[pid].shape
    else:                                                   # up to next: whatever part is in the way first
        if not state.parts:
            raise K.KernelError("There are no parts for it to reach")
        tool = K.compound([pt.shape for pt in state.parts.values()])
    long_body, hist = sweep_long()
    if sheet:                       # a curve making a surface (upstream): no history through the trim
        body, hist, ends = K.keep_sheet_from(long_body, tool, face), None, []
    else:
        body, hist, ends = K.keep_piece_from(long_body, tool, seed, hist)
    if K.reaches_end(body, far_end()):                      # it went round what should stop it (#179)
        raise K.KernelError("What it goes up to covers only part of the profile, so it can't stop there — use a "
                            "smaller profile, or another end type such as Up to face")
    if kind == "extrude" and end in ("up_to_part", "up_to_next") and abs(offset) > 1e-12:
        # stop short by: the extrusion less its last `offset` along the way it goes (#77). The trim has no history
        # to name from, so the piece's faces are named by the lower/upper passes only.
        if offset < 0:
            raise K.KernelError("Up to part / next can only stop short (a positive offset)")
        short = K.common(body, K.translate(body, -d * offset))
        if short is None or (not sheet and K.volume(short) <= 1e-9):
            raise K.KernelError("Stopping that short leaves nothing — use a smaller offset")
        body, hist, ends = short, None, []
    return body, hist, ends


def _surface_creation(p, what, ends_msg):
    """True for a surface feature (`creation` "surface"); False for a solid or thin one, and raises for the
    options a surface does not take: Remove and Intersect, and the ends `ends_msg` names."""
    creation = p.get("creation", "solid")
    if creation == "thin":
        return False                              # a thin extrude, revolve or sweep is the solid path on a thin face
    if creation != "surface":
        return False
    if p.get("op", "add") in ("remove", "intersect"):
        raise K.KernelError("Remove and Intersect are not available for surfaces")
    if ends_msg and p.get("end") == "to_face":       # (the up-to ends work on a surface since the v3.4 merge)
        raise K.KernelError(ends_msg)
    return True


def _body_op(p, surface, forked=None) -> str:
    """The boolean a body feature's result goes in with. An upstream-style surface (body_options) has its own
    `surface_op` (New unless Add is picked); the fork's surfaces and every solid use `op`. `forked`: whether the
    fork's curve code built the surface (`_surface_profiles`), when the caller knows."""
    if surface and not (_fork_curves(p) if forked is None else forked):
        return "add" if p.get("surface_op") == "add" else "new"
    return p.get("op", "add")


def _body_profiles(state, p, fid, curve_labels):
    """(profile faces or wires, thin history, thin seeds) of an Extrude / Revolve: the fork's Thin (`_fork_thin`)
    and Surface (`_fork_curves`) code where the params are in its form, upstream's body_options otherwise."""
    from . import body_options as BO
    creation = BO.creation(p)
    if creation == "thin" and _fork_thin(p):
        return _thin_profiles(state, p, fid)
    if creation == "surface":
        return _surface_profiles(state, p, fid, curve_labels)[0], None, []
    if creation == "solid":
        return _profiles(state, p, fid, curve_labels), None, []
    faces = resolve_regions(state, p.get("regions", []), fid) + [resolve(state, fr, "face")[1]
                                                                 for fr in p.get("faces", [])]
    return BO.profiles(state, p, faces), None, []


def run_revolve(state, f):
    from . import body_options as BO
    p = f["params"]
    surface = _surface_creation(p, "revolve", "A surface revolve needs a Full, One direction or Symmetric end")
    curve_labels = []
    thin = p.get("creation") == "thin" and _fork_thin(p)
    profs, thin_hist, thin_seeds = _body_profiles(state, p, f["id"], curve_labels)
    if not profs:
        raise K.KernelError("Select sketch curves to revolve" if surface
                            else "Select sketch curves or regions to revolve" if p.get("creation") == "thin"
                            else "Select sketch regions or a planar face")
    op = _body_op(p, surface)
    a, d = resolve_axis(state, p.get("axis", {}))
    for r in (p.get("curves", []) if surface else []):          # a model edge has no sketch plane to check
        sr = state.sketches.get(r.get("sketch"))
        if sr is not None and abs(float(np.asarray(sr.plane.normal, float) @ d)) > 1 - 1e-9:
            raise K.KernelError("The axis must not be perpendicular to the sketch plane")
    for prof in ([] if surface else profs):
        pl = K.planar_face_plane(prof)
        if pl is not None and abs(float(pl.normal @ d)) > 1 - 1e-9:
            raise K.KernelError("The axis must not be perpendicular to the sketch plane")
    end = p.get("end", "full")
    angle, flip = signed_extent(360.0 if end == "full" else p.get("angle", 180), p.get("flip", False))
    if flip:
        d = -d
    if end in UP_TO:
        if p.get("mirror_end"):
            # symmetric (upstream): the same revolve mirrored over the sketch plane (the plane of the profile and
            # axis). Built from a mirror and a combine, so no history names its faces.
            body = K.swept_together(profs, lambda prof: _sweep_up_to(state, p, prof, "revolve", (a, d))[0])
            nn = BO.profile_normal(state, p, profs)
            nn = np.asarray(nn, float) / np.linalg.norm(nn)
            x = np.cross(nn, [0, 0, 1] if abs(nn[2]) < 0.9 else [1, 0, 0])
            pl = K.Plane(_profile_origin(state, p, profs), x / np.linalg.norm(x), nn)
            body = K.combine([body, K.mirror(body, pl)])
            named = name_feature(state, f["id"], _profile_names(state, p) + thin_seeds, body, None, "revolve")
        else:
            body, named = _named_up_to(state, f["id"], p, profs, "revolve", (a, d), (thin_hist, thin_seeds))
        apply_body(state, body, op, f["id"], p.get("scope"), named)
        return
    back = 0.0
    if end == "two":                                   # two directions (upstream): angle one way, angle2 the other
        back = float(p.get("angle2", 90))
        if angle + back > 360 + 1e-9:
            raise K.KernelError("The two angles add up to more than 360°")
        angle += back
    body, hist = K.revolve(profs, a, d, angle, symmetric=(end == "symmetric"), back=back, with_history=True)
    seeded = _curve_names(f["id"], profs, curve_labels) if surface and curve_labels else None
    named = name_feature(state, f["id"], _profile_names(state, p) + ([seeded] if seeded else []) + thin_seeds,
                         body, K._chain(thin_hist, hist) if thin else hist, "revolve")
    apply_body(state, body, op, f["id"], p.get("scope"), named)


def _group_by_part(state, refs, kind, lost=None):
    """{part id: [faces / edges]} the references name. With `lost` (a list), a reference that can't be found any
    more is noted there (its index) and left out, rather than failing the feature (#111); a `_Lost` list also
    keeps each one's error (the lost-element error of a named reference, ADR 0003)."""
    groups = {}
    for i, r in enumerate(refs):
        try:
            pieces = resolve_pieces(state, r, kind)
        except K.KernelError as exc:
            if lost is None:
                raise
            lost.append(i)
            if isinstance(lost, _Lost):
                lost.errors.append(exc)
            continue
        for pid, sub in pieces:
            _need_solid_part(state, pid)
            got = groups.setdefault(pid, [])
            if not any(sub.IsSame(x) for x in got):
                got.append(sub)
    return groups


class _Lost(list):
    """The indices of the picks `_group_by_part` could not find, with the error each one raised (`errors`)."""

    def __init__(self):
        super().__init__()
        self.errors = []


def _note_lost(state, f, lost, total, what="edges"):
    """A fillet or chamfer that left out picks it can't find any more (#111): it still rounds the rest, and says so
    (orange in the feature list); with none of them left it fails. The failure also says which named element was
    lost, as the lost-element error does (ADR 0003): its text follows, and its `element_name` is on the error."""
    if not lost:
        return
    if len(lost) >= total:
        named = next((e for e in getattr(lost, "errors", ()) if getattr(e, "element_name", None)), None)
        err = K.KernelError(f"None of the {what} picked can be found any more (the part has changed) — edit it and "
                            f"pick them again" + (f"\n{named}" if named is not None else ""))
        if named is not None:
            err.element_name = named.element_name
        raise err
    state.warnings[f["id"]] = (f"{len(lost)} of the {total} {what} picked can't be found any more (the part has "
                               f"changed), so they were left out — edit it to pick them again or take them out")


def _drop_smooth(state, f, groups, what="round"):
    """Smooth joins picked — where an earlier round meets a flat face — have no corner to round or chamfer, and
    OpenCascade quietly does nothing with them (#150 case 9): leave them out and say so; with only those picked,
    it's an error that says what to do instead."""
    total = sum(len(es) for es in groups.values())
    dropped = 0
    for pid in list(groups):
        es = groups[pid]
        flags = K.smooth_edges(state.parts[pid].shape, es)
        keep = [e for e, sm in zip(es, flags) if not sm]
        dropped += len(es) - len(keep)
        if keep:
            groups[pid] = keep
        else:
            del groups[pid]
    if dropped and not groups:
        raise K.KernelError(f"Those edges are smooth joins (where a round meets a flat face), so there is no corner "
                            f"to {what} — to make an earlier round bigger, edit that fillet instead")
    if dropped:
        msg = (f"{dropped} of the {total} edges picked are smooth joins (where a round meets a flat face), so there "
               f"was no corner to {what} there — they were left out")
        old = state.warnings.get(f["id"])
        state.warnings[f["id"]] = f"{old}; {msg}" if old else msg
    return groups


def _need_solid_part(state, pid):
    """Raise when part `pid` is a surface body: features that need a solid do not run on one."""
    part = state.parts.get(pid)
    if part is not None and K.is_surface(part.shape):
        raise K.KernelError(f"{part.name} is a surface - this needs a solid part up front")


def _attach_failure_refs(err, state, pid, part):
    """Put the failing edges and vertices of a fillet error on it as references (`err.refs`), for the window
    to highlight. A diagnostics problem here must not hide the real error."""
    try:
        named = state.named(pid)
        refs = [make_ref(pid, e, "edge", part.shape, named) for e in getattr(err, "failed_edges", None) or []]
        refs += [make_vertex_ref(pid, v, part.shape, named) for v in getattr(err, "failed_vertices", None) or []]
        if refs:
            err.refs = refs
    except Exception:
        pass


def _name_full_round(state, fid, pid, res, full_round):
    """The names of a full round (`kernel._fillet_full_round`), or None to name it from its own history.

    A full round is named as the ordinary fillet names its result at a radius just below, so a reference a later
    feature holds survives the radius crossing half the face's width in either direction. `full_round` is what
    `kernel._full_round_twin` returns: the ordinary fillet a hair smaller (the twin) and, for each element of
    `res`, the twin's element at the same place. The twin is named like any fillet and each name is copied
    across. Where the strip between the rounds closed up, two twin elements answer for one element of `res`
    and the name that sorts first is used; the strip itself and its two end edges have no element in `res`.
    None when there is no twin, or when the copy would leave an element unnamed or give two the same name."""
    if not full_round:
        return None
    twin_shape, twin_hist = full_round["twin"]
    twin = name_feature(state, fid, [pid], twin_shape, twin_hist, "fillet")
    named = N.NamedShape(res, {})
    used = set()
    for sub, candidates in full_round["match"]:
        key = named.el.key(sub)
        names = sorted(n for n in (twin.name_of(c) for c in candidates) if n)
        if key is None or not names or names[0] in used:
            return None
        used.add(names[0])
        named.names[key] = names[0]
    if named.unnamed():
        return None
    named.stamped_from = (fid, None)
    return named


def run_fillet(state, f):
    p = f["params"]
    lost = _Lost()
    groups = _group_by_part(state, p.get("edges", []), "edge", lost)
    _note_lost(state, f, lost, len(p.get("edges", [])))
    if not groups:
        raise K.KernelError("Select edges to fillet")
    variable = p.get("fillet_type") == "variable"
    if p.get("fillet_type") not in (None, "constant", "variable"):
        raise K.KernelError(f"Unknown fillet type '{p.get('fillet_type')}'")
    vradii = []
    if variable:                    # [(position, radius)]: a radius may be an expression, like chamfer's distance2
        for i, item in enumerate(p.get("vertex_radii") or []):
            r = item.get("radius")
            if isinstance(r, str):
                val = parse_number(r, variables=state.vars)
                if val is None:
                    bad = [n for n in var_names(r) if n not in state.vars]
                    raise K.KernelError(f"Unknown variable #{bad[0]}" if bad else f"Can't read '{r}'")
                r = val
            try:
                pos = resolve_point(state, item["vertex"])
            except K.KernelError as exc:
                c = item["vertex"].get("c")
                where = f" at ({c[0]:.3f}, {c[1]:.3f}, {c[2]:.3f})" if c else ""
                err = K.KernelError(f"Fillet vertex {i + 1}{where}: {exc}")
                err.element_name = getattr(exc, "element_name", None)
                raise err from exc
            vradii.append((pos, float(r)))
    groups = _drop_smooth(state, f, groups)
    for pid, es in groups.items():
        part = state.parts[pid]
        r = float(p.get("radius", 1))
        r2 = float(p.get("radius2", 1)) if p.get("variable") else None      # upstream: radius r -> r2 along the edge
        propagate = p.get("tangent", True) is not False
        info = {}
        try:
            es, warns = K.fillet_prechecks(part.shape, es)      # a seam or smooth edge is left out, with a warning
            for w in warns:
                import logging
                logging.getLogger(__name__).warning("fillet %s: %s", f["id"], w)
            if variable:                                         # the fork's radius by vertex
                res, hist = K.fillet_variable(part.shape, es, r, vradii, with_history=True)
                state.blends.pop(pid, None)
            elif not propagate:
                res, hist = K.fillet(part.shape, es, r, r2, propagate=False, with_history=True, info=info)
                state.blends.pop(pid, None)
            else:
                try:
                    res, hist = K.fillet(part.shape, es, r, r2, with_history=True, info=info)
                    state.blends[pid] = {"base": part.shape, "specs": [(e, r, r2) for e in es], "result": res}
                except K.BlendStuck:
                    raise
                except K.KernelError as err:
                    # redone together with the part's last fillet (upstream): no single history to name from
                    res, hist = _fillet_into_corner(state, pid, es, r, r2), None
                    if res is None:
                        raise err
        except K.KernelError as err:
            _attach_failure_refs(err, state, pid, part)
            raise
        # (the volume alone can stay the same: inside corners add just what outside ones take away, #179)
        if math.isclose(K.volume(res), K.volume(part.shape), rel_tol=1e-9, abs_tol=1e-9) and math.isclose(
                K.mass_props(res)["area"], K.mass_props(part.shape)["area"], rel_tol=1e-9, abs_tol=1e-9):
            raise K.KernelError("The fillet didn't change the part — pick sharp edges to round")   # (#150)
        named = _name_full_round(state, f["id"], pid, res, info.get("full_round"))
        if named is None:
            named = name_feature(state, f["id"], [pid], res, hist, "fillet")
        state.parts[pid] = Part(pid, part.name, res, part.color)
        state.set_named(pid, named)


def _fillet_into_corner(state, pid, es, r, r2):
    """A fillet OpenCascade can't add on its own — typically an edge running into a corner an earlier fillet
    rounded, with a radius as big as that fillet's or bigger (Onshape's kernel lets it overflow into the round).
    If the part's last change was a fillet, do both together on the part as it was before it: rounded in one go,
    OpenCascade blends the corner. Fillet 1 and Fillet 2 stay separate features. None if that doesn't apply."""
    rec = state.blends.get(pid)
    part = state.parts[pid]
    if rec is None or not rec["result"].IsSame(part.shape):
        return None                         # something else has changed the part since that fillet
    mapped = K.edges_on(rec["base"], es)
    if mapped is None:
        return None                         # an edge the earlier fillet made: there's nothing to redo it on
    specs = rec["specs"] + [(e, r, r2) for e in mapped]
    out = K.fillet_specs(rec["base"], specs)
    if out is None:
        return None
    state.blends[pid] = {"base": rec["base"], "specs": specs, "result": out}
    return out


def _chamfer_faces(state, pid, edges, flip):
    """For each edge, the adjacent face the first chamfer distance is measured on: the face whose element
    name sorts first (second when `flip`), so a rebuild keeps the same side. Without a name map the
    face centres decide."""
    part = state.parts[pid]
    nm = state.named(pid)
    out = []
    for e in edges:
        fs = K.edge_faces(part.shape, e)
        if len(fs) < 2:
            raise K.KernelError("A chamfer with two distances or an angle needs an edge between two faces; "
                                "this edge has only one (a seam or an open edge)")
        def key(fc):
            name = nm.name_of(fc) if nm is not None else None
            return (0, name, ()) if name else (1, "", tuple(round(float(x), 6) for x in K.face_info(fc)["c"]))
        fs = sorted(fs, key=key)[:2]
        out.append(fs[1] if flip else fs[0])
    return out


def run_chamfer(state, f):
    p = f["params"]
    lost = _Lost()
    groups = _group_by_part(state, p.get("edges", []), "edge", lost)
    _note_lost(state, f, lost, len(p.get("edges", [])))
    if groups:
        groups = _drop_smooth(state, f, groups, "chamfer")
    if not groups:
        raise K.KernelError("Select edges to chamfer")
    # the fork saves the type as `chamfer_type`, upstream as `type`: both are read
    kind = (p.get("chamfer_type") if "chamfer_type" in p else p.get("type")) or "equal"
    for pid, es in groups.items():
        part = state.parts[pid]
        tp = p.get("tangent")                     # None: a chamfer from before the option (see K.chamfer)
        tp = None if tp is None else bool(tp)
        if "chamfer_type" in p and kind != "equal":
            # the fork's form: the measured face is chosen by element name (_chamfer_faces), so a rebuild keeps it
            second = float(p.get("distance2", 1)) if kind == "two" else float(p.get("angle", 45))
            res, hist = K.chamfer(part.shape, es, float(p.get("distance", 1)), propagate=tp, with_history=True,
                                  kind=kind, second=second, faces=_chamfer_faces(state, pid, es, bool(p.get("flip"))))
        else:
            # upstream's form: `type`, with Flip picking which face is measured from
            res, hist = K.chamfer(part.shape, es, float(p.get("distance", 1)), kind, float(p.get("distance2", 1)),
                                  float(p.get("angle", 45)), bool(p.get("flip")), tp, with_history=True)
        named = name_feature(state, f["id"], [pid], res, hist, "chamfer")
        state.parts[pid] = Part(pid, part.name, res, part.color)
        state.set_named(pid, named)


def run_shell(state, f):
    p = f["params"]
    groups = _group_by_part(state, p.get("faces", []), "face")
    if not groups:
        raise K.KernelError("Select faces to remove")
    for pid, fs in groups.items():
        part = state.parts[pid]
        res, hist = K.shell(part.shape, fs, float(p.get("thickness", 1)), p.get("outward", False),
                            with_history=True)
        named = name_feature(state, f["id"], [pid], res, hist, "shell")
        state.parts[pid] = Part(pid, part.name, res, part.color)
        state.set_named(pid, named)


def run_delete_face(state, f):
    p = f["params"]
    groups = _group_by_part(state, p.get("faces", []), "face")
    if not groups:
        raise K.KernelError("Select faces to delete")
    for pid, fs in groups.items():
        part = state.parts[pid]
        res, hist = K.delete_faces(part.shape, fs, p.get("mode", "heal"), with_history=True)
        named = name_feature(state, f["id"], [pid], res, hist, "delete_face", stamp=False)
        state.parts[pid] = Part(pid, part.name, res, part.color)
        state.set_named(pid, named)


def run_move_face(state, f):
    p = f["params"]
    refs = p.get("faces", [])
    if not refs:
        raise K.KernelError("Select flat faces to move")
    dist = float(p.get("distance", 1)) * (-1 if p.get("flip") else 1)
    for r in refs:                     # one at a time: each move changes the part the next face is found in
        pid, face = resolve(state, r, "face")
        part = state.parts[pid]
        res, hist, tool, tool_hist = K.move_face(part.shape, face, dist, with_history=True)
        named = None
        if tool is not None:     # the extruded face names the tool, the tool and the part name the result
            tool_named = name_feature(state, f["id"], [pid], tool, tool_hist, "extrude")
            named = name_feature(state, f["id"], [pid, tool_named], res, hist, "fuse" if dist > 0 else "cut",
                                 stamp=False)
        elif state.named(pid) is not None:
            named = state.named(pid)
        state.parts[pid] = Part(pid, part.name, res, part.color)
        state.set_named(pid, named)


def run_offset_surface(state, f):
    p = f["params"]
    refs = p.get("faces", [])
    if not refs:
        raise K.KernelError("Select faces to offset")
    dist = float(p.get("distance", 1)) * (-1 if p.get("flip") else 1)
    for r in refs:                     # each face becomes its own new surface body
        pid, face = resolve(state, r, "face")
        res, hist = K.offset_surface(face, dist, with_history=True)
        named = name_feature(state, f["id"], [pid], res, hist, "offset_surface")
        state.set_named(state.new_part(res, f["id"]).id, named)


def run_thicken(state, f):
    """Thicken surface parts and picked faces into solids. Connected faces make one solid; the surface parts
    used are deleted unless keep_tools (a face picked from a solid is never deleted)."""
    p = f["params"]
    fid = f["id"]
    units, used = [], []         # (shape, source part id) per input; surface parts that were used
    for pid in p.get("parts", []):
        part = state.parts.get(pid)
        if part is None or not K.is_surface(part.shape):
            raise K.KernelError("Thicken needs surface parts here: pick a surface part, or a face")
        units.append((part.shape, pid))
        used.append(pid)
    from_solid = False
    for r in p.get("faces", []):
        pid, face = resolve(state, r, "face")
        units.append((face, pid))
        if K.is_surface(state.parts[pid].shape):
            if pid not in used:
                used.append(pid)
        else:
            from_solid = True
    if not units:
        raise K.KernelError("Select a surface or a face to thicken")
    op = p.get("op") or ("add" if from_solid else "new")
    t1 = float(p.get("thickness1", 2.0))
    t2 = 0.0 if p.get("mid_plane") else float(p.get("thickness2", 0.0))
    if p.get("mid_plane"):
        t1 = t2 = t1 / 2
    if p.get("flip"):
        t1, t2 = -t1, -t2
    if len(units) == 1:
        groups = [([units[0][0]], [units[0][1]])]
    else:                         # sewing keeps no element names: the group's result is named from its parts
        sewn = K.as_surface([u[0] for u in units])
        groups = [([sh], list(dict.fromkeys(u[1] for u in units))) for sh in sewn]
    for shapes, pids in groups:
        solid, hist = K.thicken(shapes[0], t1, t2, with_history=True)
        named = name_feature(state, fid, pids, solid, hist, "thicken")
        apply_body(state, solid, op, fid, p.get("scope"), named)
    if not p.get("keep_tools"):
        for pid in used:          # as run_delete_part does, once per part
            state.parts.pop(pid, None)
            state.names.pop(pid, None)
            state.sheet.pop(pid, None)


def run_enclose(state, f):
    """Enclose: a solid for every volume the entities surround. Entities are `{kind: part | face | plane, ref}`:
    a part (a surface part, or a solid acting as a wall), a face, or a plane (cut to the size of the other
    entities). The surface parts used are deleted unless keep_tools; a solid part is never deleted."""
    p = f["params"]
    fid = f["id"]
    shapes, pids, used, planes = [], [], [], []
    for e in p.get("entities", []):
        kind, ref = e.get("kind"), e.get("ref")
        if kind == "part":
            part = state.parts.get(ref)
            if part is None:
                raise K.KernelError("Missing part reference")
            shapes.append(part.shape)
            pids.append(ref)
            if K.is_surface(part.shape) and ref not in used:
                used.append(ref)
        elif kind == "face":
            pid, face = resolve(state, ref, "face")
            shapes.append(face)
            if pid not in pids:
                pids.append(pid)
            if K.is_surface(state.parts[pid].shape) and pid not in used:
                used.append(pid)
        elif kind == "plane":
            planes.append(resolve_plane(state, ref))
        else:
            raise K.KernelError("Enclose entities are parts, faces or planes")
    if not shapes:
        raise K.KernelError("Select the surfaces that surround a volume")
    if planes:                    # a plane is cut to the size of the other entities, with room to overhang
        lo, hi = np.full(3, 1e18), np.full(3, -1e18)
        for s in shapes:
            a, b = K.bbox(s)
            lo, hi = np.minimum(lo, a), np.maximum(hi, b)
        around, size = (lo + hi) / 2, max(float(np.linalg.norm(hi - lo)), 1.0)
        shapes = shapes + [K.plane_face(pl, around, size) for pl in planes]
    op = p.get("op") or "new"
    solids, hist = K.enclose(shapes, with_history=True)
    for solid in solids:
        named = name_feature(state, fid, pids, solid, hist, "enclose")
        apply_body(state, solid, op, fid, p.get("scope"), named)
    if not p.get("keep_tools"):
        for pid in used:          # as run_delete_part does, once per part
            state.parts.pop(pid, None)
            state.names.pop(pid, None)
            state.sheet.pop(pid, None)


def _fill_support(state, ref_faces, pid, edge):
    """The face a Tangency fill edge leaves tangent to: the first of the picked `faces` that holds the edge, else
    the picked one, else (no pick) the largest face of the edge's own part that holds it. None for a sketch curve."""
    picked = [resolve(state, r, "face")[1] for r in ref_faces or []]
    if picked:
        for face in picked:
            if any(edge.IsSame(e) for e in K.edges(face)):
                return face
        return picked[0]
    if pid is None:
        return None
    around = [K._as_face(x) for x in K.edge_faces(state.parts[pid].shape, edge)]
    return max(around, key=lambda x: K.face_info(x)["area"]) if around else None


def run_fill(state, f):
    """Fill: a face across a closed boundary. `edges` is a list of `{ref, continuity: position | tangency, faces}`
    (`ref` a model edge or a sketch curve; a sketch curve has no support face and counts as Position), `guides` are
    vertex references the face passes through. New makes a surface part. Add sews the face to the surface parts in
    scope it connects to, at 1e-4 (the plate's edge is near the input edge, not on it); when they close a volume the
    result is a solid part."""
    p = f["params"]
    fid = f["id"]
    edges, supports, seen = [], [], set()
    for item in p.get("edges") or []:
        ref = item.get("ref") or {}
        cont = item.get("continuity") or "position"
        if cont not in ("position", "tangency"):
            raise K.KernelError(f"Unknown continuity '{cont}'")
        if ref.get("kind") == "edge":
            pid, e = resolve(state, ref["edge"], "edge")
            pairs = [(pid, e)]
            key = ("edge", json.dumps(ref["edge"], sort_keys=True, default=str))
        else:
            key, es = _ref_edges(state, ref)
            pairs = [(None, e) for _, e in es]
        if key is None:
            raise K.KernelError("Fill edges are model edges or sketch curves")
        if key in seen:
            continue
        seen.add(key)
        for pid, e in pairs:
            edges.append(e)
            supports.append(_fill_support(state, item.get("faces"), pid, e) if cont == "tangency" else None)
    if not edges:
        raise K.KernelError("Select the edges of the boundary")
    points = [resolve_point(state, g) for g in p.get("guides") or []]
    face, hist = K.fill(edges, supports, points, with_history=True)
    named = _tool_names(state, fid, face, "fill")
    op = p.get("op") or "new"
    if op not in ("new", "add"):
        raise K.KernelError("Fill makes a new surface or adds to the surfaces in scope")
    if op == "new":
        apply_body(state, face, "new", fid, p.get("scope"), named)
        return
    scope = p.get("scope")
    pool = [q for i, q in state.parts.items() if (not scope or i in scope) and not q.reference
            and K.is_surface(q.shape)]
    group, grew = [], True
    while grew:                   # the surface parts the face reaches, one shared edge after another
        grew = False
        for q in list(pool):
            if len(K.as_surface([x.shape for x in group] + [face, q.shape], 1e-4)) < len(
                    K.as_surface([x.shape for x in group] + [face], 1e-4)) + 1:
                group.append(q)
                pool.remove(q)
                grew = True
    shapes = [q.shape for q in group] + [face]
    closed = K.sew_closed(shapes, 1e-4)
    if closed:                    # the surfaces and the face surround a volume: a solid part, as Onshape does
        for q in group:
            state.parts.pop(q.id, None)
            state.names.pop(q.id, None)
            state.sheet.pop(q.id, None)
        for s in closed:
            state.set_named(state.new_part(s, fid).id, _tool_names(state, fid, s, "fill"))
        return
    merged = K.as_surface(shapes, 1e-4)
    if not group:
        apply_body(state, face, "new", fid, scope, named)
        return
    keep = group[0]
    for q in group[1:]:
        state.parts.pop(q.id, None)
        state.names.pop(q.id, None)
    shape = merged[0] if len(merged) == 1 else K.compound(merged)
    state.parts[keep.id] = Part(keep.id, keep.name, shape, keep.color)
    state.set_named(keep.id, None)


def run_delete_part(state, f):
    ids = _selected_parts(state, f["params"])
    for i in ids:
        state.parts.pop(i, None)
        state.names.pop(i, None)
        state.sheet.pop(i, None)


def run_plane(state, f):
    state.planes[f["id"]] = build_plane(state, f["params"])


def run_axis(state, f):
    state.axes[f["id"]] = build_axis(state, f["params"])


def _selected_parts(state, p):
    # (a part id, or upstream's ["part", id] pair as its Delete part and Rib save them)
    picked = [i[1] if isinstance(i, (list, tuple)) and len(i) == 2 else i for i in p.get("parts", [])]
    ids = [i for i in picked if isinstance(i, str) and i in state.parts]
    if not ids:
        raise K.KernelError("Select parts")
    return ids


# --------------------------------------------------------------------------- feature patterns
def _feature_changes(state, fid, fids):
    """What each feature did to the model, part by part:
    [(part id, material added, its names, material removed, its names)].
    Used to repeat features (a hole, a boss, a pocket) in a pattern or mirror. The names of each piece
    come from the part's maps before and after the feature, through the history of the cut that
    isolates the piece, so its faces keep the names the feature gave them."""
    out = []
    for fi in fids:
        h = state.history.get(fi)
        if h is None:
            raise K.KernelError("Pick features that come before this one (and aren't suppressed)")
        before, after = h
        for pid, part in after.parts.items():
            old = before.parts.get(pid)
            now = after.named(pid)
            if old is None:
                out.append((pid, part.shape, now, None, None))
                continue
            if old.shape is part.shape:
                continue
            was = before.named(pid)
            add, ha = K.cut(part.shape, old.shape, with_history=True)
            rem, hr = K.cut(old.shape, part.shape, with_history=True)
            tiny = 1e-9 * max(K.volume(old.shape), 1.0)
            has_add, has_rem = K.volume(add) > tiny, K.volume(rem) > tiny
            out.append((pid,
                        add if has_add else None,
                        name_feature(state, fid, [now, was], add, ha, "cut", stamp=False) if has_add else None,
                        rem if has_rem else None,
                        name_feature(state, fid, [was, now], rem, hr, "cut", stamp=False) if has_rem else None))
    if not out:
        raise K.KernelError("Those features don't change any part, so there's nothing to repeat")
    return out


def _repeat_features(state, f, copies, op):
    """Apply what the chosen features did again at each copy. `copies` is [(k, move)]: k is the copy's
    index (an int, a pair for a grid, or None for the single copy of a mirror), move(shape) is
    (moved shape, its history). Each copy of a piece is named from the piece's map under the tag
    `<feature id>_<k>` (`_pattern_instance_name`), as a whole-part pattern's copies are, so the faces
    of copy 3 keep their names when the count changes.

    One feature after another in the order they were made, whatever order they were picked in, so a boss
    standing in a pocket isn't cut away by the pocket's copy (upstream #179)."""
    made = {fid: i for i, fid in enumerate(state.history)}
    fids = sorted(f["params"].get("features", []), key=lambda fid: made.get(fid, -1))
    changes = _feature_changes(state, f["id"], fids)
    shapes = {}                    # part id -> (shape, element map) so far
    for pid, add, add_n, rem, rem_n in changes:
        if pid not in state.parts:            # the feature made a part that has since gone: new parts
            if add is not None:
                for k, move in copies:
                    for sol in K.bodies(move(add)[0]):
                        state.new_part(sol, f["id"], surface=K.is_surface(sol))
            continue
        # through the named boolean helpers, so the part keeps its element names (as apply_body does)
        shape, named = shapes.get(pid, (state.parts[pid].shape, state.named(pid)))
        for piece, piece_n, how, boolean in ((add, add_n, "fuse", K.fuse), (rem, rem_n, "cut", K.cut)):
            if piece is None:
                continue
            pieces = []
            for k, move in copies:
                c, h = move(piece)
                pieces.append((c, _pattern_instance_name(state, f["id"], piece_n, c, h, op, k)))
            tool, h = K.fuse_all([c for c, _ in pieces], with_history=True)
            tool_n = name_feature(state, f["id"], [n for _, n in pieces], tool, h, "fuse_all", stamp=False)
            shape, h = boolean(shape, tool, with_history=True)
            named = name_feature(state, f["id"], [named, tool_n], shape, h, how, stamp=False)
        shapes[pid] = (shape, named)
    for pid, (shape, named) in shapes.items():
        set_part_shape(state, state.parts[pid], shape, named)


def _features_mode(p):
    return p.get("type") == "features"


def face_feature_bodies(state, refs):
    """For 'pattern / mirror faces': the material the picked faces make — a boss, rib or pocket — found by healing
    those faces away (as Delete face does) and comparing. {part id: (added material, removed material)}."""
    out = {}
    for pid, fs in _group_by_part(state, refs, "face").items():
        part = state.parts[pid]
        healed = K.delete_faces(part.shape, fs, "heal")
        added = K.cut(part.shape, healed)
        removed = K.cut(healed, part.shape)
        add_s, rem_s = K.solids(added), K.solids(removed)
        if not add_s and not rem_s:
            raise K.KernelError("Those faces don't make a boss or pocket that can be repeated — pick all the "
                                "faces of one (e.g. a boss's side and top)")
        out[pid] = (K.compound(add_s) if add_s else None, K.compound(rem_s) if rem_s else None)
    if not out:
        raise K.KernelError("Select the faces to repeat")
    return out


def repeat_faces(state, p, moves):
    """Copy the material made by the picked faces with each of `moves` (shape -> moved shape), into its part."""
    for pid, (added, removed) in face_feature_bodies(state, p.get("faces", [])).items():
        part = state.parts[pid]
        shape = part.shape
        for mv in moves:
            if added is not None:
                shape = K.fuse(shape, mv(added))
        for mv in moves:
            if removed is not None:
                shape = K.cut(shape, mv(removed))
        set_part_shape(state, part, shape)


def _faces_mode(p):
    return p.get("type") == "faces"


def _carry_frames(state, made):
    """Copies of frame segments (a mirror, a pattern) are frame segments too, so the cut list counts them.
    made: [(the part copied, its copy's shape, the move that made it)]."""
    if state.frames:
        from . import frames as FR
        FR.carry_copies(state, made)


def run_mirror(state, f):
    p = f["params"]
    if _features_mode(p):
        plane = resolve_plane(state, p["plane"])
        _repeat_features(state, f, [(None, lambda s_: K.mirror(s_, plane, with_history=True))], "mirror")
        return
    if _faces_mode(p):
        plane = resolve_plane(state, p["plane"])
        repeat_faces(state, p, [lambda s_: K.mirror(s_, plane)])
        return
    ids = _selected_parts(state, p)
    plane = resolve_plane(state, p["plane"])
    bodies, named = [], []
    for i in ids:
        body, h = K.mirror(state.parts[i].shape, plane, with_history=True)
        named.append(name_feature(state, f["id"], [i], body, h, "mirror"))
        bodies.append(body)
    body = K.compound(bodies)
    op = p.get("op", "add")
    apply_body(state, body, op, f["id"], p.get("scope") or (ids if op == "add" else None), named)
    _carry_frames(state, [(i, b, lambda s_: K.mirror(s_, plane)) for i, b in zip(ids, bodies)])


def _pattern_instance_name(state, fid, pid, copy, history, op, k):
    """The names of instance k (1-based; 0 is the source) of a pattern. The instance index goes in
    the tag ("F5_2"), so it is part of every name of that copy and a change of count leaves the
    other instances' names alone. FreeCAD's `;:C<n>` disambiguator (spec section 7) is not an index
    to read back; this keeps the same one-name-per-instance effect with an index that is stable.
    k may be a pair (k1, k2) for a two-direction grid: the tag is then "F5_1_2". A single index
    keeps the tag exactly as before. k None (a mirror's one copy) keeps the feature's own tag."""
    if k is None:
        return name_feature(state, fid, [pid], copy, history, op)
    tag = "_".join(str(i) for i in k) if isinstance(k, tuple) else str(k)
    return name_feature(state, f"{fid}_{tag}", [pid], copy, history, op)


def _linear_grid(state, p, sp):
    """The linear pattern's second direction: (count 2, unit direction 2, spacing 2), or (1, 0, 0) without one.
    Upstream turns it on with `second` (`direction2`); the fork with `dir2_on` (`dir2`) and a count 2 above 1. A
    fork file from before `dir2_on` existed had the grid whenever count 2 was above 1."""
    if p.get("second"):
        _, d2 = resolve_axis(state, p.get("direction2") or p.get("dir2") or {"kind": "std", "name": "Y"})
        n2, sp2 = int(p.get("count2", 2)), float(p.get("spacing2", 20))
        if n2 < 1:
            raise K.KernelError("Second count must be at least 1")
    else:
        n2 = int(p.get("count2", 1))
        if not (n2 > 1 and p.get("dir2_on", "second" not in p)):
            return 1, np.zeros(3), 0.0
        _, d2 = resolve_axis(state, p.get("dir2") or {"kind": "std", "name": "Y"})
        sp2 = float(p.get("spacing2", sp))
    d2 = np.asarray(d2, float)
    return n2, (-d2 if p.get("flip2") else d2), sp2


def run_linear_pattern(state, f):
    p = f["params"]
    ids = [] if _features_mode(p) or _faces_mode(p) else _selected_parts(state, p)
    dref = p.get("direction", {"kind": "std", "name": "X"})
    _, d = resolve_axis(state, dref)
    if p.get("flip"):
        d = -d
    n = int(p.get("count", 3))
    sp = float(p.get("spacing", 20))
    # a second direction makes a grid: every step one way combined with every step the other way
    n2, d2, sp2 = _linear_grid(state, p, sp)
    steps = [(k1, k2) for k1 in range(n) for k2 in range(n2) if (k1, k2) != (0, 0)]
    if not steps:
        raise K.KernelError("Count must be at least 2")

    def index(k1, k2):
        return (k1, k2) if n2 > 1 else k1      # a single index keeps the names a one-way pattern always had

    if _faces_mode(p):                          # upstream: repeat a boss or pocket picked by its faces
        repeat_faces(state, p, [lambda s_, v=d * sp * k1 + d2 * sp2 * k2: K.translate(s_, v) for k1, k2 in steps])
        return
    if _features_mode(p):
        _repeat_features(state, f, [(index(k1, k2), lambda s_, v=d * sp * k1 + d2 * sp2 * k2:
                                     K.pattern_translate(s_, v, with_history=True)) for k1, k2 in steps],
                         "linear_pattern")
        return
    copies, named, made = [], [], []
    for i in ids:
        for k1, k2 in steps:
            v = d * sp * k1 + d2 * sp2 * k2
            c, h = K.pattern_translate(state.parts[i].shape, v, with_history=True)
            named.append(_pattern_instance_name(state, f["id"], i, c, h, "linear_pattern", index(k1, k2)))
            copies.append(c)
            made.append((i, c, lambda s_, v=v: K.translate(s_, v)))
    if not copies:
        raise K.KernelError("Count must be at least 2")
    apply_body(state, K.compound(copies), p.get("op", "add"), f["id"], p.get("scope"), named)
    _carry_frames(state, made)


def run_circular_pattern(state, f):
    p = f["params"]
    ids = [] if _features_mode(p) or _faces_mode(p) else _selected_parts(state, p)
    a, d = resolve_axis(state, p.get("axis", {"kind": "std", "name": "Z"}))
    n = int(p.get("count", 4))
    if n < 2:                                  # (before the step: a count of 0 would divide by zero)
        raise K.KernelError("Count must be at least 2")
    total = float(p.get("angle", 360))
    step = total / n if abs(total - 360) < 1e-9 else total / max(n - 1, 1)
    if _features_mode(p):
        if n < 2:
            raise K.KernelError("Count must be at least 2")
        _repeat_features(state, f, [(k, lambda s_, k=k: K.pattern_rotate(s_, a, d, step * k, with_history=True))
                                    for k in range(1, n)], "circular_pattern")
        return
    if _faces_mode(p):                          # upstream: repeat a boss or pocket picked by its faces
        repeat_faces(state, p, [lambda s_, k=k: K.rotate(s_, a, d, step * k) for k in range(1, n)])
        return
    copies, named, made = [], [], []
    for i in ids:
        for k in range(1, n):
            c, h = K.pattern_rotate(state.parts[i].shape, a, d, step * k, with_history=True)
            named.append(_pattern_instance_name(state, f["id"], i, c, h, "circular_pattern", k))
            copies.append(c)
            made.append((i, c, lambda s_, k=k: K.rotate(s_, a, d, step * k)))
    if not copies:
        raise K.KernelError("Count must be at least 2")
    apply_body(state, K.compound(copies), p.get("op", "add"), f["id"], p.get("scope"), named)
    _carry_frames(state, made)


def _pattern_moves(state, f, ids, moves, empty_msg="Count must be at least 2"):
    """Copy the parts / features / faces of a pattern with each of `moves` (shape -> moved shape)."""
    p = f["params"]
    if not moves:
        raise K.KernelError(empty_msg)
    if _faces_mode(p):
        repeat_faces(state, p, moves)
        return
    if _features_mode(p):
        # the fork's _repeat_features takes (index, move -> (shape, history)): these moves keep no history, so the
        # copies are named by the lower/upper passes only
        _repeat_features(state, f, [(k, lambda s_, mv=mv: (mv(s_), None)) for k, mv in enumerate(moves, 1)],
                         f.get("type", "pattern"))
        return
    made = [(i, mv(state.parts[i].shape), mv) for i in ids for mv in moves]
    copies = [shape for _i, shape, _mv in made]
    if not copies:
        raise K.KernelError("Select the parts to pattern")
    apply_body(state, K.compound(copies), p.get("op", "add"), f["id"], p.get("scope"))
    _carry_frames(state, made)


def _pattern_seed_box(state, f, ids):
    """The middle of what a pattern copies (its parts, the material its features or faces make)."""
    p = f["params"]
    if _faces_mode(p):
        shapes = [s_ for a, r in face_feature_bodies(state, p.get("faces", [])).values() for s_ in (a, r) if s_]
    elif _features_mode(p):
        shapes = [s_ for _pid, a, _an, r, _rn in _feature_changes(state, f["id"], p.get("features", [])) for s_ in (a, r)
                  if s_]
    else:
        shapes = [state.parts[i].shape for i in ids]
    if not shapes:
        raise K.KernelError("Select what to pattern")
    lo, hi = K.bbox(K.compound(shapes))
    return (np.asarray(lo, float) + np.asarray(hi, float)) / 2


def run_curve_pattern(state, f):
    """Copies spaced along a path (sketch curves or edges), turning with it as Onshape's Curve pattern does (or
    keeping their orientation). The first copy is the seed where it is; the others move as the path's start
    would move to each place along it."""
    p = f["params"]
    ids = [] if _features_mode(p) or _faces_mode(p) else _selected_parts(state, p)
    if not p.get("path"):
        raise K.KernelError("Pick the path to pattern along")
    wire = _path_wire(state, p["path"])
    n = int(p.get("count", 4))
    if n < 2:
        raise K.KernelError("Count must be at least 2")
    _f, length, closed = K.wire_frames(wire, [0.0])
    if p.get("spacing_mode", "fit") == "distance":
        step = float(p.get("spacing", 20))
        if step <= 0:
            raise K.KernelError("Spacing must be more than 0")
        if step * (n - 1) > length + 1e-6:
            raise K.KernelError(f"{n} copies {step:g} mm apart need a path {step * (n - 1):g} mm long; "
                                f"this one is {length:.4g} mm")
    else:
        step = length / n if closed else length / (n - 1)       # spread along it all (round a closed one)
    frames, _l, _c = K.wire_frames(wire, [step * k for k in range(n)], bool(p.get("flip")))
    (p0, t0), rest = frames[0], frames[1:]
    normal = None                                       # a flat path turns everything about its plane's normal
    samples, _l, _c = K.wire_frames(wire, np.linspace(0, length, 24))
    sp = np.array([q for q, _t in samples])
    sp = sp - sp.mean(axis=0)
    _u, sv, vt = np.linalg.svd(sp)
    if sv[0] > 1e-9 and sv[-1] < 1e-6 * sv[0]:
        normal = vt[-1]
    moves = []
    for q, t in rest:
        ang, axis = 0.0, None
        if not p.get("keep_orientation"):
            if normal is not None:
                ang = math.degrees(math.atan2(float(np.cross(t0, t) @ normal), float(t0 @ t)))
                axis = normal
            else:
                cr = np.cross(t0, t)
                if np.linalg.norm(cr) > 1e-9:
                    axis = cr / np.linalg.norm(cr)
                    ang = math.degrees(math.atan2(np.linalg.norm(cr), float(t0 @ t)))
        if axis is None or abs(ang) < 1e-9:
            moves.append(lambda s_, v=q - p0: K.translate(s_, v))
        else:
            moves.append(lambda s_, v=q - p0, a=ang, ax=axis: K.transform(s_, v, p0, ax, a))
    _pattern_moves(state, f, ids, moves)


def run_point_pattern(state, f):
    """A copy at each picked point (vertices or sketch points): moved by how far each point is from the reference
    point — or, with none picked, from the middle of what's copied."""
    p = f["params"]
    ids = [] if _features_mode(p) or _faces_mode(p) else _selected_parts(state, p)
    locs = p.get("locations") or []
    if not locs:
        raise K.KernelError("Pick the points to copy to")
    ref = p.get("reference")
    origin = resolve_point(state, ref) if ref else _pattern_seed_box(state, f, ids)
    moves = []
    for r in locs:
        v = resolve_point(state, r) - origin
        if np.linalg.norm(v) > 1e-9:                    # the seed's own place: it's already there
            moves.append(lambda s_, v=v: K.translate(s_, v))
    _pattern_moves(state, f, ids, moves, "Pick points away from the reference point")


def run_boolean(state, f):
    p = f["params"]
    op = p.get("op", "union")
    tools = [i for i in p.get("tools", []) if i in state.parts]
    targets = [i for i in p.get("targets", []) if i in state.parts]
    for i in tools + targets:
        _need_solid_part(state, i)
    if op == "union":
        allp = tools + targets
        if len(allp) < 2:
            raise K.KernelError("Select at least two parts")
        keep = state.parts[allp[0]]
        shape, maps = keep.shape, [state.named(keep.id)]
        for i in allp[1:]:
            if p.get("keep_tools"):             # Keep tools (#84): the parts stay as they were
                other_part, other = state.parts[i], state.named(i)
            else:
                other = state.named(i)
                other_part = state.parts.pop(i)
            shape, h = K.fuse(shape, other_part.shape, with_history=True)
            maps = [name_feature(state, f["id"], maps + [other], shape, h, "fuse", stamp=False)]
        if p.get("keep_tools"):
            # Keep tools (#84): the parts stay as they were, and the union is a new part
            state.set_named(state.new_part(shape, f["id"]).id, maps[0])
            return
        set_part_shape(state, keep, shape, maps[0])
        return
    if not tools or not targets:
        raise K.KernelError("Select tool and target parts")
    shapes = [state.parts[i].shape for i in tools]
    if p.get("offset"):
        # Onshape's Offset (#84): the tools grow (Opposite direction: shrink) before they cut — all their faces, or
        # the faces picked — e.g. a clearance round a part subtracted from another
        dist = float(p.get("offset_dist", 0.0) or 0.0) * (-1 if p.get("offset_flip") else 1)
        if abs(dist) > 1e-12:
            if p.get("offset_all", True):
                shapes = [K.offset_solid(sh, dist) for sh in shapes]
            else:
                picked = {}
                for r in p.get("offset_faces") or []:
                    pid, face = resolve(state, r, "face")
                    if pid not in tools:
                        raise K.KernelError("Pick faces of the tool parts to offset")
                    picked.setdefault(pid, []).append(face)
                if not picked:
                    raise K.KernelError("Pick the tool faces to offset (or tick Offset all)")
                shapes = [K.offset_solid(state.parts[i].shape, dist, picked[i]) if i in picked
                          else state.parts[i].shape for i in tools]
    body = K.compound(shapes)
    # a tool's element map still describes it unless the offset rebuilt it
    tool_names = [state.named(i) if s_ is state.parts[i].shape else None for i, s_ in zip(tools, shapes)]
    if not p.get("keep_tools"):
        for i in tools:
            state.parts.pop(i)
    apply_body(state, body, "remove" if op == "subtract" else "intersect", f["id"], targets,
               [n for n in tool_names if n is not None])


# Auto colour: distinct colours that read well under the 3D view's lighting, on light and dark backgrounds.
# Oranges and yellows are left out: those are the selection and hover highlight colours.
AUTO_COLORS = ["#4e79a7", "#59a14f", "#e15759", "#76b7b2", "#b07aa1", "#6b5b95", "#2a9d8f", "#ff9da7",
               "#c06c84", "#86bcb6", "#d37295", "#8cd17d", "#a0cbe8", "#5c7cfa", "#bab0ac", "#499894"]


def auto_colors(n, shift=0):
    """n clearly different colours as (r, g, b) in 0..1. Up to 16 come from the palette above (starting `shift`
    places along it, so asking again gives a fresh set); beyond that, evenly spread extra hues are added."""
    import colorsys
    k = len(AUTO_COLORS)
    out = []
    for i in range(n):
        if i < k:
            h = AUTO_COLORS[(i + shift) % k].lstrip("#")
            out.append(tuple(int(h[j:j + 2], 16) / 255 for j in (0, 2, 4)))
        else:
            hue = ((i - k) * 0.618033988749895 + 0.11) % 1.0      # golden-ratio steps
            if 0.04 < hue < 0.18:                                  # skip the highlight oranges / yellows
                hue += 0.16
            out.append(colorsys.hsv_to_rgb(hue, 0.55, 0.82))
    return out


def is_brep_name(name) -> bool:
    return str(name).lower().endswith((".brep", ".brp"))


def run_import(state, f):
    """The parts of an imported STEP or BREP file. With a stored build of this import (params["stored"], handed
    in by PartStudioDoc.compute when its stamp matches, #64) the parts come from that build's BREP blobs and the
    file is not read at all; a stored build that cannot be read falls back to reading the file."""
    p = f["params"]
    items = None
    if p.get("stored") is not None and p["stored"].get("stamp") == import_stamp(p):
        try:
            items = import_build_items(p["stored"], p["stored_get"])
        except Exception:       # noqa: BLE001 -- a missing or damaged blob, a malformed entry: read the file instead
            items = None
    if items is None:
        items = _read_import(p)
    seeded = {}      # the same geometry placed again (an assembly's repeated screw) is named once
    for shape, name, color, fcols in items:
        part = state.new_part(shape, f["id"], tuple(color) if color else None)
        state.parts[part.id] = Part(part.id, name or part.name, part.shape, part.color, fcols or None)
        state.set_named(part.id, _import_names(part.shape, f["id"], seeded))


def _read_import(p):
    """[(shape, name or None, colour or None, {face index: colour})] read from the imported file itself."""
    if p.get("brep"):              # saved as exact geometry (upstream): no STEP to translate
        return [(shape, name, color, fcols) for shape, name, color, fcols in K.unpack_import(p["brep"], p.get("meta") or [])]
    if p.get("blob"):           # the imported file in the blobs (I4.9): PartStudioDoc.compute hands in `get`
        try:
            data = p["resolved"](p["blob"])
        except Exception as e:  # BlobError, or no `get` handed in
            raise K.KernelError(f"The imported file {p.get('filename') or ''} is missing: blob {p['blob']} "
                                f"({e})") from e
    else:
        data = base64.b64decode(p["data"])
    brep = is_brep_name(p.get("filename", ""))
    with tempfile.NamedTemporaryFile(suffix=".brep" if brep else ".step", delete=False) as tmp:
        tmp.write(data)
        path = tmp.name
    try:
        if brep:
            return [(s, None, None, {}) for s in K.import_brep(path)]     # BREP holds no names or colours
        try:
            return K.import_step_with_colors(path)
        except Exception:
            return [(s, None, None, {}) for s in K.import_step(path)]     # plain geometry as a fallback
    finally:
        os.unlink(path)


def canvas_image(p):
    """The bytes of a canvas's image: its blob (PartStudioDoc.compute hands in `resolved`, the blob getter), else
    its inline base64 `data`. KernelError when there is none or it cannot be read."""
    if p.get("blob"):
        try:
            return p["resolved"](p["blob"])
        except Exception as e:  # BlobError, or no getter handed in
            raise K.KernelError(f"The image {p.get('filename') or ''} is missing: blob {p['blob']} ({e})") from e
    if p.get("data"):
        try:
            return base64.b64decode(p["data"])
        except (ValueError, TypeError) as e:
            raise K.KernelError("The canvas image is not base64 data") from e
    raise K.KernelError("Pick an image for the canvas")


def canvas_size(p, info):
    """(width, height) in mm of a canvas with params `p` showing an image with ImageInfo `info`. A missing
    width or height (None) follows from the other at the image's aspect ratio when `keep_aspect` is set, else it
    is the image's default size (image_info: its own resolution, or 96 dpi)."""
    dw, dh = info.default_size_mm()
    w, h = p.get("width"), p.get("height")
    if w is None and h is None:
        return dw, dh
    if w is None:
        return (float(h) * dw / dh if p.get("keep_aspect", True) else dw), float(h)
    if h is None:
        return float(w), (float(w) * dh / dw if p.get("keep_aspect", True) else dh)
    return float(w), float(h)


def _canvas_number(state, p, key, default, angle=False):
    v = p.get(key, default)
    if v is None:
        return None
    if isinstance(v, str):
        val = parse_number(v, angle=angle, variables=state.vars)
        if val is None:
            bad = [n for n in var_names(v) if n not in state.vars]
            raise K.KernelError(f"Unknown variable #{bad[0]}" if bad else f"Can't read '{v}'")
        return float(val)
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        raise K.KernelError(f"Canvas {key} must be a number")
    return float(v)


def run_canvas(state, f):
    """A Canvas (I12.1): an image placed on a plane or a planar face, kept in the file as a blob. It changes no
    part; it adds the placed image to `state.canvases`. The plane or face is resolved on every rebuild, so a face
    that moves carries the canvas and a lost face is this feature's error. The frame: `origin` is the image
    centre, `x` mm along the plane's x and `y` mm along its y; `xdir` and `ydir` are the image's own left-to-right
    and bottom-to-top directions, turned `rotation` degrees about the plane normal (counter-clockwise looking
    down the normal) and then reversed by `flip_h` and `flip_v`, so a viewer maps the picture along them as is."""
    from . import image_info
    p = f["params"]
    plane = resolve_plane(state, p.get("plane") or {"kind": "std", "name": "Top"})
    raw = canvas_image(p)
    try:
        info = image_info.read_info(raw)
    except image_info.ImageError as e:
        raise K.KernelError(str(e)) from e
    q = {k: _canvas_number(state, p, k, None) for k in ("width", "height")}
    w, h = canvas_size(dict(p, **q), info)
    if not (w > 0 and h > 0) or not (math.isfinite(w) and math.isfinite(h)):
        raise K.KernelError("A canvas's width and height must be above 0")
    x, y = _canvas_number(state, p, "x", 0.0), _canvas_number(state, p, "y", 0.0)
    rot = _canvas_number(state, p, "rotation", 0.0, angle=True)
    opacity = _canvas_number(state, p, "opacity", 50.0)
    if not 0.0 <= opacity <= 100.0:
        raise K.KernelError("A canvas's opacity must be from 0 to 100")
    n = np.asarray(plane.normal, float)
    px, py = np.asarray(plane.xdir, float), np.asarray(plane.ydir, float)
    c, s = math.cos(math.radians(rot)), math.sin(math.radians(rot))
    xdir, ydir = c * px + s * py, -s * px + c * py
    flip_h, flip_v = bool(p.get("flip_h", False)), bool(p.get("flip_v", False))
    if flip_h:
        xdir = -xdir
    if flip_v:
        ydir = -ydir
    origin = plane.origin + x * px + y * py
    clean = lambda v: [float(round(t, 12)) + 0.0 for t in v]       # noqa: E731  (-0.0 and 1e-17 noise out)
    state.canvases[f["id"]] = {
        "id": str(f["id"]), "name": str(f.get("name") or f["id"]), "blob": str(p.get("blob") or ""),
        "filename": str(p.get("filename") or ""), "origin": clean(origin), "xdir": clean(xdir),
        "ydir": clean(ydir), "normal": clean(n), "width": float(w), "height": float(h), "opacity": float(opacity),
        "flip_h": flip_h, "flip_v": flip_v, "selectable": bool(p.get("selectable", True)),
        "pixels": [int(v) for v in info.shown_pixels()]}    # as shown: an Exif quarter turn swaps them (FS-78)


# ---- stored build of an import (#64): the file is read once; the document keeps the parts it gave as BREP blobs
# Bump when what run_import makes from a file changes: the reader, its name and colour walk, the part order, or
# the layout of the entry below. Element names are not stored (they are seeded again from the restored shapes,
# whose sub-shape order a BREP round trip keeps), but their scheme is in the stamp too, so a change to it
# re-reads the file rather than trusting an old build.
IMPORT_BUILD_VERSION = 1
IMPORT_NAMING_VERSION = 1


def import_stamp(p):
    """What a stored import build was made from, as text: the imported file's blob key, the reader it went
    through (STEP or BREP), and the versions of this code, of OCCT and of the import's element naming. A stored
    build is used only while its stamp equals the feature's (params `p`); any other value reads the file."""
    import OCP
    reader = "brep" if is_brep_name(p.get("filename", "")) else "step"
    return json.dumps(["import", IMPORT_BUILD_VERSION, IMPORT_NAMING_VERSION, getattr(OCP, "__version__", ""),
                       reader, p.get("blob")])


def is_import_build(entry) -> bool:
    """True if `entry` (a `python_builds` value) is an import feature's stored build."""
    return isinstance(entry, dict) and isinstance(entry.get("stamp"), str) \
        and isinstance(entry.get("bases"), list) and isinstance(entry.get("parts"), list)


def stored_import_build(f, entry, has):
    """`entry` when it is a stored build that "import" feature `f` can use now (its stamp matches and `has(key)`
    finds every blob it names), else None."""
    p = f.get("params") or {}
    if f.get("type") != "import" or not p.get("blob") or not is_import_build(entry):
        return None
    if entry["stamp"] != import_stamp(p) or not all(isinstance(k, str) and has(k) for k in entry["bases"]):
        return None
    return entry


def _unplaced_brep(shape):
    """Compressed canonical BREP of a shape (encode.Encoder.brep's bytes), for a document with no encoder."""
    import zlib
    from .engine.encode import brep_text
    return zlib.compress(brep_text(shape), 6)


def import_build_record(state, fid, stamp, brep=None):
    """(entry, {blob key: bytes}) of the parts the import feature `fid` made in `state`, for a document's
    `python_builds`: {"stamp", "bases", "parts"}. `bases` names one BREP blob per distinct geometry, unplaced;
    each of `parts`, in creation order, is {"name", "color", "face_colors", "base" (index into bases), "loc" (3x4
    rows of its placement, or None)}. `brep(shape)` gives a shape's compressed BREP (an engine worker passes the
    bytes its outputs already wrote); None when the feature made no part."""
    import hashlib
    brep = brep or _unplaced_brep
    mine = sorted((pid for pid in state.parts if pid.startswith(f"{fid}/") and pid[len(fid) + 1:].isdigit()),
                  key=lambda pid: int(pid[len(fid) + 1:]))
    if not mine:
        return None
    bases, blobs, index, parts = [], {}, {}, []
    for pid in mine:
        part = state.parts[pid]
        loc = part.shape.Location()
        tr = loc.Transformation()
        whole = not loc.IsIdentity() and (tr.IsNegative() or abs(tr.ScaleFactor() - 1.0) > 1e-12)
        if whole or loc.IsIdentity():   # a mirrored or scaled placement is kept in the BREP itself, never in `loc`
            geo, M = part.shape, None
        else:
            geo, M = part.shape.Located(K.TopLoc_Location()), K.location_matrix(loc)
        slot = None if whole else index.get(hash(geo))
        if slot is None or not bases[slot][0].IsSame(geo):
            data = K.shape_to_brep(part.shape) if whole else brep(geo)
            key = hashlib.sha256(data).hexdigest()
            blobs[key] = data
            bases.append((geo, key))
            slot = len(bases) - 1
            if not whole:
                index[hash(geo)] = slot
        fc = {str(int(i)): [float(c) for c in rgb] for i, rgb in (part.face_colors or {}).items()}
        parts.append({"name": str(part.name), "color": [float(c) for c in part.color], "face_colors": fc or None,
                      "base": slot, "loc": None if M is None else [[float(x) for x in row] for row in M[:3]]})
    return {"stamp": stamp, "bases": [k for _g, k in bases], "parts": parts}, blobs


def import_build_items(entry, get):
    """The parts of a stored import build as the reader gives them, [(shape, name, colour, {face index: colour})],
    every placed copy of one geometry sharing it as the file's copies do. `get(key)` returns a blob's bytes
    (hash-checked). Raises on a missing or unreadable blob or a malformed entry; nothing is half made."""
    shapes = [K.shape_from_brep(get(k)) for k in entry["bases"]]
    items = []
    for rec in entry["parts"]:
        shape = shapes[int(rec["base"])]
        if rec.get("loc") is not None:
            M = np.eye(4)
            M[:3] = np.asarray(rec["loc"], float)
            shape = K.located(shape, M)
        fc = {int(i): tuple(float(c) for c in rgb) for i, rgb in (rec.get("face_colors") or {}).items()}
        items.append((shape, str(rec["name"]), tuple(float(c) for c in rec["color"]), fc))
    return items


def _import_names(shape, fid, seeded=None):
    """The element map of an imported solid. A STEP file carries no history, and FreeCAD's reader
    attaches no element map either (spec I1.7), so every element is seeded from the feature id and
    its position in the shape's own sub-shape order, which the same bytes always reproduce.
    A placed copy of a solid (same geometry, another location) has the same sub-shape order and so the
    same names: `seeded` ({hash: (unplaced shape, names)}) keeps them so each geometry is named once."""
    base = shape.Located(K.TopLoc_Location()) if seeded is not None else None
    hit = seeded.get(hash(base)) if base is not None else None
    if hit is not None and hit[0].IsSame(base):
        return N.NamedShape(shape, dict(hit[1]))
    try:
        named = N.seed(shape, fid, N.OP_FOR["import"])
    except N.NamingError:
        return None
    if base is not None:
        seeded[hash(base)] = (base, named.names)
    return named


def _tool_names(state, fid, shape, label):
    """The NamedShape of a tool body a feature builds from nothing (a hole's cylinder, a thread's rod, the
    plane face a split cuts with): every element is seeded `<label><kind><position>;MAK;:H<fid>`, so its
    faces carry the feature id (docs/reference/element-naming.md, I1.9). `label` tells the feature's tools
    apart (the hole's third counterbore, the first thread rod) and is the same on every rebuild."""
    keys = N.seed(shape, fid).names
    labels = {k: f"{label}{k[0].lower()}{k[1]}" for k in keys}
    try:
        return N.seed(shape, fid, N.OP_MAKER, labels)
    except N.NamingError:
        return N.NamedShape(shape, {})
def hole_places(state, p):
    """Where the holes go: [(world centre, sketch plane normal, circle diameter or None, flipped?)] — every point
    and circle centre of the chosen sketch, then the sketch points picked one by one (from any sketches)."""
    out = []
    flips = [np.asarray(resolve_point(state, r), float) for r in p.get("flip_points") or [] if _ok_point(state, r)]

    def flipped(c):
        return any(float(np.linalg.norm(c - q)) < 1e-6 for q in flips)

    def add(c, n, size):
        c = np.asarray(c, float)
        if any(float(np.linalg.norm(c - q[0])) < 1e-6 for q in out):
            return                                  # the same place twice (a point picked from the chosen sketch)
        out.append((c, np.asarray(n, float), size, flipped(c)))
    sk = state.sketches.get(p.get("sketch")) if p.get("sketch") else None
    if p.get("sketch") and sk is None:
        raise K.KernelError("The sketch with the hole centres is gone — pick another, or pick points")
    if sk is not None:
        centres, sizes = hole_centres(sk.sketch)
        for (u, v), size in zip(centres, sizes):
            add(sk.plane.to_world(u, v), sk.plane.normal, size)
    for ref in p.get("points") or []:
        if ref.get("kind") != "sketch_point":
            raise K.KernelError("Holes go at sketch points — pick points or circle centres in a sketch")
        sr = state.sketches.get(ref.get("sketch"))
        if sr is None or ref.get("point") not in sr.sketch.points:
            raise K.KernelError("A picked hole point is gone (its sketch changed) — pick it again")
        size = next((2 * float(e["r"]) for e in sr.sketch.entities.values()
                     if e["type"] == "circle" and e.get("c") == ref["point"] and not e.get("construction")), None)
        add(sr.plane.to_world(*sr.sketch.points[ref["point"]]), sr.plane.normal, size)
    return out


def _ok_point(state, ref):
    try:
        resolve_point(state, ref)
        return True
    except K.KernelError:
        return False


def nut_dims(p):
    """(nut kind, width across flats, thickness), with the print clearance added; None for no nut pocket."""
    kind = p.get("nut", "none")
    if kind not in ("hex", "square"):
        return None
    table = HEX_NUT if kind == "hex" else SQUARE_NUT
    size = p.get("size", "M4")
    if p.get("standard") in ("clearance", "tapped") and size in table and not p.get("nut_own"):
        w, t = table[size]
    else:
        w, t = float(p.get("nut_width", 7.0)), float(p.get("nut_thickness", 3.2))
    c = float(p.get("nut_clearance", 0.0) or 0.0)
    if w <= 0 or t <= 0:
        raise K.KernelError("The nut's width and thickness must be positive")
    return kind, w + 2 * c, t + c


def _nut_pocket(p, nut, c, d, hd, depth, through, shapes, big):
    """A hex or square pocket for a nut around the hole at c (going along d): measured from where the hole goes
    into the material or from where it comes out (through several parts: the last one), at an offset; as thick as
    the nut, a set depth, or right out to that face (to slide the nut in)."""
    kind, w, t = nut
    rn = w / math.sqrt(3.0) if kind == "hex" else w / math.sqrt(2.0)      # the nut's corner radius
    # where the whole nut is in the material (#80): on a curved face the pocket goes deep enough that every part
    # of the nut is at least its thickness in — measured from the innermost point of the face under it
    reach = _footprint_reach(shapes, c, d, rn)
    if reach is None:
        raise K.KernelError("The hole doesn't go into any part, so there's nowhere for the nut")
    (z_in, z_in_outer), (z_out, z_out_outer) = reach
    open_out = through or z_out <= depth + 1e-9     # (a blind hole's far end is in the material: nothing to open)
    if not open_out:
        z_out = z_out_outer = min(z_out, depth)
    open_in = z_in_outer > 1e-9 or not any(K.material_at(sh, c - d * 1e-3) for sh in shapes)
    off = float(p.get("nut_offset", 0.0) or 0.0)
    mode = p.get("nut_depth_mode", "nut")
    thick = float(p.get("nut_depth", t) or t) if mode == "blind" else t
    if thick <= 0:
        raise K.KernelError("The nut pocket's depth must be positive")
    clear = max(rn, 1.0)
    if p.get("nut_from", "start") == "end":
        z1 = z_out - off
        z0 = z1 - thick
        if mode == "through":
            z0, z1 = z1 - thick, z_out + big * 0.01 + 1.0
        elif off <= 1e-9 and open_out:
            z1 = max(z1, z_out_outer + clear)        # open right out of a curved face (the nut goes in there)
    else:
        z0 = z_in + off
        z1 = z0 + thick
        if mode == "through":
            z0 = z_in - big * 0.01 - 1.0
        elif off <= 1e-9 and open_in:
            z0 = min(z0, z_in_outer - clear)
    if z1 - z0 <= 1e-9:
        raise K.KernelError("The nut pocket has no depth")
    # the nut's flats line up with the sketch's x direction, turned by the angle asked for
    x = np.cross(d, [0, 0, 1.0]) if abs(d[2]) < 0.9 else np.cross(d, [1.0, 0, 0])
    x = x / np.linalg.norm(x)
    y = np.cross(d, x)
    a = math.radians(float(p.get("nut_angle", 0.0) or 0.0))
    x, y = x * math.cos(a) + y * math.sin(a), y * math.cos(a) - x * math.sin(a)
    if kind == "hex":
        r = w / math.sqrt(3.0)                         # corner radius of a hexagon w across the flats
        pts = [x * r * math.cos(math.radians(30 + 60 * i)) + y * r * math.sin(math.radians(30 + 60 * i))
               for i in range(6)]
    else:
        pts = [(x * sx + y * sy) * (w / 2) for sx, sy in ((1, 1), (-1, 1), (-1, -1), (1, -1))]
    base = c + d * z0
    return K.prism_from_points([base + q for q in pts], d * (z1 - z0))


def _hole_depth_up_to(state, p, c, d, shapes):
    """How deep a hole at c (going along d) goes for an up-to end: to where it next comes out of the material,
    or to a face / plane / vertex — less any 'stop short by' offset."""
    end = p.get("end")
    target = p.get("up_to") or {}
    offset = float(p.get("offset", 0.0) or 0.0)
    if end == "up_to_next":
        hits = sorted({round(t, 9) for sh in shapes for t in K.ray_hits(sh, c, d) if t > 1e-6})
        for t in hits:
            if not any(K.material_at(sh, c + d * (t + 1e-4)) for sh in shapes):
                return t - offset
        raise K.KernelError("The hole doesn't come out of the part — use Through all or Blind")
    if end == "up_to_vertex":
        if target.get("kind") != "vertex":
            raise K.KernelError("Pick the vertex the hole goes up to")
        t = float((resolve_point(state, target["ref"]) - c) @ d)
    else:
        if target.get("kind") == "face":
            _pid, face = resolve(state, target["ref"], "face")
            surf = K.termination_face(face, 0.0, c)
        elif target.get("kind") == "plane":
            surf = K.termination_plane(resolve_plane(state, target["ref"]), 0.0, c)
        else:
            raise K.KernelError("Pick the face or plane the hole goes up to")
        hits = [t for t in K.ray_hits(surf, c, d) if t > 1e-6]
        if not hits:
            raise K.KernelError("The hole never reaches that face — pick another")
        t = hits[0]
    t -= offset
    if t <= 1e-6:
        raise K.KernelError("That is behind the start of the hole")
    return t


def _material_spans(shapes, o, d):
    """Where a line (o, d) runs through material: [(from, to)] distances along it, in order."""
    spans = []
    for sh in shapes:
        hits = K.ray_hits(sh, o, d)
        for a, b in zip(hits, hits[1:]):
            if b - a > 1e-9 and K.material_at(sh, o + d * ((a + b) / 2)):
                spans.append((a, b))
    spans.sort()
    out = []
    for a, b in spans:                       # (touching parts: one run)
        if out and a <= out[-1][1] + 1e-7:
            out[-1] = (out[-1][0], max(out[-1][1], b))
        else:
            out.append((a, b))
    return out


def _footprint_lines(c, d, radius, rings=(0.5, 0.999), count=12):
    """The hole's centre line and lines around it, out to `radius` (a head's or nut's footprint)."""
    x = np.cross(d, [0, 0, 1.0]) if abs(d[2]) < 0.9 else np.cross(d, [1.0, 0, 0])
    x = x / np.linalg.norm(x)
    y = np.cross(d, x)
    out = [np.asarray(c, float)]
    for k in rings:
        for i in range(count):
            a = 2 * math.pi * (i + 0.5 * (k < 0.9)) / count
            out.append(c + (x * math.cos(a) + y * math.sin(a)) * radius * k)
    return out


def _footprint_reach(shapes, c, d, radius):
    """Along d from c, over a hole's footprint (radius): ((innermost, outermost) place it goes into the material,
    (innermost, outermost) place it comes out of the last part) — innermost: where all of the footprint is in;
    entering is never before c (0 if c is in the material already). None if it misses the parts."""
    d = np.asarray(d, float) / np.linalg.norm(d)
    ins, outs = [], []
    for o in _footprint_lines(c, d, radius):
        spans = [(a, b) for a, b in _material_spans(shapes, o, d) if b > 1e-9]
        if not spans:
            continue                         # (that side of it is off the edge of the part)
        ins.append(max(spans[0][0], 0.0))
        outs.append(spans[-1][1])
    if not ins:
        return None
    return (max(ins), min(ins)), (min(outs), max(outs))


def _hole_entry(shapes, c, d, radius):
    """How far along d from c the hole has to start for its whole footprint (radius) to be in the material: 0 if c
    is in the material already; None if it misses the parts."""
    got = _footprint_reach(shapes, c, d, radius)
    return None if got is None else got[0][0]


def run_hole(state, f):
    """Holes at sketch points: simple, counterbored or countersunk; custom size or ISO metric; a hex or square nut
    pocket along each one if asked for."""
    p = f["params"]
    live = [i for i, q in state.parts.items() if not q.reference]
    if live and not any(K.solids(state.parts[i].shape) for i in live):
        _need_solid_part(state, live[0])        # holes need a solid: every part is a surface body
    places = hole_places(state, p)
    if not p.get("sketch") and not p.get("points"):
        raise K.KernelError("Pick sketch points (or circle centres) for the holes — or a whole sketch above")
    if not places:
        raise K.KernelError("Add sketch points or circles to place holes")
    if not state.parts:
        raise K.KernelError("There's no part to put holes in")
    # the parts to drill (none picked: all) — and only they decide where a head or nut pocket goes (#80)
    scope = [i for i in (p.get("scope") or []) if i in state.parts] or None
    if p.get("scope") and not scope:
        raise K.KernelError("The parts picked to drill are gone — pick them again")
    dia, cb, cs, _label = hole_dims(p)
    if dia <= 0:
        raise K.KernelError("Hole diameter must be positive")
    end = p.get("end", "through")
    through = end == "through"
    depth0 = float(p.get("depth", 10))
    lo, hi = np.full(3, 1e18), np.full(3, -1e18)
    for part in state.parts.values():
        a_, b_ = K.bbox(part.shape)
        lo, hi = np.minimum(lo, a_), np.maximum(hi, b_)
    big = float(np.linalg.norm(hi - lo)) * 2 + 10
    shapes = [pt.shape for pid, pt in state.parts.items()
              if (not scope or pid in scope) and not K.is_surface(pt.shape)]
    back = max(dia * 0.02, 1e-3)      # start a hair above the surface for clean cuts

    def material_on(c, direction):
        probe = K.cylinder(c, direction, dia / 2, min(big, max(depth0, 1.0)))
        return sum(K.volume(K.common(sh, probe)) for sh in shapes if K.intersects(sh, probe))

    holes = []                       # (start, direction, circle diameter or None, depth, sketch point)
    head_r = max([dia] + ([cb[0]] if cb else []) + ([cs] if cs else [])) / 2
    for c, n, size, flip in places:
        # each hole goes into the material (as Onshape: away from the side it's open to); a flipped one the other way
        d = -n if material_on(c, -n) >= material_on(c, n) else n
        d = -d if flip else d
        # as Onshape, a hole starts where it goes into the part, not at a sketch point off in the air (#80) — and on
        # a curved face, deep enough that the whole head (counterbore / countersink) is in the material
        z0 = 0.0
        if not p.get("start_from_sketch"):
            r = size / 2 if p.get("standard") == "sketch" and size else head_r
            z0 = _hole_entry(shapes, c, d, r) or 0.0
        holes.append([c + d * z0, d, size, depth0, c])
    if end in ("up_to_next", "up_to_face", "up_to_vertex"):
        # the shared up-to ends: each hole goes as deep as its own centre needs
        for h in holes:
            h[3] = _hole_depth_up_to(state, p, h[0], h[1], shapes)
    modelled = p.get("standard") == "tapped" and p.get("model_thread") and p.get("size") in K.ISO_PITCH
    if modelled:
        _model_hole_threads(state, f, p, holes, through, back, big)
    tools = []
    seeds = []       # one NamedShape per tool; `tool()` records it, so tool k has the same label every rebuild

    def tool(shape, role):
        tools.append(shape)
        seeds.append(_tool_names(state, f["id"], shape, f"h{len(tools)}{role}"))
    from_circles = p.get("standard") == "sketch"
    if from_circles and not any(h[2] for h in holes):
        raise K.KernelError("“Size of the sketch circles” needs circles in the sketch")
    cs_angle = float(p.get("countersink_angle", 90.0) or 90.0)
    if cs and not (1.0 < cs_angle < 179.0):
        raise K.KernelError("The countersink angle must be between 1° and 179°")
    nut = nut_dims(p)
    for c, d, circle_d, depth, at in holes:
        hd = dia
        clear = float((c - at) @ d) + back         # from the sketch point (off the part) down to where it starts
        if from_circles:
            if not circle_d:
                continue                              # a plain point: no size to take
            hd = circle_d
        start = c - d * back
        if clear > back + 1e-9 and (cb or cs):
            # the head's start is below the part's (curved) face: clear the way down to it
            tool(K.cylinder(at - d * back, d, (cb[0] if cb else cs) / 2, clear), "clear")
        if modelled:
            pass                                  # the threaded bore itself was cut above
        elif through:
            tool(K.cylinder(c - d * big, d, hd / 2, big * 2), "bore")
        else:
            tool(K.cylinder(start, d, hd / 2, depth + back), "bore")
        if not through and p.get("tip", True):
            # 118° drill point at the bottom of a blind hole
            tip_h = (hd / 2) / math.tan(math.radians(59))
            tool(K.cone(c + d * depth, d, hd / 2, 0.0, tip_h), "tip")
        if cb:
            cdia, cdep = cb
            if cdia <= hd:
                raise K.KernelError("Counterbore must be wider than the hole")
            tool(K.cylinder(start, d, cdia / 2, cdep + back), "bore2")
        if cs:
            if cs <= hd:
                raise K.KernelError("Countersink must be wider than the hole")
            half = math.radians(cs_angle) / 2               # (90° — the usual flat head — unless set)
            h = (cs - hd) / 2 / math.tan(half)
            tool(K.cone(c - d * back, d, cs / 2 + back * math.tan(half), hd / 2, h + back), "sink")
        if nut is not None:
            pocket = _nut_pocket(p, nut, c, d, hd, depth, through, shapes, big)
            if pocket is not None:
                tool(pocket, "nut")
    if tools:
        body, hist = K.fuse_all(tools, with_history=True)
        named = name_feature(state, f["id"], seeds, body, hist, "fuse_all", stamp=False)
        apply_body(state, body, "remove", f["id"], scope, named)


def _material_range(shapes, origin, axis, radius, big):
    """Where along `axis` (distances from `origin`) the parts have material within `radius`."""
    probe = K.cylinder(np.asarray(origin) - np.asarray(axis) * big, axis, radius, big * 2)
    zs = []
    for sh in shapes:
        if not K.intersects(sh, probe):
            continue
        com = K.common(sh, probe)
        pts = [np.asarray(q, float) for e in K.edges(com) for q in K.discretize_edge(e, radius * 0.05)]
        zs += [float((q - origin) @ axis) for q in pts]
    return (min(zs), max(zs)) if zs else None


def _model_hole_threads(state, f, p, holes, through, back, big):
    """Tapped holes with real ISO thread geometry, cut straight into the parts."""
    size = p.get("size")
    major, pitch = float(size[1:]), K.ISO_PITCH[size]
    clearance = float(p.get("thread_clearance", 0) or 0)
    scope = [i for i in (p.get("scope") or []) if i in state.parts]
    parts = [state.parts[i] for i in scope] if scope else [q for q in state.parts.values() if not q.reference]
    for ci, (c, d, _size, depth, *_at) in enumerate(holes, 1):
        rng = _material_range([pt.shape for pt in parts], c, d, major / 2 + pitch, big)
        if rng is None:
            continue
        z0, z1 = (rng[0], rng[1]) if through else (max(rng[0], -back), min(rng[1], depth))
        if z1 - z0 < 1e-6:
            continue
        for part in [state.parts[pt.id] for pt in parts if pt.id in state.parts and not state.parts[pt.id].reference]:
            probe = K.cylinder(c + d * z0, d, major / 2 + pitch, z1 - z0)
            if not K.intersects(part.shape, probe):
                continue
            new, hist, plugs = K.cut_internal_thread(part.shape, c, d, major, pitch, z0, z1, with_history=True,
                                                     extend=(True, through), clearance=clearance,
                                                     left=bool(p.get("left_hand")))
            seeds = [_tool_names(state, f["id"], g, f"c{ci}t{n}") for n, g in enumerate(plugs, 1)]
            set_part_shape(state, part, new, name_feature(state, f["id"], [part.id] + seeds, new, hist, "cut",
                                                          stamp=False))


def _nearest_size(diameter, internal):
    """ISO size for a round face: holes match the tap drill, shafts match the major diameter."""
    if internal:
        return min(TAP_DRILL, key=lambda k: abs(TAP_DRILL[k] - diameter))
    return min((k for k in K.ISO_PITCH if k in TAP_DRILL or k in ("M14", "M16", "M20", "M24")),
               key=lambda k: abs(float(k[1:]) - diameter))


def thread_spec(state, p, face):
    """What a Thread feature will do to one round face: dict with kind, size, major, pitch, z0, z1 …"""
    p0, ax, r, zmin, zmax, is_hole = K.cylinder_face_frame(face)
    size = p.get("size", "auto")
    if size == "custom":
        major, pitch, label = float(p.get("major", 2 * r)), float(p.get("pitch", 1.0)), "custom"
    else:
        if size == "auto" or size not in K.ISO_PITCH:
            size = _nearest_size(2 * r, is_hole)
        major, pitch, label = float(size[1:]), K.ISO_PITCH[size], size
    if pitch <= 0:
        raise K.KernelError("Pitch must be positive")
    return {"p0": p0, "axis": ax, "r": r, "zmin": zmin, "zmax": zmax, "internal": is_hole,
            "major": major, "pitch": pitch, "size": label}


def run_thread(state, f):
    """Real (modelled) threads on round faces: tap a hole, or thread a shaft."""
    p = f["params"]
    groups = _group_by_part(state, p.get("faces", []), "face")
    if not groups:
        raise K.KernelError("Select round faces (holes or shafts) to thread")
    left = bool(p.get("left_hand"))
    clearance = thread_clearance(p)
    angle = thread_angle(p)
    starts = int(round(float(p.get("starts", 1) or 1)))
    if not 1 <= starts <= 8:
        raise K.KernelError("Number of starts must be 1 to 8")
    lead_in = bool(p.get("lead_in", False))      # threads from before the option have none
    for pid, fs in groups.items():
        specs = [thread_spec(state, p, face) for face in fs]
        part = state.parts[pid]
        shape = part.shape
        named = state.named(pid)       # follows `shape` through the threads, one map per thread
        chamfers = []              # lead-in rings for the open ends, cut once every thread is made
        for si, sp in enumerate(specs, 1):
            P, ax, p0 = sp["pitch"], sp["axis"], sp["p0"]
            z0, z1 = sp["zmin"], sp["zmax"]
            # which ends open into air? (probe just past each end, inside the thread's depth)
            radial = np.cross(ax, [1.0, 0, 0] if abs(ax[0]) < 0.9 else [0, 1.0, 0])
            radial /= np.linalg.norm(radial)
            rp = sp["r"] + (0.3 * P if sp["internal"] else -0.3 * P)
            open_lo = not K.material_at(shape, p0 + ax * (z0 - 0.3 * P) + radial * rp)
            open_hi = not K.material_at(shape, p0 + ax * (z1 + 0.3 * P) + radial * rp)
            if p.get("length_mode") == "length":
                L = float(p.get("length", z1 - z0))
                if L <= 0:
                    raise K.KernelError("Thread length must be positive")
                if open_lo or not open_hi:
                    z1 = min(z1, z0 + L)          # measured from the open (lower) end
                    open_hi = False
                else:
                    z0 = max(z0, z1 - L)
                    open_lo = False
            depth = K.thread_depth(P, angle)
            if sp["internal"]:
                core = sp["r"] + 0.002 if abs(sp["r"] - (sp["major"] / 2 - depth)) < 0.01 * P else sp["r"]
                # one tap at a time, with its history, so the thread's faces are named (upstream cuts them all
                # in one go, K.cut_internal_threads, which keeps no history)
                shape, hist, tools = K.cut_internal_thread(shape, p0, ax, sp["major"], P, z0, z1, core_r=core,
                                                           extend=(open_lo, open_hi), left=left,
                                                           clearance=clearance, angle=angle, starts=starts,
                                                           with_history=True)
                op = "cut"
                rmaj = sp["major"] / 2 + clearance
                rmin = max(rmaj - depth, core)
            else:
                if abs(sp["major"] / 2 - sp["r"]) > 0.25 * P:
                    raise K.KernelError(f"Shaft Ø{2 * sp['r']:.4g} doesn't suit {sp['size']} — pick the size or use Custom")
                shape, hist, tools = K.external_thread(shape, p0, ax, sp["r"], P, z0, z1, left=left,
                                                       clearance=clearance, angle=angle, starts=starts,
                                                       with_history=True)
                op = "fuse"
                rmaj = sp["r"] - clearance
                rmin = rmaj - depth
            seeds = [_tool_names(state, f["id"], g, f"s{si}t{n}") for n, g in enumerate(tools, 1)]
            named = name_feature(state, f["id"], [named] + seeds, shape, hist, op, stamp=False)
            if lead_in:
                for z_end, out, is_open in ((z0, -1, open_lo), (z1, +1, open_hi)):
                    if is_open:
                        chamfers.append((f"s{si}lead{out + 1}",
                                         K.lead_in_tool(p0, ax, rmin, rmaj, z_end, out, sp["internal"], P)))
        for label, tool in chamfers:
            shape, hist = K.cut(shape, tool, check=True, with_history=True)
            named = name_feature(state, f["id"], [named, _tool_names(state, f["id"], tool, label)], shape, hist,
                                 "cut", stamp=False)
        # threads can leave a solid OpenCascade flags as invalid (later fillets would then fail at any size):
        # check and repair each solid on its own. A repaired solid is a new shape the names don't describe.
        sols = K.solids(shape)
        pieces = [K.heal(sol) for sol in sols] or [shape]
        if all(a.IsSame(b) for a, b in zip(pieces, sols)):
            set_part_shape(state, part, shape, named)
        else:
            set_part_shape(state, part, pieces[0] if len(pieces) == 1 else K.compound(pieces))


# --------------------------------------------------------------------------- sweep / loft / draft / split / move

def _ref_edges(state, r):
    """The edges one path reference stands for: (a key that is the same for every reference to the same
    chain, [(label, edge)]). A `sketch_chain` is the whole chain of sketch curves the picked curve belongs
    to, each edge labelled "<sketch feature id>_<curve id>"; a model edge has the label None."""
    from . import sketch_ops
    if r.get("kind") == "sketch_chain":
        sr = state.sketches.get(r["sketch"])
        if sr is None or r["entity"] not in sr.sketch.entities:
            raise K.KernelError("Missing sweep path")
        sk = sr.sketch
        e0 = sk.entities[r["entity"]]
        if e0["type"] == "circle":
            curves = [{"type": "circle", "id": r["entity"], "c": sk.points[e0["c"]], "r": e0["r"]}]
            ids = {r["entity"]}
        else:
            if sketch_ops._ends(e0) is None:          # a closed curve on its own (ellipse, closed spline)
                ids = {r["entity"]}
            else:
                chain, _closed = sketch_ops._chain(sk, r["entity"], splines=True)
                ids = {k for k, _ in chain}
                if r.get("only"):                     # just these curves of the chain (picked one by one, upstream)
                    ids &= set(r["only"])
            tmp = Sketch.from_dict(sk.to_dict())
            tmp.entities = {k: dict(v, construction=False) for k, v in tmp.entities.items() if k in ids}
            curves = tmp.curves()
        pairs = K.make_sketch_edges(sr.plane, curves, with_ids=True)
        return (r["sketch"], frozenset(ids)), [(f"{r['sketch']}_{i}" if i else None, e) for i, e in pairs]
    if r.get("kind") == "edge":
        _, e = resolve(state, r["edge"], "edge")
        return ("edge", json.dumps(r["edge"], sort_keys=True, default=str)), [(None, e)]
    return None, []


def _path_wire(state, refs):
    edges = []
    for r in refs:
        if r.get("kind") == "region_edge":         # (upstream) one edge of a sketch region
            edges.append(region_edge(state, r))
        elif r.get("kind") == "outline":
            # the boundary of a region / flat face (its outer loop here; body_options takes the holes too)
            from OCP.BRepTools import BRepTools
            if len(refs) == 1:
                return BRepTools.OuterWire_s(outline_face(state, r))
            edges += K.edges(BRepTools.OuterWire_s(outline_face(state, r)))
        else:
            edges += [e for _, e in _ref_edges(state, r)[1]]
    return K.make_wire(edges)


def _curve_wires(state, refs, labels=None):
    """One wire per connected chain of the curves `refs` name (`sketch_chain` and `edge` references, as
    `_path_wire` reads them). A chain named twice, or by two of its curves, is used once. `labels`, a list,
    receives (label, edge) for every sketch curve, for `_curve_names`."""
    seen, pairs = set(), []
    for r in refs:
        key, es = _ref_edges(state, r)
        if key is not None and key not in seen:
            seen.add(key)
            pairs += es
    if not pairs:
        raise K.KernelError("Select sketch curves to extrude")
    if labels is not None:
        labels += [(lab, e) for lab, e in pairs if lab]
    return K.chain_wires([e for _, e in pairs])


def _curve_names(fid, profs, labels):
    """The NamedShape of a surface extrude's profile wires: each sketch curve's edge is named by the curve's
    id (as a sketch names its edges), so the side face made from it keeps its name when the depth, or the
    curve's place, changes. None when a label cannot go in a name."""
    comp = K.compound(profs)
    keys = N.NamedShape(comp, {}).el
    by_key = {}
    for lab, e in labels:
        k = keys.key(e)
        if k is not None:
            by_key[k] = lab
    try:
        return N.seed(comp, fid, N.OP_SKETCH, by_key)
    except N.NamingError:
        return None


THIN_SWEEP_BEND = "The wall is thicker than the path's tightest bend allows"


def _check_thin_sweep_bends(profs, path_wire):
    """Raise THIN_SWEEP_BEND when a thin profile reaches as far from the path as a bend of the path is tight.

    A profile point swept round a bend turns about the bend's axis at the radius (bend radius - its distance
    from the axis towards the centre); once that distance reaches the bend radius the wall folds into itself.
    Each bend is sampled along the path (a line has none) for its radius and axis; the reach is
    the largest distance, in the bend's plane, from a profile sample to the path point nearest the profile.
    Conservative: a point on the outside of the bend counts as well, since the profile's side of the path is
    not tracked round the path."""
    from OCP.BRepExtrema import BRepExtrema_DistShapeShape
    from OCP.BRep import BRep_Tool
    from OCP.GeomLProp import GeomLProp_CLProps
    from OCP.gp import gp_Dir
    bends = []                                   # (radius, unit axis of the bend)
    for e in K.edges(path_wire):
        try:
            a, b = BRep_Tool.Range_s(e)
            crv = BRep_Tool.Curve_s(e, a, b)
        except Exception:
            continue
        if crv is None:
            continue
        props = GeomLProp_CLProps(crv, 2, 1e-9)
        for k in range(33):
            props.SetParameter(a + (b - a) * k / 32)
            try:
                if not props.IsTangentDefined() or props.Curvature() < 1e-9:
                    continue
                t, n = gp_Dir(), gp_Dir()
                props.Tangent(t)
                props.Normal(n)
                axis = np.cross([t.X(), t.Y(), t.Z()], [n.X(), n.Y(), n.Z()])
                bends.append((1.0 / props.Curvature(), axis / np.linalg.norm(axis)))
            except Exception:
                continue
    if not bends:
        return
    for face in profs:
        try:
            q0 = BRepExtrema_DistShapeShape(face, path_wire).PointOnShape2(1)
            origin = np.array([q0.X(), q0.Y(), q0.Z()])
        except Exception:                       # no single nearest point: the face meets the path
            origin = K.discretize_edge(K.edges(path_wire)[0], 0.05)[0]
        pts = np.vstack([K.discretize_edge(edge, 0.05) for edge in K.edges(face)]) - origin
        for r, axis in bends:
            reach = float(np.linalg.norm(pts - np.outer(pts @ axis, axis), axis=1).max())
            if reach >= r * (1 - 1e-9):
                raise K.KernelError(THIN_SWEEP_BEND)


def _sweep_control(state, p):
    """The sweep's profile control for the kernel: None (absent or empty: the profile follows the path),
    ("keep",) or ("lock", unit direction of `lock_dir`)."""
    c = p.get("control") or ""
    if c == "":
        return None
    if c == "keep":
        return ("keep",)
    if c == "lock":
        if not p.get("lock_dir"):
            raise K.KernelError(K.SWEEP_NO_DIRECTION)
        return ("lock", resolve_axis(state, p["lock_dir"])[1])
    raise K.KernelError("Unknown profile control")
def region_edge(state, ref):
    """One edge of a sketch region's boundary ({"kind": "region_edge", "region": region ref, "c": its middle}):
    the region's edge nearest that middle point."""
    face = resolve_regions(state, [ref["region"]])[0]
    c = np.asarray(ref["c"], float)
    best, best_d = None, 1e18
    for e in K.edges(face):
        d = float(np.linalg.norm(np.asarray(K.edge_info(e)["c"]) - c))
        if d < best_d:
            best, best_d = e, d
    lo, hi = K.bbox(face)
    if best is None or best_d > 0.05 * float(np.linalg.norm(np.asarray(hi) - np.asarray(lo))) + 1e-6:
        raise K.KernelError("An edge of the sketch region is missing")
    return best


def outline_face(state, ref):
    """The region or face an 'outline' curve ref is the boundary of."""
    if ref.get("of") == "region":
        return resolve_regions(state, [ref["ref"]])[0]
    return resolve(state, ref["ref"], "face")[1]


def run_sweep(state, f):
    from . import body_options as BO
    p = f["params"]
    surface = _surface_creation(p, "sweep", None)
    curve_labels = []
    thin = p.get("creation") == "thin" and _fork_thin(p)
    profs, thin_hist, thin_seeds = _body_profiles(state, p, f["id"], curve_labels)
    if not profs:
        raise K.KernelError("Select sketch curves to sweep" if surface
                            else "Select sketch curves or regions to sweep" if p.get("creation") == "thin"
                            else "Select a profile to sweep")
    if not p.get("path"):
        raise K.KernelError("Select the path to sweep along")
    path_wire = _path_wire(state, p["path"])
    if thin:
        _check_thin_sweep_bends(profs, path_wire)
    # profile control: the fork's ("" / keep / lock, _sweep_control) or upstream's (none / lock_direction /
    # lock_faces / guide, sweep_control); the kernel takes either form
    if p.get("control") in (None, "", "keep", "lock"):
        control = _sweep_control(state, p)
    else:
        control = sweep_control(state, p)
    body, hist = K.sweep(profs, path_wire, with_history=True, control=control)
    seeded = _curve_names(f["id"], profs, curve_labels) if surface and curve_labels else None
    named = name_feature(state, f["id"], _profile_names(state, p) + ([seeded] if seeded else []) + thin_seeds,
                         body, K._chain(thin_hist, hist) if thin else hist, "sweep")
    apply_body(state, body, _body_op(p, surface), f["id"], p.get("scope"), named)


# --------------------------------------------------------------------------- rib

RIB_OUTSIDE = "The rib must be entirely within the bounds of the part"


def _rib_chain(state, ref, extend, size):
    """One `sketch_chain` reference as the curves of a rib's centre line: (plane, [(id, curve)] in order,
    the chain's middle point and chord in sketch coordinates, the two ends of the lengthened chain).

    Only an open chain of lines and arcs. With `extend` the chain is lengthened at both ends by `size`
    along its tangents: an end line grows in place, an end arc gets a tangent line `<arc id>x0` / `x1`."""
    from . import sketch_ops
    sr = state.sketches.get(ref.get("sketch"))
    if sr is None or ref.get("entity") not in sr.sketch.entities:
        raise K.KernelError("Missing rib profile")
    sk = sr.sketch
    kinds_ok = ("line", "arc")
    if sk.entities[ref["entity"]]["type"] not in kinds_ok:
        raise K.KernelError("A rib profile is a chain of lines and arcs")
    chain, closed = sketch_ops._chain(sk, ref["entity"])
    if closed:
        raise K.KernelError("A rib profile must be an open chain")
    curves = {c["id"]: c for c in sk.curves()}
    rows = []                           # [id, curve, start, end, tangent at start, tangent at end], in travel order
    for eid, fwd in chain:
        e = sk.entities[eid]
        if e["type"] not in kinds_ok:
            raise K.KernelError("A rib profile is a chain of lines and arcs")
        a, b = np.array(sk.P(e["p1"]), float), np.array(sk.P(e["p2"]), float)
        curve = dict(curves[eid])
        if e["type"] == "line":
            ta = tb = (b - a) / np.linalg.norm(b - a)
        else:                           # an arc runs anticlockwise from p1 to p2
            c = np.array(sk.P(e["c"]), float)
            ra, rb = a - c, b - c
            ta = np.array([-ra[1], ra[0]]) / np.linalg.norm(ra)
            tb = np.array([-rb[1], rb[0]]) / np.linalg.norm(rb)
        if not fwd:
            a, b, ta, tb = b, a, -tb, -ta
        if e["type"] == "line":
            curve["p1"], curve["p2"] = a.tolist(), b.tolist()
        rows.append([eid, curve, a, b, ta, tb])
    mid_row = rows[len(rows) // 2]
    mid = np.array(mid_row[1]["pm"], float) if mid_row[1]["type"] == "arc" else (mid_row[2] + mid_row[3]) / 2
    chord = rows[-1][3] - rows[0][2]
    start, end = rows[0][2], rows[-1][3]
    out = [(r[0], r[1]) for r in rows]
    if extend:
        far0, far1 = start - rows[0][4] * size, end + rows[-1][5] * size
        for k, (row, pt, far) in enumerate(((rows[0], start, far0), (rows[-1], end, far1))):
            if row[1]["type"] == "line":
                row[1]["p1" if k == 0 else "p2"] = far.tolist()
            else:
                tail = {"type": "line", "id": f"{row[0]}x{k}",
                        "p1": (far if k == 0 else pt).tolist(), "p2": (pt if k == 0 else far).tolist()}
                out.insert(0, (tail["id"], tail)) if k == 0 else out.append((tail["id"], tail))
        start, end = far0, far1
    return sr.plane, out, mid, chord, (start, end)


def _rib_direction(part_shape, plane, mid, chord, size, flip):
    """The way a rib's sheet is swept, in world space: in the sketch plane, perpendicular to the chord, towards
    the part (the side whose ray from the chain's middle meets the part first); `flip` reverses it."""
    from OCP.BRepExtrema import BRepExtrema_DistShapeShape
    if np.linalg.norm(chord) < 1e-9:
        raise K.KernelError("The rib profile has no length")
    perp = np.array([-chord[1], chord[0]]) / np.linalg.norm(chord)

    def first_hit(d):
        def hit(t):
            seg = K.make_sketch_edges(plane, [{"type": "line", "p1": mid.tolist(), "p2": (mid + d * t).tolist()}])[0]
            ext = BRepExtrema_DistShapeShape(part_shape, seg)
            return ext.IsDone() and ext.Value() <= 1e-6
        if not hit(size):
            return None
        lo, hi = 0.0, size
        for _ in range(40):
            m = (lo + hi) / 2
            lo, hi = (lo, m) if hit(m) else (m, hi)
        return hi
    reached = [(t, d) for t, d in ((first_hit(d), d) for d in (perp, -perp)) if t is not None]
    d = min(reached, key=lambda x: x[0])[1] if reached else perp
    d3 = plane.xdir * d[0] + plane.ydir * d[1]
    return -d3 if flip else d3


def _shape_distance(a, b):
    from OCP.BRepExtrema import BRepExtrema_DistShapeShape
    ext = BRepExtrema_DistShapeShape(a, b)
    return ext.Value() if ext.IsDone() else 1e18


def _rib_sheet(plane, curves, d3, size, fid, outer_ends):
    """The sheet of a rib: every curve swept `size` along `d3`. Returns (faces, their NamedShape, the edges
    that bound the sheet away from the sketch curves: the far edges and, with `outer_ends` (the world points
    where a lengthened chain stops), the sheet's ends there).

    The names are keyed on the sketch entity id (docs/reference/element-naming.md, "Rib"): `<id>` the sheet
    face, `<id>t` its edge on the curve, `<id>b` the far edge, `<id>s0` and `<id>s1` the side edges at the
    curve's first and last vertex, `<id>v0`, `<id>v1` and `<id>w0`, `<id>w1` the vertices."""
    from OCP.BRepPrimAPI import BRepPrimAPI_MakePrism
    from OCP.TopAbs import TopAbs_VERTEX
    faces, made = [], []
    for eid, curve in curves:
        pairs = K.make_sketch_edges(plane, [curve], with_ids=True)
        if not pairs:
            raise K.KernelError("The rib profile has a zero-length piece")
        mk = BRepPrimAPI_MakePrism(pairs[0][1], K._vec(d3 * size))
        mk.Build()
        if not mk.IsDone():
            raise K.KernelError("Rib failed")
        faces.append(mk.Shape())
        made.append((eid, mk))
    comp = K.compound(faces)
    el = N._Elements(comp)
    labels, outer = {}, []

    def label(sub, text):
        key = el.key(sub)
        if key is not None:
            labels[key] = text

    for (eid, mk), face in zip(made, faces):
        base, far = mk.FirstShape(), mk.LastShape()
        label(face, eid)
        label(base, f"{eid}t")
        label(far, f"{eid}b")
        outer.append(far)
        for k, v in enumerate(K._sub_shapes(base, TopAbs_VERTEX)[:2]):
            label(v, f"{eid}v{k}")
            side = list(mk.Generated(v))
            if not side:
                continue
            label(side[0], f"{eid}s{k}")
            for w in K._sub_shapes(side[0], TopAbs_VERTEX):
                if not w.IsSame(v):
                    label(w, f"{eid}w{k}")
            vp = np.array(K.vertex_points(v)[0], float)
            if any(np.linalg.norm(vp - q) < 1e-6 for q in outer_ends):
                outer.append(side[0])
    return faces, N.seed(comp, fid, N.OP_SKETCH, labels), outer


def run_rib(state, f):
    """Rib, parallel to the sketch plane (docs/reference/element-naming.md, "Rib").

    Each chain's centre line is swept towards the part into a planar sheet, the sheet is thickened about the
    sketch plane into a slab, the slab is cut by the part, and the piece next to the chain is fused in."""
    p = f["params"]
    fid = f["id"]
    if p.get("mode", "parallel") != "parallel":
        raise K.KernelError("Only a rib parallel to the sketch plane is available")
    if not p.get("path"):
        raise K.KernelError("Select the sketch curves for the rib")
    pid = next((i for i in p.get("parts", []) if i in state.parts), None)
    if pid is None:
        raise K.KernelError("Select the part for the rib")
    t = float(p.get("thickness", 2.0))
    if t <= 1e-9:
        raise K.KernelError("Rib thickness must be positive")
    extend = bool(p.get("extend", True))
    for ref in p["path"]:
        part = state.parts[pid]
        size = _model_size(state) * 2 + 10
        plane, curves, mid, chord, ends2d = _rib_chain(state, ref, extend, size)
        d3 = _rib_direction(part.shape, plane, mid, chord, size, p.get("flip", False))
        stops = [plane.to_world(*q) for q in ends2d] if extend else []
        sheets, sheet_named, outer = _rib_sheet(plane, curves, d3, size, fid, stops)
        slab, hist = K.extrude(sheets, np.asarray(plane.normal, float), t, symmetric=True, with_history=True)
        if len(K.solids(slab)) != 1:
            raise K.KernelError("Rib failed")
        seed = plane.to_world(*mid) + d3 * max(size * 1e-5, 1e-4)
        try:
            piece, hist2, caps = K.keep_piece_from(slab, part.shape, seed, hist)
        except K.KernelError:
            raise K.KernelError(RIB_OUTSIDE) from None
        if _shape_distance(piece, K.compound(outer)) <= 1e-6:
            raise K.KernelError(RIB_OUTSIDE)
        roles = [(c, min(sheets, key=lambda s: _shape_distance(c, s)), "end") for c in caps]
        roles = [r for r in roles if sheet_named.name_of(r[1]) is not None]
        named = name_feature(state, fid, [sheet_named], piece, hist2, "extrude", roles=roles)
        apply_body(state, piece, "add" if p.get("merge", True) else "new", fid, [pid], named)

def sweep_control(state, p):
    """How a swept profile turns along the path (Sweep's 'Profile control')."""
    mode = p.get("control", "none")
    if mode == "lock_direction":
        ref = p.get("lock_dir") or {"kind": "std", "name": p.get("lock_std") or "Z"}
        return {"mode": mode, "dir": resolve_axis(state, ref)[1]}
    if mode == "lock_faces":
        fs = [resolve(state, r, "face")[1] for r in p.get("support", [])]
        if not fs:
            raise K.KernelError("Select the faces the path runs on")
        return {"mode": mode, "support": K.compound(fs)}
    if mode == "guide":
        if not p.get("guide"):
            raise K.KernelError("Select the guide curve")
        return {"mode": mode, "guide": _path_wire(state, p["guide"])}
    if mode not in [k for k, _label in K.SWEEP_CONTROLS]:
        raise K.KernelError("Unknown profile control")
    return {"mode": mode}


LOFT_CONDITIONS = [("none", "Default"), ("normal", "Normal to profile")]


def _loft_point(state, ref):
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeVertex
    q = resolve_point(state, ref)
    return BRepBuilderAPI_MakeVertex(K._pnt(q)).Vertex()


def _section_centre(sec):
    lo, hi = K.bbox(sec)
    return (np.asarray(lo, float) + np.asarray(hi, float)) / 2


def _with_end_conditions(p, sections, normals):
    """Onshape's start / end conditions, "Normal to profile": an extra copy of the end profile a little way out
    along its normal, so the loft leaves (or arrives at) that profile square to it. Magnitude: how far, as a share
    of the way to the next profile (1 = a tenth of it)."""
    out = list(sections)
    for which, idx, nxt in (("start", 0, 1), ("end", len(sections) - 1, len(sections) - 2)):
        if p.get(which + "_cond", "none") != "normal" or len(sections) < 2:
            continue
        sec, n = sections[idx], normals[idx]
        if sec.ShapeType() == K.TopAbs_VERTEX:
            raise K.KernelError("A point profile has no normal — use Default at that end")
        if n is None:
            pl = K.planar_face_plane(K.BRepBuilderAPI_MakeFace(K._caster("Wire")(sec), True).Face())
            if pl is None:
                raise K.KernelError("“Normal to profile” needs a flat profile at that end")
            n = np.asarray(pl.normal, float)
        n = np.asarray(n, float) / np.linalg.norm(n)
        gap = _section_centre(sections[nxt]) - _section_centre(sec)
        if float(gap @ n) < 0:
            n = -n
        reach = abs(float(gap @ n)) or float(np.linalg.norm(gap))
        m = float(p.get(which + "_mag", 1.0) or 0.0)
        if m <= 0:
            continue
        copy_ = K._caster("Wire")(K.translate(sec, n * reach * 0.1 * min(m, 5.0)))
        if which == "start":
            out.insert(1, copy_)
        else:
            out.insert(len(out) - 1, copy_)
    return out


def run_loft(state, f):
    """A loft; a Boundary surface (I7.9) is the same loft with the `front` marker, only its errors are reworded."""
    if front_kind(f) is None:
        return _run_loft(state, f)
    try:
        return _run_loft(state, f)
    except K.KernelError as e:
        raise K.KernelError(boundary_wording(str(e))) from e


def _run_loft(state, f):
    p = f["params"]
    if _loft_upstream(p):
        return _run_loft_ends(state, f)
    if _surface_creation(p, "loft", None):       # I7.8: a surface loft takes sketch curves and part edges
        return _run_loft_surface(state, f)
    profs, owners = [], []
    for item in p.get("profiles", []):
        if item["kind"] == "region":
            got = resolve_regions(state, [item["ref"]], f["id"])
            profs += got
            owners += [None] * len(got)
        elif item["kind"] in ("vertex", "sketch"):      # a point profile (I7.7): a model vertex or a sketch point
            profs.append(K.make_vertex(_axis_point(state, item["kind"], item["ref"])))
            owners.append(None)
        else:
            pid, face = resolve(state, item["ref"], "face")
            profs.append(face)
            owners.append(pid)
    point = any(K.is_vertex(x) for x in profs)
    start = _loft_end(state, p.get("start"), profs[0] if profs and not K.is_vertex(profs[0]) else None,
                      owners[0] if owners else None)
    end = _loft_end(state, p.get("end"), profs[-1] if profs and not K.is_vertex(profs[-1]) else None,
                    owners[-1] if owners else None)
    guides = [g for g in (p.get("guides") or []) if g]
    closed = bool(p.get("closed"))
    if closed or point:                          # I7.7: the legacy maker only
        what = "A closed loft" if closed else "A point profile"
        if start is not None or end is not None:
            raise K.KernelError(f"{what} and end conditions cannot be combined yet")
        if guides:
            raise K.KernelError(f"{what} and guides cannot be combined yet")
        body, hist = K.loft(profs, p.get("ruled", False), with_history=True, closed=closed)
        named = name_feature(state, f["id"], _loft_names(state, p), body, hist, "loft")
        apply_body(state, body, p.get("op", "add"), f["id"], p.get("scope"), named)
        return
    if guides:                                   # the network route (I7.3), OpenCascade 8.0 only
        if start is not None or end is not None:
            raise K.KernelError("Guides and end conditions cannot be combined yet")
        if p.get("ruled"):
            raise K.KernelError("Guides need a smooth loft — untick Straight sides (ruled)")
        body, hist = K.loft_network(profs, _loft_guides(state, guides), with_history=True)
    elif start is None and end is None:          # no new option: the legacy route, exactly as before I7.2
        body, hist = K.loft(profs, p.get("ruled", False), with_history=True)
    else:
        if p.get("ruled"):
            raise K.KernelError("End conditions need a smooth loft — untick Straight sides (ruled)")
        body, hist = K.loft_skin(profs, start, end, with_history=True)
    named = name_feature(state, f["id"], _loft_names(state, p), body, hist, "loft")
    apply_body(state, body, p.get("op", "add"), f["id"], p.get("scope"), named)


def _loft_curve_wires(state, refs, labels):
    """One wire per curve chain of a surface loft's `curves`, in pick order (`_curve_wires` for each
    reference in turn; a chain picked twice is used once). `labels` receives (label, edge) of sketch curves."""
    seen, out = set(), []
    for r in refs:
        key, _es = _ref_edges(state, r)
        if key is not None and key in seen:
            continue
        seen.add(key)
        out += _curve_wires(state, [r], labels)
    return out


def _run_loft_surface(state, f):
    """A loft as a surface (`creation` "surface", I7.8): the `curves` (sketch chains and part edges, open or
    closed) are the profiles in pick order. Takes three routes: no guides, ThruSections with no solid
    (`ruled`, and `closed` with three or more curves, work as on a solid loft); two or more `guides`,
    one Gordon face from `K.network_surface` on OpenCascade 8.0 (open curves, not ruled, not closed). End
    conditions are refused. The result is the shell as the kernel built it: `apply_body` sews it on Add,
    which keeps the face names that sewing here would lose."""
    p = f["params"]
    for end in ("start", "end"):
        if isinstance(p.get(end), dict) and p[end].get("cond"):
            raise K.KernelError("A surface loft takes no end conditions")
    guides = [g for g in (p.get("guides") or []) if g]
    closed = bool(p.get("closed"))
    refs = p.get("curves") or []
    if not refs:
        raise K.KernelError("Select sketch curves to loft")
    if guides and len(guides) < 2:
        raise K.KernelError("Add a second guide: a surface loft with guides needs at least two")
    if guides and closed:
        raise K.KernelError("A closed surface loft and guides cannot be combined yet")
    if guides and p.get("ruled"):
        raise K.KernelError("Guides need a smooth loft — untick Straight sides (ruled)")
    curve_labels = []
    wires = _loft_curve_wires(state, refs, curve_labels)
    if len(wires) < 2:
        raise K.KernelError("Select at least two profiles, in order")
    if guides:
        body, hist = K.loft_surface_network(wires, _loft_guides(state, guides), with_history=True)
    else:
        body, hist = K.loft_surface(wires, p.get("ruled", False), closed, with_history=True)
    seeded = _curve_names(f["id"], wires, curve_labels)
    parts = [{"part": r["edge"].get("part")} for r in refs if r.get("kind") == "edge" and isinstance(r.get("edge"), dict)]
    named = name_feature(state, f["id"], _profile_names(state, {"creation": "surface", "curves": refs, "faces": parts})
                         + ([seeded] if seeded else []), body, hist, "loft")
    apply_body(state, body, p.get("op", "add"), f["id"], p.get("scope"), named)


def _loft_end(state, c, profile=None, owner=None):
    """A loft's `start` or `end` param as `K.loft_skin` takes it: None when there is no condition (a
    missing key, {} and {"cond": ""} alike), else {"cond", "mag"} with the magnitude evaluated.
    Match tangent adds "faces": its `faces` references resolved, or, with none picked and a `profile`
    face picked from part `owner`, the faces of that part that share the profile's outer edges."""
    if not isinstance(c, dict) or not c.get("cond"):
        return None
    out = {"cond": c["cond"], "mag": _loft_mag(state, c)}
    if c["cond"] == "match_tangent":
        faces = [resolve(state, r, "face")[1] for r in c.get("faces") or []]
        out["faces"] = faces or _loft_adjacent(state, profile, owner)
    return out


def _loft_adjacent(state, profile, owner):
    """The faces of part `owner` that share an edge of `profile`'s outer wire (Match tangent's default)."""
    from OCP.BRepTools import BRepTools
    if profile is None or owner not in state.parts:
        return []
    rim = K.edges(BRepTools.OuterWire_s(profile))
    return [f for f in K.faces(state.parts[owner].shape)
            if not f.IsSame(profile) and any(e.IsSame(r) for e in K.edges(f) for r in rim)]


def _loft_mag(state, c):
    mag = c.get("mag", 1.0)
    if isinstance(mag, str):
        val = parse_number(mag, variables=state.vars)
        if val is None:
            bad = [n for n in var_names(mag) if n not in state.vars]
            raise K.KernelError(f"Unknown variable #{bad[0]}" if bad else f"Can't read '{mag}'")
        mag = val
    return float(mag)


def _loft_guides(state, guides):
    """A loft's `guides` param (one list of path refs per guide, as a sweep's `path`) as one wire each."""
    out = []
    for n, refs in enumerate(guides, 1):
        try:
            out.append(_path_wire(state, refs))
        except K.KernelError as exc:
            msg = f"Missing loft guide {n}" if str(exc) == "Missing sweep path" else f"Guide {n}: {exc}"
            raise K.KernelError(msg) from None
    return out


def _loft_names(state, p):
    """What `_profile_names` gives a sweep, for a loft's profile list: the sketch of each region
    profile and the part each face profile was picked from."""
    regions, faces = [], []
    for item in p.get("profiles", []):
        if item["kind"] == "region":
            regions.append(item["ref"])
        elif item["kind"] == "sketch":           # a sketch point names nothing: its sketch is no input
            continue
        else:
            faces.append({"part": item["ref"].get("part")})
    return _profile_names(state, {"regions": regions, "faces": faces})


def _loft_upstream(p) -> bool:
    """Does a Loft use one of upstream's options (a curve or path profile, a path, start / end conditions by
    `start_cond` / `end_cond` alone, a body_options thin wall, a surface lofted from picked profiles rather than
    the fork's `curves`)? Those are built by `_run_loft_ends`; the rest by the fork's loft, which names its faces."""
    c = p.get("creation", "solid")
    # the fork dialog holds its `start` / `end` dicts as flat start_cond, start_mag, start_faces while a loft is
    # edited (dialog_schema._loft_unfold): with those markers there, the flat conditions are the fork's own
    fork_ends = any(k in p for k in ("start_faces", "end_faces")) or any(isinstance(p.get(k), dict)
                                                                         for k in ("start", "end"))
    return bool(any(it.get("kind") == "path" for it in p.get("profiles", []))
                or p.get("path")
                or (not fork_ends
                    and any(p.get(k, "none") not in (None, "", "none") for k in ("start_cond", "end_cond")))
                or (c == "thin" and not _fork_thin(p))
                or (c == "surface" and not p.get("curves") and p.get("profiles")))


def _run_loft_ends(state, f):
    """Upstream's Loft (v3.4): profiles of any kind (regions, faces, curves, points), along a path, Normal to
    profile start / end conditions, thin walls and surfaces. Built without one kernel history, so its faces get
    no history names (name_feature with no history): picks on them are matched by signature."""
    from . import body_options as BO
    from OCP.BRepTools import BRepTools
    p = f["params"]
    profs, normals = [], []                           # faces (regions / faces), wires (curves) or vertices (points)
    for item in p.get("profiles", []):
        ref = item["ref"]
        if item["kind"] == "region":
            got = resolve_regions(state, [ref])
        elif item["kind"] == "path":
            got = [_path_wire(state, [ref])]
        elif item["kind"] == "vertex":
            got = [_loft_point(state, ref)]
        else:
            got = [resolve(state, ref, "face")[1]]
        sk = state.sketches.get(ref.get("sketch")) if isinstance(ref, dict) and item["kind"] != "vertex" else None
        profs += got
        normals += [np.asarray(sk.plane.normal, float) if sk else None] * len(got)
    c = BO.creation(p)
    path = _path_wire(state, p["path"]) if p.get("path") else None
    ruled = p.get("ruled", False)
    points = any(x.ShapeType() == K.TopAbs_VERTEX for x in profs)
    conds = any(p.get(k, "none") != "none" for k in ("start_cond", "end_cond"))
    if (points or conds) and path is not None:
        raise K.KernelError("Points and start / end conditions don't go with a path — clear the path")
    wires = [BRepTools.OuterWire_s(x) if x.ShapeType() == 4 else x for x in profs]
    for i, x in enumerate(profs):
        if x.ShapeType() == 4 and normals[i] is None:
            pl = K.planar_face_plane(x)
            normals[i] = np.asarray(pl.normal, float) if pl is not None else None
    if conds:
        wires = _with_end_conditions(p, wires, normals)
    if c == "solid" and path is None and not points and not conds and all(x.ShapeType() == 4 for x in profs):
        body = K.loft(profs, ruled)                       # as before
    elif c == "solid":
        body = K.loft_wires(wires, True, ruled, path)
    elif c == "surface":
        body = K.loft_wires(wires, False, ruled, path)
    else:                                             # thin: loft the wall's outer outlines, less the inner ones
        if points:
            raise K.KernelError("A thin loft can't go to a point — use Solid or Surface")
        if conds:
            raise K.KernelError("Start / end conditions work on Solid and Surface lofts")
        rings = [BO.thin_outlines(w, p.get("thickness", 2.0), p.get("thin_side", "mid"), nrm,
                                  p.get("thickness2", p.get("thickness", 2.0))) for w, nrm in zip(wires, normals)]
        if len({inner is None for _o, inner in rings}) > 1:
            raise K.KernelError("Thin loft profiles must be all closed or all open")
        body = K.loft_wires([o for o, _i in rings], True, ruled, path)
        if rings[0][1] is not None:
            body = K.cut(body, K.loft_wires([i for _o, i in rings], True, ruled, path))
    op = ("add" if p.get("surface_op") == "add" else "new") if c == "surface" else p.get("op", "add")
    named = name_feature(state, f["id"], _loft_names(state, dict(p, profiles=[it for it in p.get("profiles", [])
                                                                             if it["kind"] != "path"])),
                         body, None, "loft")
    apply_body(state, body, op, f["id"], p.get("scope"), named)


def run_draft(state, f):
    p = f["params"]
    groups = _group_by_part(state, p.get("faces", []), "face")
    if not groups:
        raise K.KernelError("Select faces to draft")
    neutral = resolve_plane(state, p.get("neutral") or {"kind": "std", "name": "Top"})
    pull = -neutral.normal if p.get("flip") else neutral.normal
    for pid, fs in groups.items():
        part = state.parts[pid]
        res, hist = K.draft(part.shape, fs, pull, float(p.get("angle", 3)), neutral, with_history=True)
        named = name_feature(state, f["id"], [pid], res, hist, "draft")
        state.parts[pid] = Part(pid, part.name, res, part.color)
        state.set_named(pid, named)


def split_tools(p):
    """The Split feature's cutting tools: [{"kind": plane|face|path|surface, "ref", "both", "flip", "trim"}].
    A surface tool's ref is a surface part's id; a face tool's "trim" (default false) passes the face as it is
    instead of extending it. Splits made before 2.0 had one plane and a "keep" choice; they read as one tool."""
    tools = p.get("tools")
    if tools:
        return tools
    if p.get("plane") is not None:
        keep = p.get("keep", "both")
        return [{"kind": "plane", "ref": p["plane"], "both": keep == "both", "flip": keep == "back"}]
    return []


def split_tool_shape(state, tool, around, size, trim=False):
    """The surface a Split tool cuts with, made big enough to go right through (a surface part, or a face
    with Trim to face boundaries — the feature's `trim` or the tool's own — is used as it is)."""
    kind, ref = tool["kind"], tool["ref"]
    if kind == "plane":
        return K.plane_face(resolve_plane(state, ref), around, size)
    if kind == "part":
        # a whole part as the tool (#102): a surface body — even one inside the part, or hidden — or a solid,
        # which cuts with its faces. A one-face surface is extended to cut right through unless Trim is ticked.
        if ref not in state.parts:
            raise K.KernelError("A part picked to split with is gone — pick it again")
        shp = state.parts[ref].shape
        fs = K.faces(shp)
        if not fs:
            raise K.KernelError("That part has no faces to split with")
        if len(fs) == 1 and not K.solids(shp) and not trim:
            return K.extended_face(fs[0], size)
        return shp
    if kind == "face":
        face = resolve(state, ref, "face")[1]
        return face if trim or tool.get("trim") else K.extended_face(face, size)
    if kind == "surface":
        part = state.parts.get(ref)
        if part is None:
            raise K.KernelError("The surface to split with is gone - pick it again")
        if not K.is_surface(part.shape):
            raise K.KernelError(f"{part.name} is a solid - pick a surface part, or one of its faces")
        return part.shape
    if kind == "path":
        if ref.get("kind") != "sketch_chain":
            raise K.KernelError("To split along a curve, pick a sketch curve (it is pushed out both ways "
                                "into a cutting surface)")
        from OCP.BRepPrimAPI import BRepPrimAPI_MakePrism
        wire = _path_wire(state, [ref])
        n = np.asarray(state.sketches[ref["sketch"]].plane.normal, float)
        wire = K.translate(wire, -n * size)
        return BRepPrimAPI_MakePrism(wire, K._vec(n * 2 * size)).Shape()
    raise K.KernelError("Pick planes, faces, sketch curves or surfaces to split with")


SPLIT_TYPES = [("part", "Part"), ("face", "Face")]


def run_split(state, f):
    """Part split: cut parts or surfaces with any number of planes, faces (flat or curved — extended to cut right
    through, unless Trim to face boundaries), surface parts (as they are), whole parts (#102) or sketch curves
    (pushed out into a surface). Each tool keeps both sides, or only the side its arrow points to. The fork's
    surface tools go unless keep_tools; surface parts whose faces were upstream tools go only with keep_tools off.
    Face split (#86): the picked faces are divided where the tools cross them; the part stays one part."""
    p = f["params"]
    if p.get("type", "part") == "face":
        _split_faces(state, p)
        return
    tools = split_tools(p)
    if not tools:
        raise K.KernelError("Pick planes, faces, surfaces or sketch curves to split with")
    # the dialog saves any part pick as the fork's "surface" tool; one that names a solid is upstream's whole-part
    # tool (#102): it cuts with its faces and is never removed
    tools = [dict(t, kind="part") if t["kind"] == "surface" and t["ref"] in state.parts
             and K.solids(state.parts[t["ref"]].shape) else t for t in tools]
    tool_parts = {t["ref"] for t in tools if t["kind"] == "surface"}
    ids = [i for i in _selected_parts(state, p) if i not in tool_parts]
    if not ids:
        raise K.KernelError("Select parts")
    if any(t["kind"] == "part" and t["ref"] in ids for t in tools):
        raise K.KernelError("A part can't split itself — take it out of the parts to split or the tools")
    lo, hi = np.full(3, 1e18), np.full(3, -1e18)
    for pid in ids:
        a, b = K.bbox(state.parts[pid].shape)
        lo, hi = np.minimum(lo, a), np.maximum(hi, b)
    size = float(np.linalg.norm(hi - lo)) * 2 + 10
    around = (lo + hi) / 2
    trim = bool(p.get("trim"))
    shapes = [split_tool_shape(state, t, around, size, trim) for t in tools]
    all_both = all(t.get("both", True) for t in tools)
    bounded = any(t["kind"] == "surface" or (t["kind"] == "face" and t.get("trim")) for t in tools)
    done = []
    for pid in ids:
        part = state.parts[pid]
        pieces, hist = K.split_with(part.shape, shapes, with_history=True)
        if len(pieces) < 2 and all_both:
            continue                       # this part is missed; the feature fails only if every part is
        for t, sh in zip(tools, shapes):
            if t.get("both", True):
                continue
            want = -1.0 if t.get("flip") else 1.0
            pieces = [pc for pc in pieces if K.piece_side(pc, sh) * want > 0]
        if not pieces:
            raise K.KernelError("Nothing is left — every piece is on a side that isn't kept (flip an arrow)")
        done.append((pid, part, pieces, hist))
    if not done:
        if bounded:
            raise K.KernelError("The surface must pass completely through the part - make it larger, or pick "
                                "one of its faces to use the extended face")
        raise K.KernelError("The splitting surfaces don't cut through the part" +
                            (" — untick Trim to face boundaries, or pick a bigger face" if trim else ""))
    for pid, part, pieces, hist in done:
        whole = K.compound(pieces) if len(pieces) > 1 else pieces[0]
        if len(pieces) > 1 and K.is_surface(part.shape):
            # a surface that is split stays one surface part, its faces divided (upstream); the faces are the
            # splitter's own, so the history still names them
            whole = K.TopoDS_Shell()
            K.BRep_Builder().MakeShell(whole)
            for fc in (x for pc in pieces for x in K.faces(pc)):
                K.BRep_Builder().Add(whole, fc)
        # the splitter's pieces are named together; set_part_shape gives each piece the names of its own
        # elements. The first tool keeps the label "cut" a one-plane split always had; the rest are numbered.
        # A surface part brings its own names, so the cut faces keep them when the surface is edited.
        tool_names = [(state.named(t["ref"]) if t["kind"] in ("surface", "part") else None)
                      or _tool_names(state, f["id"], sh, "cut" if i == 0 else f"cut{i + 1}")
                      for i, (t, sh) in enumerate(zip(tools, shapes))]
        named = name_feature(state, f["id"], [pid] + tool_names, whole, hist, "split")
        set_part_shape(state, part, whole, named)
    if not p.get("keep_tools"):
        for i in tool_parts:                      # as run_delete_part does, once per part
            state.parts.pop(i, None)
            state.names.pop(i, None)
            state.sheet.pop(i, None)
    if not p.get("keep_tools", True):
        # Onshape's Keep tools off: a surface whose faces did the cutting is used up (solid parts are never removed)
        for t in tools:
            owner = t["ref"].get("part") if t["kind"] == "face" and isinstance(t["ref"], dict) else None
            if t["kind"] == "part":
                owner = t["ref"]
            if owner in state.parts and owner not in ids and not K.solids(state.parts[owner].shape):
                del state.parts[owner]
                state.names.pop(owner, None)


def _split_faces(state, p):
    """Face split: each picked face is divided along the curves where the tools (planes, faces, sketch curves)
    cross it. The part keeps its shape; it just has more faces to pick (for a draft, a colour, a mate …)."""
    refs = p.get("faces") or []
    if not refs:
        raise K.KernelError("Pick the faces to split")
    tools = split_tools(p)
    if not tools:
        raise K.KernelError("Pick planes, faces or sketch curves to split the faces with")
    groups = _group_by_part(state, refs, "face")
    lo, hi = np.full(3, 1e18), np.full(3, -1e18)
    for pid in groups:
        a, b = K.bbox(state.parts[pid].shape)
        lo, hi = np.minimum(lo, a), np.maximum(hi, b)
    size = float(np.linalg.norm(hi - lo)) * 2 + 10
    shapes = [split_tool_shape(state, t, (lo + hi) / 2, size, bool(p.get("trim"))) for t in tools]
    for pid, fs in groups.items():
        part = state.parts[pid]
        out = K.split_faces(part.shape, fs, shapes)
        if out is None:
            raise K.KernelError("The tools don't cross the picked faces")
        set_part_shape(state, part, out)


def inline_connector(state, mc):
    """The frame of a mate connector made inside another feature's dialog (#67, Onshape's implicit mate
    connector): mc is {"on": {"kind", "ref"}, "point": k, "flip": bool}, as a Mate connector feature's params."""
    from . import mate_connectors as MC
    if not mc or not mc.get("on"):
        raise K.KernelError("Pick a face, edge or vertex for the new mate connector")
    return MC.build(state, mc)


MOVE_TYPES = [("line", "Translate by line"), ("distance", "Translate by distance"), ("xyz", "Translate by XYZ"),
              ("mates", "Transform by mate connectors"), ("rotate", "Rotate"), ("copy", "Copy in place"),
              ("scale", "Scale"), ("points", "Translate from point to point")]


def _axis_segment(state, ref):
    """The two ends of a straight edge or sketch line picked as an axis (None for a world axis or a round edge)."""
    kind = (ref or {}).get("kind")
    if kind == "sketch_line":
        sk = state.sketches.get(ref["sketch"])
        if sk is None or ref["line"] not in sk.sketch.entities:
            raise K.KernelError("Missing line")
        e = sk.sketch.entities[ref["line"]]
        return (np.asarray(sk.plane.to_world(*sk.sketch.points[e["p1"]]), float),
                np.asarray(sk.plane.to_world(*sk.sketch.points[e["p2"]]), float))
    if kind == "edge":
        _, e = resolve(state, ref["edge"], "edge")
        info = K.edge_info(e)
        if "p0" in info:
            return np.asarray(info["p0"], float), np.asarray(info["p1"], float)
    return None


def move_function(state, p):
    """What a Transform (Move) feature does to each part, as a function shape -> moved shape. Its types follow
    Onshape's Transform: by XYZ (and an optional turn, as files before 2.5 had), by a line's length and direction,
    by a distance along a direction, from one point to another, a rotation, one mate connector onto another, or a
    uniform scale."""
    t = p.get("type", "xyz")
    flip = -1.0 if p.get("flip") else 1.0
    if t == "line":
        seg = _axis_segment(state, p.get("axis"))
        if seg is None and p.get("from_point") and p.get("to_point"):      # or two points standing for the line
            seg = (resolve_point(state, p["from_point"]), resolve_point(state, p["to_point"]))
        if seg is None:
            raise K.KernelError("Pick a straight edge or sketch line to move along (it moves by its length), or "
                                "two points")
        v = (seg[1] - seg[0]) * flip
        return lambda s_: K.translate(s_, v)
    if t == "distance":
        _a, d = resolve_axis(state, p.get("axis") or {"kind": "std", "name": "X"})
        v = np.asarray(d, float) * float(p.get("distance", 0) or 0) * flip
        return lambda s_: K.translate(s_, v)
    if t == "points":
        a, b = p.get("from_point"), p.get("to_point")
        if not a or not b:
            raise K.KernelError("Pick the point to move from and the point to move to")
        v = resolve_point(state, b) - resolve_point(state, a)
        return lambda s_: K.translate(s_, v)
    if t == "rotate":
        a, d = resolve_axis(state, p.get("axis") or {"kind": "std", "name": "Z"})
        ang = float(p.get("rotate", 0) or 0) * flip
        return lambda s_: K.transform(s_, (0, 0, 0), a, d, ang)
    if t == "mates":
        from . import mate_connectors as MC
        new = p.get("new_mc") or {}
        fa, fb = [inline_connector(state, new.get(k)) if p.get(k) == "new" else connector_frame(state, p.get(k))
                  for k in ("from_mc", "to_mc")]
        if fa is None or fb is None:
            raise K.KernelError("Choose the mate connector to move from and the one to move to (add them with "
                                "Mate connector first)")
        if p.get("flip"):                          # land the other way up: Z against Z
            fb = dict(fb, z=[-float(x) for x in fb["z"]], y=[-float(x) for x in fb["y"]])
        return MC.move_between(fa, fb)
    if t == "copy":
        return lambda s_: s_
    if t == "scale":
        k = float(p.get("scale", 1) or 0)
        if k <= 0:
            raise K.KernelError("The scale must be more than 0")
        pt = p.get("about")
        return lambda s_: K.scale(s_, resolve_point(state, pt) if pt else np.zeros(3), k)
    v = (float(p.get("dx", 0)), float(p.get("dy", 0)), float(p.get("dz", 0)))
    ang = float(p.get("rotate", 0))
    a, d = (np.zeros(3), np.array([0, 0, 1.0]))
    if abs(ang) > 1e-12:
        a, d = resolve_axis(state, p.get("axis") or {"kind": "std", "name": "Z"})
    sc = float(p.get("scale", 1))                  # the fork's uniform scale about `center` (Move, I2.x)
    if sc != 1.0:
        if not sc > 0:
            raise K.KernelError("The scale must be more than 0")
        c = tuple(resolve_point(state, p["center"])) if p.get("center") else (0.0, 0.0, 0.0)
        return lambda s_: K.transform(s_, v, a, d, ang, scale=sc, scale_center=c)
    return lambda s_: K.transform(s_, v, a, d, ang)


def _rigid_matrix(move):
    """The 4x4 rigid motion a shape function makes (found by moving four points through it), or None if it isn't
    one (a scale)."""
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeVertex
    from OCP.gp import gp_Pnt
    got = []
    for q in ((0, 0, 0), (1, 0, 0), (0, 1, 0), (0, 0, 1)):
        pts = K.vertex_points(move(BRepBuilderAPI_MakeVertex(gp_Pnt(*q)).Vertex()))
        if len(pts) != 1:
            return None
        got.append(np.asarray(pts[0], float))
    o = got[0]
    R = np.column_stack([got[1] - o, got[2] - o, got[3] - o])
    if not np.allclose(R.T @ R, np.eye(3), atol=1e-9) or np.linalg.det(R) < 0:
        return None
    M = np.eye(4)
    M[:3, :3], M[:3, 3] = R, o
    return M


def _moved_sheet(model, M):
    """A sheet metal part's model after the part is moved rigidly by M: its panels (and where its flat pattern
    lies) move with it. None for a motion that isn't rigid — the part is then plain solid geometry, and sheet
    metal features on it say so instead of building from where the sheet used to be."""
    if model is None or M is None:
        return None
    m = model.copy()
    for panel in m.panels:
        panel["fold"] = M @ np.asarray(panel["fold"], float)
        panel["flat"] = M @ np.asarray(panel["flat"], float)
    return m


def _move_spec(state, p):
    """A Transform as one K.transform call, (translation, axis point, axis direction, angle, scale, scale centre),
    so the moved part is named through the transform's history; None for Transform by mate connectors, which
    move_function builds. Covers upstream's types (#67 and before) and the fork's XYZ with a uniform `scale` about
    `center` (I2.x)."""
    t = p.get("type", "xyz")
    flip = -1.0 if p.get("flip") else 1.0
    zero, z = np.zeros(3), np.array([0, 0, 1.0])
    if t in ("line", "distance", "points"):
        moved = move_function(state, p)(K.make_vertex(zero))
        v = np.asarray(K.vertex_points(moved)[0], float)
        return v, zero, z, 0.0, 1.0, (0.0, 0.0, 0.0)
    if t == "rotate":
        a, d = resolve_axis(state, p.get("axis") or {"kind": "std", "name": "Z"})
        return zero, a, d, float(p.get("rotate", 0) or 0) * flip, 1.0, (0.0, 0.0, 0.0)
    if t == "copy":
        return zero, zero, z, 0.0, 1.0, (0.0, 0.0, 0.0)
    if t == "scale":
        k = float(p.get("scale", 1) or 0)
        if k <= 0:
            raise K.KernelError("The scale must be more than 0")
        pt = p.get("about")
        return zero, zero, z, 0.0, k, tuple(resolve_point(state, pt)) if pt else (0.0, 0.0, 0.0)
    if t == "mates":
        return None
    v = (float(p.get("dx", 0)), float(p.get("dy", 0)), float(p.get("dz", 0)))
    ang = float(p.get("rotate", 0))
    a, d = zero, z
    if abs(ang) > 1e-12:
        a, d = resolve_axis(state, p.get("axis") or {"kind": "std", "name": "Z"})
    sc, c = float(p.get("scale", 1)), (0.0, 0.0, 0.0)
    if not sc > 0:
        raise K.KernelError("The scale must be more than 0")
    if sc != 1.0 and p.get("center"):
        c = tuple(resolve_point(state, p["center"]))
    return v, a, d, ang, sc, c


def _carried_names(state, pid, moved):
    """The part's names on `moved`, a copy of it moved by a transform that keeps its sub-shape order (a Transform
    by mate connectors has no history to name through). None when the part has no names."""
    nm = state.named(pid)
    if nm is None:
        return None
    out = N.NamedShape(moved, dict(nm.names))
    out.stamped_from = nm.stamped_from
    return out


def run_move(state, f):
    p = f["params"]
    ids = _selected_parts(state, p)
    move = move_function(state, p)
    spec = _move_spec(state, p)
    M = _rigid_matrix(move) if any(pid in state.sheet for pid in ids) else None
    for pid in ids:
        part = state.parts[pid]
        if spec is None:
            moved = move(part.shape)
            named = _carried_names(state, pid, moved)
        else:
            v, a, d, ang, sc, c = spec
            if sc == 1.0:
                moved, hist = K.transform(part.shape, v, a, d, ang, with_history=True)
            else:
                moved, hist = K.transform(part.shape, v, a, d, ang, with_history=True, scale=sc, scale_center=c)
            named = name_feature(state, f["id"], [pid], moved, hist, "move")
        sheet = _moved_sheet(state.sheet.get(pid), M)
        if p.get("copy") or p.get("type") == "copy":
            np_ = state.new_part(moved, f["id"], part.color)
            state.parts[np_.id] = Part(np_.id, part.name + " (copy)", moved, part.color, part.face_colors)
            state.set_named(np_.id, named)
            if sheet is not None:
                state.sheet[np_.id] = sheet          # a copy of a sheet metal part is sheet metal too
            if pid in state.frames:                  # and a copy of a frame segment is a frame segment
                from . import frames as FR
                FR.carry(state, pid, part.shape, np_.id, move)
        else:
            state.parts[pid] = Part(pid, part.name, moved, part.color, part.face_colors)
            state.set_named(pid, named)
            if pid in state.frames:                  # its frame record (axis, cut length) moves with it
                from . import frames as FR
                FR.carry(state, pid, part.shape, pid, move)
            if sheet is not None:
                state.sheet[pid] = sheet
            else:
                state.sheet.pop(pid, None)


def run_sm_base(state, f):
    """Sheet metal from sketch regions: a flat sheet of the given thickness (one part per region)."""
    from . import sheetmetal as SM
    p = f["params"]
    regions = resolve_regions(state, p.get("regions", []), f["id"])
    if not regions:
        raise K.KernelError("Select the sketch region(s) for the sheet")
    t, r, k = float(p.get("thickness", 1.5)), float(p.get("radius", 1.5)), float(p.get("k", 0.44))
    if t <= 0:
        raise K.KernelError("The thickness must be more than 0")
    if not (0 < k <= 1):
        raise K.KernelError("The K-factor is between 0 and 1 (0.44 suits most steel and aluminium)")
    plane = state.sketches[p["regions"][0]["sketch"]].plane
    for face in regions:
        solid, model, hist = SM.make_base(face, plane, t, r, k, bool(p.get("flip")),
                                          "rect" if p.get("relief", True) else "none",
                                          float(p.get("relief_scale", 1.5)), with_history=True)
        # a sheet is a prism of the region: named like an extrude from the sketch's names
        named = name_feature(state, f["id"], _profile_names(state, p), solid, hist, "extrude")
        part = state.new_part(solid, f["id"])
        state.set_named(part.id, named)
        state.sheet[part.id] = model


def _sheet_edges(state, refs, what):
    """For each picked edge: (part id, its sheet model, panel, a, b, outward) — the panel edge it is."""
    if not refs:
        raise K.KernelError(f"Pick the edges to put {what} on")
    lo, hi = np.full(3, 1e18), np.full(3, -1e18)
    for part in state.parts.values():
        a, b = K.bbox(part.shape)
        lo, hi = np.minimum(lo, a), np.maximum(hi, b)
    scale = max(float(np.linalg.norm(hi - lo)), 1e-6)
    for ref in refs:
        pid = ref.get("part")
        if pid not in state.sheet:
            pid = next(iter(state.sheet), None) if len(state.sheet) == 1 else pid
        model = state.sheet.get(pid)
        if model is None or pid not in state.parts:
            raise K.KernelError(f"{what.capitalize()} go on sheet metal parts — make the part with Sheet metal first")
        panel, a, b, o = model.find_edge(ref, scale)
        yield pid, model, panel, a, b, o


def run_sm_hem(state, f):
    """Hems: fold the chosen edges right back over the sheet (180°)."""
    from . import sheetmetal as SM
    p = f["params"]
    for pid, model, panel, a, b, o in list(_sheet_edges(state, p.get("edges", []), "hems")):
        part = state.parts[pid]
        shape, model, hist, seeds = SM.add_hem(part.shape, state.sheet[pid], panel, a, b, o,
                                               float(p.get("length", 10)),
                                               float(p["radius"]) if p.get("own_radius") else None,
                                               bool(p.get("down")), f["id"], with_history=True)
        named = name_feature(state, f["id"], [pid] + seeds, shape, hist, "fuse", stamp=False)   # as run_sm_flange
        state.parts[pid] = Part(pid, part.name, shape, part.color)
        state.set_named(pid, named)
        state.sheet[pid] = model


def run_sm_jog(state, f):
    """Jogs: from the chosen edges the sheet steps up (or down) and carries on parallel."""
    from . import sheetmetal as SM
    p = f["params"]
    for pid, model, panel, a, b, o in list(_sheet_edges(state, p.get("edges", []), "jogs")):
        part = state.parts[pid]
        shape, model, steps = SM.add_jog(part.shape, state.sheet[pid], panel, a, b, o, float(p.get("offset", 10)),
                                         float(p.get("length", 20)),
                                         float(p["radius"]) if p.get("own_radius") else None,
                                         bool(p.get("down")), f["id"], with_history=True)
        named = state.named(pid)
        for step_shape, hist, seeds in steps:      # two flanges, named one after the other (as run_sm_flange)
            named = name_feature(state, f["id"], [named] + seeds, step_shape, hist, "fuse", stamp=False)
        state.parts[pid] = Part(pid, part.name, shape, part.color)
        state.set_named(pid, named)
        state.sheet[pid] = model


def run_sm_tab(state, f):
    """Tabs: more sheet in a panel's plane, from sketch regions drawn on its face."""
    from . import sheetmetal as SM
    p = f["params"]
    regions = resolve_regions(state, p.get("regions", []))
    if not regions:
        raise K.KernelError("Pick the sketch region(s) for the tab, drawn on a sheet metal face")
    for face in regions:
        done = False
        for pid, model in list(state.sheet.items()):
            try:
                shape, model, hist, seeds = SM.add_tab(state.parts[pid].shape, model, face, f["id"],
                                                       with_history=True)
            except K.KernelError:
                continue
            part = state.parts[pid]
            named = name_feature(state, f["id"], [pid] + seeds, shape, hist, "fuse", stamp=False)
            state.parts[pid] = Part(pid, part.name, shape, part.color)
            state.set_named(pid, named)
            state.sheet[pid] = model
            done = True
            break
        if not done:
            raise K.KernelError("Draw the tab on the face of a sheet metal panel, touching its edge")


def run_sm_convert(state, f):
    """Make a flat plate (an imported one, say) into sheet metal, so it can get flanges and be unfolded."""
    from . import sheetmetal as SM
    p = f["params"]
    refs = p.get("faces", [])
    if not refs:
        raise K.KernelError("Pick one of the plate's big flat faces")
    pid, face = resolve(state, refs[0], "face")
    part = state.parts[pid]
    shape, model, hist = SM.convert_plate(part.shape, face, float(p.get("radius", 1.5)), float(p.get("k", 0.44)),
                                          "rect" if p.get("relief", True) else "none",
                                          float(p.get("relief_scale", 1.5)), with_history=True)
    # the sheet is a prism of the picked face: named like an extrude from the plate's own names (as run_sm_base)
    named = name_feature(state, f["id"], [pid], shape, hist, "extrude")
    state.parts[pid] = Part(pid, part.name, shape, part.color)
    state.set_named(pid, named)
    state.sheet[pid] = model


def run_sm_flange(state, f):
    """Flanges: bend the sheet up (or down) along the chosen edges."""
    from . import sheetmetal as SM
    p = f["params"]
    refs = p.get("edges", [])
    if not refs:
        raise K.KernelError("Pick the edges to put flanges on")
    lo, hi = np.full(3, 1e18), np.full(3, -1e18)
    for part in state.parts.values():
        a, b = K.bbox(part.shape)
        lo, hi = np.minimum(lo, a), np.maximum(hi, b)
    scale = max(float(np.linalg.norm(hi - lo)), 1e-6)
    for ref in refs:
        pid = ref.get("part")
        if pid not in state.sheet:
            # the ref may name a part that has since been renumbered: try every sheet metal part
            pid = next(iter(state.sheet), None) if len(state.sheet) == 1 else pid
        model = state.sheet.get(pid)
        part = state.parts.get(pid)
        if model is None or part is None:
            raise K.KernelError("Flanges go on sheet metal parts — make the part with Sheet metal first")
        panel, a, b, o = model.find_edge(ref, scale)
        radius = float(p["radius"]) if p.get("own_radius") else None
        shape, model, hist, seeds = SM.add_flange(part.shape, model, panel, a, b, o, float(p.get("length", 20)),
                                                  float(p.get("angle", 90)), radius, not p.get("down"),
                                                  p.get("position", "outside"), f["id"], with_history=True)
        # the part's own faces keep their names (stamp=False); the bend and the new panel are named from seeds
        named = name_feature(state, f["id"], [pid] + seeds, shape, hist, "fuse", stamp=False)
        state.parts[pid] = Part(pid, part.name, shape, part.color)
        state.set_named(pid, named)
        state.sheet[pid] = model


def _separately(run):
    """'Separate' on Extrude / Revolve / Sweep (New, Solid): each picked area or face is made on its own, so areas
    that touch — a square cut into four by a cross — give one part each instead of one fused part (as SALOME does,
    and Onshape's Sweep Separate custom feature)."""
    def go(state, f):
        from . import body_options as BO
        p = f["params"]
        items = [("regions", r) for r in p.get("regions", [])] + [("faces", x) for x in p.get("faces", [])]
        if not p.get("separate") or p.get("op", "add") != "new" or BO.creation(p) != "solid" or len(items) < 2:
            return run(state, f)
        before = set(state.parts)
        for kind, item in items:
            q = dict(p, regions=[item] if kind == "regions" else [], faces=[item] if kind == "faces" else [],
                     separate=False)
            run(state, dict(f, params=q))
        if p.get("separate_colors"):
            # each new part its own colour, to tell them apart (the Auto colour palette: no highlight oranges)
            new = [pid for pid in state.parts if pid not in before]
            for pid, col in zip(new, auto_colors(len(new))):
                old = state.parts[pid]
                state.parts[pid] = Part(old.id, old.name, old.shape, tuple(col), old.face_colors)
    go.__name__ = run.__name__
    go.__doc__ = run.__doc__
    return go


RUNNERS = {
    "sketch": run_sketch, "extrude": run_extrude, "revolve": run_revolve, "fillet": run_fillet,
    "chamfer": run_chamfer, "shell": run_shell, "plane": run_plane, "axis": run_axis, "mirror": run_mirror,
    "linear_pattern": run_linear_pattern, "circular_pattern": run_circular_pattern,
    "boolean": run_boolean, "import": run_import, "hole": run_hole, "variable": run_variable,
    "variable_studio_ref": run_variable_studio_ref,
    "curve_pattern": run_curve_pattern, "point_pattern": run_point_pattern,
    "measure_value": run_measure_value,
    "derived": run_derived,
    "mate_connector": run_mate_connector,
    "context": run_context,
    "sweep": run_sweep, "rib": run_rib, "loft": run_loft, "draft": run_draft, "split": run_split, "move": run_move,
    "thread": run_thread, "sm_base": run_sm_base, "sm_flange": run_sm_flange,
    "sm_hem": run_sm_hem, "sm_jog": run_sm_jog, "sm_tab": run_sm_tab, "sm_convert": run_sm_convert,
    "delete_face": run_delete_face, "move_face": run_move_face, "offset_surface": run_offset_surface,
    "thicken": run_thicken, "enclose": run_enclose, "fill": run_fill,
    "delete_part": run_delete_part,
    "canvas": run_canvas,
}
for _k in ("extrude", "revolve", "sweep"):
    RUNNERS[_k] = _separately(RUNNERS[_k])


# Feature types both the fork (features.py) and upstream (more_features.py) implement, with different params: a
# feature saved in upstream's form runs upstream's runner, every other one the fork's (which names its faces).
_UPSTREAM_FORM = {
    "thicken": lambda p: "items" in p,
    "enclose": lambda p: "items" in p,
    "rib": lambda p: "curves" in p or "direction" in p,
    # (upstream's fill edges are [kind, reference] pairs; the fork's are references or {"ref", "continuity"})
    "fill": lambda p: ("continuity" in p or "points" in p
                       or any(isinstance(e, (list, tuple)) for e in p.get("edges") or [])),
}


def _by_form(ftype, fork_fn, upstream_fn):
    test = _UPSTREAM_FORM[ftype]

    def run(state, f):
        return (upstream_fn if test(f.get("params") or {}) else fork_fn)(state, f)
    run.__name__ = getattr(fork_fn, "__name__", "run_" + ftype)
    run.__doc__ = getattr(fork_fn, "__doc__", None)
    return run


def _more_features():
    from . import more_features as MF
    for k, fn in MF.RUNNERS.items():
        if k in _UPSTREAM_FORM and k in RUNNERS:
            RUNNERS[k] = _by_form(k, RUNNERS[k], fn)
        RUNNERS.setdefault(k, fn)
        FEATURE_LABELS.setdefault(k, MF.LABELS[k])


_more_features()


def _frame_features():
    """Frame, Frame trim, Gusset, End cap, Tag profile and Cut list (frames.py)."""
    from . import frames as FR
    for k, fn in FR.RUNNERS.items():
        RUNNERS.setdefault(k, fn)
        FEATURE_LABELS.setdefault(k, FR.LABELS[k])
        if k in FR.NUMERIC:
            EXTRA_NUMERIC.setdefault(k, set(FR.NUMERIC[k]))


_frame_features()


def _MF_DEFAULTS():
    import copy as _copy
    from . import more_features as MF
    from . import frames as FR
    return _copy.deepcopy({**MF.DEFAULTS, **FR.DEFAULTS})


def default_params(ftype: str, state: ModelState | None = None) -> dict:
    has_parts = bool(state and state.parts)
    op = "add" if has_parts else "new"
    from . import measure_value as _MV
    if ftype.startswith("plugin:"):
        from . import plugins
        return plugins.default_params(ftype, has_parts)
    return {
        "sketch": {"plane": {"kind": "std", "name": "Top"}, "sketch": Sketch().to_dict()},
        # (no thickness2 / draft2 / draft_angle2: when missing, the fork's Thin (thickness1, its dialog's
        # thickness2 0) and two-way draft (second end at the first angle) keep their meaning; body_options takes
        # a missing thickness2 as thickness, and the upstream dialog writes all three)
        "extrude": {"creation": "solid", "regions": [], "faces": [], "curves": [], "thickness": 2.0,
                    "thin_side": "mid", "end": "blind", "depth": 25.0, "depth2": 10.0,
                    "second": False, "end2": "blind", "flip": False, "draft": False, "draft_angle": 5.0,
                    "own_direction": False, "direction": None,
                    "start_offset": False, "start_dist": 5.0, "start_flip": False, "flip2": False, "op": op},
        "revolve": {"creation": "solid", "regions": [], "faces": [], "curves": [], "thickness": 2.0,
                    "thin_side": "mid", "axis": {}, "end": "full", "angle": 180.0, "angle2": 90.0, "flip": False,
                    "op": op},
        "fillet": {"edges": [], "radius": 2.0, "variable": False, "radius2": 1.0, "tangent": True},
        "chamfer": {"edges": [], "type": "equal", "distance": 1.0, "distance2": 2.0, "angle": 45.0, "flip": False,
                    "tangent": True},
        "shell": {"faces": [], "thickness": 2.0, "outward": False},
        "delete_face": {"faces": [], "mode": "heal"},
        "move_face": {"faces": [], "distance": 2.0, "flip": False},
        "offset_surface": {"faces": [], "distance": 2.0, "flip": False},
        # upstream's more_features / frames defaults first: the fork's own entries below override the types both have
        **{k: dict(v, **({"op": op} if k == "thicken" else {})) for k, v in _MF_DEFAULTS().items()},
        "thicken": {"faces": [], "parts": [], "thickness1": 2.0, "thickness2": 0.0, "mid_plane": False,
                    "flip": False, "keep_tools": False, "op": "new", "scope": []},
        "enclose": {"entities": [], "keep_tools": False, "op": "new", "scope": []},
        "fill": {"edges": [], "guides": [], "op": "new", "scope": []},
        "delete_part": {"parts": []},
        "canvas": {"data": "", "filename": "", "plane": {"kind": "std", "name": "Top"}, "width": None,
                   "height": None, "x": 0.0, "y": 0.0, "rotation": 0.0, "opacity": 50.0, "flip_h": False,
                   "flip_v": False, "selectable": True, "keep_aspect": True},
        "plane": {"type": "auto", "refs": [], "offset": 20.0, "angle": 45.0, "flip": False},
        "axis": {"type": "auto", "refs": [], "click": None, "flip": False, "connector_axis": "z"},
        "mirror": {"parts": [], "plane": {"kind": "std", "name": "Right"}, "op": "add"},
        "linear_pattern": {"parts": [], "direction": {"kind": "std", "name": "X"}, "count": 3,
                           "spacing": 30.0, "flip": False, "second": False, "dir2_on": False,
                           "direction2": {"kind": "std", "name": "Y"}, "dir2_std": "Y", "count2": 2,
                           "spacing2": 30.0, "flip2": False, "op": "new"},
        "circular_pattern": {"parts": [], "axis": {"kind": "std", "name": "Z"}, "count": 6,
                             "angle": 360.0, "op": "new"},
        "curve_pattern": {"parts": [], "path": [], "count": 4, "spacing_mode": "fit", "spacing": 20.0,
                          "flip": False, "keep_orientation": False, "op": "new"},
        "point_pattern": {"parts": [], "locations": [], "reference": None, "op": "new"},
        "boolean": {"op": "union", "tools": [], "targets": [], "keep_tools": False, "offset": False,
                    "offset_all": True, "offset_faces": [], "offset_dist": 1.0, "offset_flip": False},
        "import": {"data": "", "filename": ""},
        "variable": {"name": "", "expr": "10"},
        "variable_studio_ref": {"source": {}},
        "derived": {"source": {}, "parts": [], "sketches": [], "connectors": []},
        "mate_connector": {"name": "", "ref": None, "kind": "face", "click": None, "snap": None,
                           "x_ref": None, "flip": False, "owner": None},
        "context": {"assembly": "", "instance": "", "capture": ""},
        "measure_value": dict(_MV.DEFAULTS, entities=[]),
        "thread": {"faces": [], "size": "auto", "major": 6.0, "pitch": 1.0, "length_mode": "full", "length": 10.0,
                   "left_hand": False, "profile": "iso", "angle": 60.0, "starts": 1, "fit": "none",
                   "clearance": 0.15, "lead_in": True},
        "hole": {"sketch": None, "points": [], "flip_points": [], "standard": "clearance", "size": "M4",
                 "fit": "normal", "diameter": 5.0,
                 "model_thread": False, "thread_clearance": 0.0, "left_hand": False,
                 "depth": 10.0, "end": "through", "style": "simple", "tip": True, "own_dims": False,
                 "counterbore_dia": 9.0, "counterbore_depth": 3.0, "countersink_dia": 10.0,
                 "countersink_angle": 90.0, "nut": "none", "nut_own": False, "nut_width": 7.0,
                 "nut_thickness": 3.2, "nut_clearance": 0.0, "nut_from": "end", "nut_offset": 0.0,
                 "nut_depth_mode": "nut", "nut_depth": 5.0, "nut_angle": 0.0, "start_from_sketch": False,
                 "scope": None},
        # (no thickness2, as for Extrude: this fork's Thin reads that key as its own second wall)
        "sweep": {"creation": "solid", "regions": [], "faces": [], "curves": [], "thickness": 2.0,
                  "thin_side": "mid", "path": [], "control": "none", "lock_std": "Z",
                  "support": [], "guide": [], "op": op},
        "rib": {"path": [], "parts": [], "thickness": 2.0, "mode": "parallel", "flip": False,
                "extend": True, "merge": True},
        "loft": {"creation": "solid", "profiles": [], "thickness": 2.0, "thickness2": 1.0, "thin_side": "mid",
                 "ruled": False, "path": [], "start_cond": "none", "start_mag": 1.0, "end_cond": "none",
                 "end_mag": 1.0, "op": op},
        "draft": {"faces": [], "neutral": {"kind": "std", "name": "Top"}, "angle": 3.0, "flip": False},
        "split": {"type": "part", "parts": [], "faces": [], "tools": []},     # (no trim / keep_tools: absent, each
        # form keeps its own default: a surface-part tool goes, a surface whose face was the tool stays; run_split)
        "move": {"type": "xyz", "parts": [], "dx": 0.0, "dy": 0.0, "dz": 0.0, "axis": {"kind": "std", "name": "Z"},
                 "axis_std": "Z", "rotate": 0.0, "distance": 10.0, "flip": False, "from_point": None,
                 "to_point": None, "from_mc": "", "to_mc": "", "scale": 1.0, "about": None, "copy": False},
        "sm_base": {"regions": [], "thickness": 1.5, "radius": 1.5, "k": 0.44, "flip": False, "relief": True,
                    "relief_scale": 1.5},
        "sm_hem": {"edges": [], "length": 10.0, "down": False, "own_radius": False, "radius": 0.75},
        "sm_jog": {"edges": [], "offset": 10.0, "length": 20.0, "down": False, "own_radius": False, "radius": 1.5},
        "sm_tab": {"regions": []},
        "sm_convert": {"faces": [], "radius": 1.5, "k": 0.44, "relief": True, "relief_scale": 1.5},
        "sm_flange": {"edges": [], "length": 20.0, "angle": 90.0, "position": "outside", "down": False,
                      "own_radius": False, "radius": 1.5},
    }[ftype]


def _matched_faces(src_shape, src_faces, dst_shape):
    """Faces of dst_shape that are the given faces of src_shape — unchanged, or trimmed by a later feature."""
    if src_shape.IsSame(dst_shape):
        return set(src_faces)
    fake = Part("x", "x", src_shape, DEFAULT_COLOR, {i: (1, 1, 1) for i in src_faces})
    return set((carry_face_colors(fake, dst_shape) or {}).keys())


def feature_new_faces(before: ModelState, after: ModelState):
    """{part id: set of face indices} that a feature created (faces of `after` with no counterpart in `before`)."""
    out = {}
    for pid, part in after.parts.items():
        old = before.parts.get(pid) or before.parts.get(pid.split(".")[0])
        n = len(K.faces(part.shape))
        if old is None:
            out[pid] = set(range(n))
            continue
        if old.shape.IsSame(part.shape):
            continue
        existing = _matched_faces(old.shape, range(len(K.faces(old.shape))), part.shape)
        new = set(range(n)) - existing
        if new:
            out[pid] = new
    return out


def map_faces_to(state_from: ModelState, faces_by_part, state_to: ModelState):
    """Follow faces from one model state to a later one (the faces the user sees now)."""
    out = {}
    for pid, fis in faces_by_part.items():
        src = state_from.parts.get(pid)
        if src is None:
            continue
        targets = [p for q, p in state_to.parts.items() if q == pid or q.split(".")[0] == pid]
        for p in targets:
            got = _matched_faces(src.shape, fis, p.shape)
            if got:
                out[p.id] = got
    return out
