"""The engine contract: what goes into a tab (`submit_edit`) and what comes out (`outputs`). Headless, and
free of OCCT: every output object below holds only str / int / float / bool / None / bytes, numpy arrays of
numbers, and lists / tuples / dicts of those, so it pickles and can cross a process (ADR 0002, I3.2) or a
machine boundary unchanged.

Outputs
-------
A Variable Studio tab ("variables") returns `VariablesOutputs`; a Part Studio holding a "variable_studio_ref"
feature reads its variables, live and unsaved, and lists that tab in `consumes`.

A part crosses as `PartOut`: its BREP (`brep`, zlib-compressed OCCT BREP text -- the same encoding as
`kernel.shape_to_brep`, so `kernel.shape_from_brep(part.brep)` rebuilds it), a content hash of that BREP
text, a mesh for display, and its element-name map.

Element indices. Everything that names a face, edge or vertex by number uses one rule: the 1-based position
of the sub-shape in `TopExp.MapShapes` order for that kind -- the order `kernel.faces` / `kernel.edges`
return (shifted by one) and the rule behind FreeCAD's "Face1" / "Edge1" names
(Part::TopoShape::getSubShape). `PartOut.names` is `{"face": {i: name}, "edge": {i: name},
"vertex": {i: name}}`; `MeshOut.tri_face[t]` is the face index of triangle t; `MeshOut.edge_polys[i - 1]`
is edge i; `PartOut.face_colors` and `ConnectorOut.index` use the same 1-based index. A consumer rebuilds
the shape from `brep`, indexes its sub-shapes the same way, and looks names up by index.

Edits
-----
An edit is a plain dict with an "op" key; see `STUDIO_OPS`, `ASSEMBLY_OPS`, `DRAWING_OPS` for what each
tab kind accepts and the keys each op reads. An unknown op, or one naming something that is not there,
raises `EngineError`; a feature that fails to rebuild is not an exception -- it shows up in `errors`, the
same as in the Part Studio itself.
"""
from __future__ import annotations

import abc
from dataclasses import dataclass, field

import numpy as np


class EngineError(Exception):
    """An edit the engine cannot apply, or a tab it does not have."""


class TabErrored(EngineError):
    """The tab's worker process died (the process executor). The tab stays open, holding every edit it had,
    until `restart(tab)` rebuilds it or `close_tab(tab)` drops it."""

    def __init__(self, tab, reason):
        super().__init__(f"tab {tab!r} stopped: {reason}")
        self.tab = tab
        self.reason = reason


class BadPick(EngineError):
    """A pick `refs` cannot read: a field of the wrong type or range, a part or sketch the tab does not have, an
    index past the end. The message names the field ("picks[2].index: ..."); the tab is untouched."""


class LinkCycleError(EngineError):
    """Tabs that consume each other, directly or through a chain. `tabs` lists the cycle, first tab repeated last.
    Raised by `submit_edit` after the edit itself has been applied; nothing is rebuilt for the cycle."""

    def __init__(self, tabs, message):
        super().__init__(message)
        self.tabs = list(tabs)


# =========================================================================== edits

STUDIO_OPS = {
    "set_param": "feature, key (a params key or a list of keys into nested params), value",
    "replace_feature": "feature (the whole feature dict, matched by its id)",
    "add_feature": "feature (a whole feature dict), index (optional; default: at the rollback bar)",
    "delete_features": "ids",
    "set_suppressed": "feature, value",
    "set_rollback": "index (None = all features)",
    "rename_feature": "feature, name",
    "set_part_override": "part, plus any of name / color (None puts it back) / hidden (the eye: a view setting, no "
                         "undo step; `parts`, a list of ids, in place of `part` hides or shows a whole group in one request); or "
                         "colors ({part: color}) for several parts in one undo step",
    "set_features_hidden": "ids (sketch / plane / axis feature ids, or a standard plane's name), value (true hides, "
                           "false shows: the eye, a view setting stored in the Document's hidden_features; no undo step)",
    "make_folder": "ids (a run of features), name (optional), folder (optional id to give it)",
    "ungroup_folder": "folder",
    "remove_from_folder": "ids",
    "rename_folder": "folder, name",
    "set_folder_open": "folder, value (a view setting: no undo step)",
    "set_folder_suppressed": "folder, value",
    "set_configs": "rows ([{name, vars: {variable name: expression}, suppress: [feature id]}]), active (index, "
                   "optional, default 0): the configuration table, replaced in one undo step",
    "set_active_config": "config (a row's name or index)",
    "set_stored_build": "feature (id), build (its `python_builds` entry, naming blobs by key; None drops it): "
                        "the stored build the feature shows where it cannot build; or build_blob (the key of a tab blob holding the "
                        "entry as JSON) instead of build. No undo step, no rebuild",
    "undo": "", "redo": "",
    "save": "path (optional)",
}
ASSEMBLY_OPS = {
    "move_instance": "instance, T (4x4), solve (optional, default True)",
    "set_hidden": "instance, value",
    "set_fixed": "instance, value",
    "set_suppressed": "mate, value",
    "insert": "tab (a Part Studio tab of this Document, or of `document` at `version`), part (a part id; None or absent: every part the tab shows, "
              "keeping their places relative to each other), T (optional 4x4 placement), config (optional: a "
              "configuration name of the Part Studio, written into each instance's source; absent: the active one), "
              "document and version (optional, both or neither: the id of another Document and one of its Version "
              "names; each instance's source then carries them, and no path, and reads that pinned Version): "
              "one undo step. The first "
              "instance of an empty Assembly is fixed at the origin; others go beside what is there. Refused, "
              "changing nothing, for a tab that is not a Part Studio of that Document (this one without `document`), "
              "a Version that cannot be read, a part it does not have "
              "(or a reference body or surface), a configuration it does not have, and a Part Studio with no parts "
              "to insert",
    "insert_step": "data (the STEP file's bytes, base64) or blob (the key of the STEP file among the tab's blobs, "
                   "as hosted mode stores it so the edit stays small; one of the two), filename (shown only; a path is "
                   "cut to its last part): one "
                   "instance per solid of the file in one undo step, placed as a whole Part Studio is (at the origin in "
                   "an empty Assembly, else beside what is there); the file is kept as a blob that the next save writes. "
                   "Refused, changing nothing, for data that is not a STEP file or has no solid, a blob the tab does not "
                   "have, or both data and blob",
    # I10.4 (one block): the Assembly edit that adds an origin connector
    "add_origin_connector": "instance, name (optional): a mate connector at the instance's part origin "
                            "(AssemblyDoc.add_instance_origin_connector), one undo step. An instance that already "
                            "has one gets nothing new (the desktop's rule: no undo step either). Refused, changing "
                            "nothing, for an unknown instance",
    # I2.6 (one block): Standard parts (freeshape/standard_insert.py)
    "insert_standard": "type (a Standard part type id, \"sp:<plugin>/<part>\"), params (optional: the type's params; with "
                       "no hole picked they must name a size, and a length when the type has lengths), quantity "
                       "(optional, default 1: free instances only), picks (optional: [{instance, kind: face | edge, "
                       "index (1-based), point (optional world [x, y, z])}], hole edges or faces), lengths (optional "
                       "{size: mm}; default: params' length for params' size, else the plan's default length). With "
                       "picks that find a hole the type fits: one instance per hole, each with one fastened Mate to it "
                       "(standard_insert.plan_insert, apply_insert); otherwise `quantity` free instances beside what is "
                       "there (standard_insert.insert_free). One undo step. Refused, changing nothing, for a type that "
                       "is not installed, bad params, length or quantity, or a malformed pick",
    # I2.8 (one block): edit a Standard part instance
    "set_standard_params": "ids (Standard part instances), params (the changes: {size, length, ...} as the type takes them): "
                           "AssemblyDoc.set_standard_params, one undo step. The part is rebuilt, its named connector "
                           "frames are re-derived and the Mates on it stay (they hold the connector names). Refused, "
                           "changing nothing, for an instance that is not a Standard part, a value the type refuses "
                           "(a size it does not have, a length the size does not come in) or empty params",
    "rename": "id (instance or mate), name",
    "delete_instances": "ids",
    "delete_mates": "ids",
    "solve": "",
    "refresh": "",
    "move_begin": "instance: start a drag; remembers every placement and opens one undo step. With T, point, turn "
                  "or slide, also the first move_to",
    "move_to": "T (4x4 world motion from the placements at move_begin; latest wins): the instance goes as near "
               "that pose as its mates allow, turning if T rotates and sliding if not (goal: 'turn' | 'slide' says "
               "which). Or point {local, target, plane?}: the instance's own point goes as near the world target. "
               "exact: true: solved until the pose stops changing, not in a drag's few steps. Or a typed value, "
               "as the amount it is: turn {axis, origin, angle (degrees, signed, at most ten turns)} or slide "
               "{axis, distance}, from the placements at move_begin; a turn goes the way round the sign says, so "
               "Mate values count it, and stops at a mate limit. The reply's travel is the amount done",
    "move_end": "close the drag (nothing moved: the undo step is dropped); a last move its time budget cut short is "
                "given its steps first. cancel: true gives the drag up instead: every instance back where move_begin "
                "found it, no undo step",
    # I2.3 (one block): relations between two mate freedoms (AssemblyDoc.add_relation and its siblings)
    "add_relation": "relation (a whole relation dict {id, type, a: {mate, dof}, b: {mate, dof}, ratio, reverse, "
                    "suppressed, name}; its id must be free): one undo step; the phase is captured from the current "
                    "mate values, so nothing moves. Refused, changing nothing, where AssemblyDoc._check_relation "
                    "refuses: an unknown type, a mate it does not have, a freedom the mate lacks or of the wrong kind "
                    "for the type, the same freedom twice, a zero ratio",
    "replace_relation": "relation (a whole relation dict, matched by its id): one undo step, refused as add_relation is",
    "set_relation_suppressed": "relation (an id), value: one undo step; unsuppressing recaptures the phase",
    "delete_relation": "relation (an id): one undo step",
    "add_mate": "mate (a whole mate dict, as a mate dialog's result gives it; its id must be free): one undo step",
    "replace_mate": "mate (a whole mate dict, matched by its id): one undo step",
    "undo": "", "redo": "",
    "save": "path (optional)",
    # I5.3: raw restore edits, what an inverse op (hosted/inverse.py) is made of. Each changes the data as given,
    # in one undo step, re-reads parts as undo does and does not solve. `list` is one of instances, mates, groups,
    # relations, connectors, patterns. Refused, changing nothing, when an expect does not match the tab's data
    "set_value": "item (an item id; None: the tab's own name / uid / explode), key (a list of keys into it), value, "
                 "expect (optional: the value the key must hold now)",
    "add_item": "list, item (a whole item dict; its id must be free), index (optional; default: at the end)",
    "remove_items": "list, ids, expect_hashes (optional: {id: sha256 of the item's canonical JSON as the tab data "
                    "holds it})",
    "replace_item": "list, item (a whole item dict, matched by its id), expect_hash (optional, as remove_items)",
}
DRAWING_OPS = {
    "set_source": "source (a drawing source dict: kind, uid, path, part ...; of this Document, never another)",
    "set_sheet": "size (A4 .. A0), orientation (landscape | portrait), scale (> 0), projection (first | third); "
                 "any of them, one undo step",
    "add_base_view": "direction (3 numbers), up (3 numbers), centre (paper point), scale (optional, > 0); one undo step",
    "add_projected_view": "parent (view id), point (paper point beside the parent; off a corner it gives an isometric); "
                          "one undo step",
    "add_section_view": "parent (view id), a, b (the cut line's ends, paper points), place (paper point); one undo step",
    "add_detail_view": "parent (view id), centre (paper point), radius (> 0, paper mm), place (paper point), "
                       "factor (optional, > 0; default 2); one undo step",
    "move_view": "view (view id), delta (paper mm, 2 numbers; a projected view slides along its line, and the views "
                 "projected from it and its dimensions come along); one undo step",
    "delete_items": "ids (view and annotation ids; a view takes its projected views and its dimensions with it); "
                    "one undo step",
    "set_title": "fields (title block cell key -> text; keys are the editable ones of DrawingDoc.title_cells); "
                 "one undo step",
    "set_view": "view (view id), scale (number > 0, or null for the sheet's), hidden (bool), tangent (bool), "
                "centre_marks (bool); any of them, one undo step",
    # I4.7 (one block): dimensions. An end is a reference into the view's snap data (DrawingOutputs.snap):
    # {"point": k} (snap["points"][k], a corner or a hole centre), {"circle": k} (snap["circles"][k], a round edge
    # or hole seen end-on) or {"at": [x, y]} (a paper point on a corner or a drawn line's end, as snap["lines"] gives
    # them). The engine stores it as the desktop does (DrawingDoc.add_annot): named after the element it sits on, so
    # it follows that element when the model changes.
    "add_dimension": "dimension: {type, view, pos (paper point), ends, plus optional orient, dp, text, prefix, suffix}. "
                     "type and its ends: lin (a, b; orient h | v | a, default worked out from pos as the desktop "
                     "does) · pl (a, the point; b, b2, the line) · ang (a, b and c, d: two lines that cross) · dia, "
                     "rad (a: a circle, or a centre point that has a radius); also linear (= lin), aligned (= lin, "
                     "orient a), point_line (= pl), angle, diameter, radius. One undo step. Refused, changing "
                     "nothing, for an unknown view, a reference past the view's snap data, a point that is not a "
                     "corner or line end, and two parallel lines for an angle",
    "set_dimension": "id (a dimension's id), pos (paper point: where its text sits), dp (decimal places 0 .. 4, or "
                     "null for automatic), text (an override shown instead of the value; empty: the value again); "
                     "any of them, one undo step",
    # I4.9 (one block): notes, balloons and the parts list
    "add_note": "text (non-empty; lines split by newlines), pos (paper point of the first line's top left), height "
                "(optional, > 0 paper mm; default 3.5); one undo step",
    "add_balloon": "view (view id), pos (paper point: where the balloon sits), and the part it points at: either at "
                   "(a paper point on the part in that view; the engine finds the part and a point on it) or item "
                   "(a parts list item number) with anchor (a model point, 3 numbers); one undo step. Refused, "
                   "changing nothing, for a drawing with no parts list, an unknown view, an at with no part under "
                   "it and an unknown item",
    "auto_balloons": "view (view id): a balloon for every parts list item seen in that view that has none there, "
                     "fanned out round the view; one undo step. Refused, changing nothing, for a drawing with no "
                     "parts list and a view where every item has its balloon already",
    "add_bom": "pos (optional paper point: the table's bottom-right corner; default on the title block): the parts "
               "list as a table; one undo step. Refused, changing nothing, for a drawing with no parts list (its "
               "source is neither an Assembly nor all the parts of a Part Studio) and one that has the table already",
    "auto_layout": "",
    "refresh": "",
    "move_item": "item (a view or annotation id), delta (paper mm, 2 numbers), expect (optional: its position now, "
                 "relative to the view that carries it). What a view carries comes along; one undo step",
    # restore edits (freeshape/hosted/drawing_inverse.py): they change the data as given; each one undo step
    "set_value": "item (a view or annotation id; None: the sheet, title or source), key ([name] of an item, "
                 "[sheet, name], [title, name] or [source]), value (or remove: drop the key), expect (optional; or "
                 "expect_missing)",
    "add_item": "list (views | annots), item (a whole item dict; its id must be free), index (optional), anchor_o "
                "(optional: where its view was; it is placed against where the view is now)",
    "remove_items": "list, ids (nothing else may sit on them), expect_hashes (optional, drawing_inverse.fingerprint)",
    "undo": "", "redo": "",
    "save": "path (optional)",
}
VARIABLES_OPS = {
    "add_row": "name, expression, index (optional; default: at the end)",
    "set_row": "index, plus name and / or expression, expect (optional: the row {name, expression} as it must be "
               "now; refused, changing nothing, when it differs)",
    "remove_row": "index, expect (optional, as set_row)",
    "save": "path (optional)",
}


# =========================================================================== outputs

@dataclass
class MeshOut:
    """A display mesh. verts / normals (n, 3) float32, tris (m, 3) uint32 into verts, tri_face (m,) int32
    1-based face index, edge_polys one (k, 3) float32 polyline per edge (edge i at [i - 1]), vertices
    (v, 3) float32 in vertex-index order."""
    verts: np.ndarray
    normals: np.ndarray
    tris: np.ndarray
    tri_face: np.ndarray
    edge_polys: list
    vertices: np.ndarray
    # face_ranges[i - 1] = (start, end): the triangles of face i are tris[start:end] (tri_face == i there)
    face_ranges: list = field(default_factory=list)


@dataclass
class PartOut:
    id: str
    name: str
    color: tuple
    hidden: bool
    brep: bytes              # zlib-compressed BREP text, no triangulation (kernel.shape_from_brep reads it)
    hash: str                # sha256 hex of the uncompressed BREP text
    names: dict              # {"face": {i: name}, "edge": {...}, "vertex": {...}}, 1-based i; empty if unnamed
    mesh: MeshOut | None
    face_colors: dict | None = None   # 1-based face index -> (r, g, b)
    # A placed part (only from an engine made with placed=True; see encode.Encoder): `brep` and `mesh` are its
    # geometry in its own coordinates, shared by every part placed from the same geometry, `base` that BREP's
    # hash, and `loc` the 4x4 transform (rows) that places it. `hash` covers both. None: brep and mesh are
    # the part as it sits.
    loc: list | None = None
    base: str = ""


@dataclass
class DisplayPart:
    """A part as a display manifest lists it (I1.2, ADR 0021): what a window needs to place and draw it, with its
    mesh named by key (`display.mesh_key`) and fetched as an FSM1 block, never inline, and no BREP. Always placed:
    a placed copy is its geometry's mesh plus `loc`; a part that is not a placed copy (a mirror among them) is its
    own geometry, `loc` None."""
    id: str
    name: str
    color: tuple
    hidden: bool
    hash: str                # sha256(group + json(loc)) for a placed copy, else group; from encode.stable_hash, so it does not depend on meshing (unlike PartOut.hash)
    names: dict              # as PartOut.names
    face_colors: dict | None   # as PartOut.face_colors
    loc: list | None         # 4x4 transform (rows) that places the mesh; None: the mesh is the part as it sits
    mesh: str                # the mesh key: display.mesh_key(encode.stable_hash(geometry), Encoder.model_diag)
    tris: int                # triangle count of the mesh, for ordering loads (0: not counted, see encode.display_part)
    bbox: list               # [[x, y, z] min, [x, y, z] max] of the part where it sits (placed), mm
    group: str               # encode.stable_hash of the unplaced geometry (else of the shape as it sits): copies of one geometry share it, and it does not depend on meshing


@dataclass
class SketchOut:
    id: str
    name: str
    plane: dict              # {"origin", "xdir", "normal"}: 3-lists
    sketch: dict             # the solved sketch (Sketch.to_dict)
    regions: list            # per closed region: {"c", "area", "loops", "edges"}
    names: dict = field(default_factory=dict)         # {"face": {i: name}, "edge": {...}, "vertex": {...}}, 1-based
    #                                                   i into the sketch's region compound (SketchResult.named)
    region_names: list = field(default_factory=list)  # regions[i]'s element name, None if it has none
    hash: str = ""           # sha256 hex over plane, sketch, regions and names: changes when any of them does
    outlines: list = field(default_factory=list)      # regions[i]'s outline in the plane's (u, v): outer loop, then
    #                                                   its holes, each a list of [u, v] (kernel.region_outline); what a
    #                                                   viewer draws and picks. Derived from the sketch, so not hashed
    text_outlines: dict = field(default_factory=dict)  # {text entity id: [outline, ...]}, each a list of [u, v] (Sketch.
    #                                                   polylines): the letters' curves, which a viewer draws as it draws
    #                                                   the sketch's other curves. Derived, so not hashed (I3.14)


@dataclass
class MateConnectorOut:
    """A Mate connector a Part Studio publishes (a mate_connector feature, I3.2)."""
    id: str                  # the mate_connector feature's id
    name: str
    part: str                # id of the part that owns it
    frame: dict              # {"o", "z", "x"}: 3-lists, in the studio's coordinates
    hash: str = ""           # sha256 hex over name, part and frame: changes when the connector moves
    sketch: str = ""         # id of the sketch feature that owns it ("" for a part-owned connector; then part is "")


@dataclass
class ConnectorOut:
    """One side of a mate: a face or edge of an instance's part, and the frame on it."""
    instance: str
    kind: str                # "face" | "edge"
    index: int | None        # 1-based element index in the instance's part
    frame: dict              # {"o", "x", "z", "what"} in the part's own coordinates
    world: dict              # the same frame placed by the instance's transform


@dataclass
class MateOut:
    id: str
    name: str
    type: str
    suppressed: bool
    a: ConnectorOut
    b: ConnectorOut
    params: dict             # flip, offset, angle ... (whatever else the mate stores)


@dataclass
class RelationOut:
    """One relation of an Assembly (I2.3): what ties a freedom of one mate to a freedom of another."""
    id: str
    name: str
    type: str                # "linear" | "gear" | "rack_pinion" | "screw" (assembly.RELATION_TYPES)
    a: dict                  # {"mate": mate id, "dof": freedom name}
    b: dict
    ratio: float             # in the type's unit (RELATION_TYPES[type]["ratio_unit"])
    reverse: bool
    suppressed: bool
    error: str | None        # the solver's message for this relation, None when it holds


# -- I10.3: the mate connectors an instance offers (block 1 of 1 in this file; the other piece is
#    InstanceOut.connectors, the last field of InstanceOut below) --
@dataclass
class InstanceConnectorOut:
    """A mate connector an instance's part offers: what its Part Studio publishes, or an origin connector added to
    the instance (AssemblyDoc.published_connectors). `id` is what a mate end names (`named`)."""
    id: str
    name: str
    frame: dict              # {"o", "z", "x"}: 3-lists, in the part's own coordinates
    world: dict              # the same frame placed by the instance's transform
    kind: str = "connector"  # "connector" (published by the Part Studio) | "origin" (added at the instance's origin)


@dataclass
class InstanceOut:
    id: str
    name: str
    part: str | None         # key into AssemblyOutputs.parts (a content hash); None when it has no part
    T: list                  # 4x4 placement, nested lists of float
    hidden: bool
    fixed: bool
    color: tuple
    source: dict             # the link as stored (kind, uid, path, part ...)
    connectors: list = field(default_factory=list)     # [InstanceConnectorOut] (I10.3), in the order the part offers
    # FS-78: what the mates leave the instance free to do (AssemblyDoc.instance_freedoms): {"turn": [{"axis",
    # "origin"}], "slide": [{"axis"}]} in world coordinates; None when nothing holds it (no mate, fixed, or all six
    # freedoms left). A client lays the instance's Drag handles out by it. An older payload has none.
    free: dict | None = None


@dataclass
class TabOutputs:
    tab: str
    kind: str
    name: str
    revision: int            # bumps on every edit applied to this tab
    errors: dict             # feature / instance / mate id (or "" for the tab itself) -> message
    consumes: tuple          # tab ids whose outputs this tab read, in first-use order


@dataclass
class FeatureOut:
    """One row of a Part Studio's feature list, as the desktop's feature tree shows it (I3.1). Presentation
    only: nothing here enters a Link content hash (those are computed from the document, linkgraph.py)."""
    id: str                  # the feature's id: stable across edits and revisions (undo brings the same id back)
    type: str                # the feature type ("extrude", "sketch", "plugin:<id>" ...): the client maps it to an icon
    label: str               # the type's display label ("Extrude"; a Boundary surface's own "Boundary surface")
    name: str                # the row's text: the feature's own name, editable by rename_feature
    suppressed: bool         # the feature's own flag; a feature in a suppressed folder is not marked here
    error: str | None = None     # the message the feature failed with (doc.errors), None when it built
    folder: str | None = None    # id of the folder the feature sits in (a key of StudioOutputs.folders), or None
    hidden: bool = False     # the eye: a sketch, plane or axis hidden in the viewport (doc.hidden_features)


@dataclass
class FolderOut:
    """A feature-list folder. It is drawn where its first member is; members are contiguous in `features`."""
    id: str
    name: str
    open: bool               # expanded in the list
    suppressed: bool         # every member is suppressed (the desktop draws the row struck out)
    failed: int = 0          # how many members carry an error


@dataclass
class CanvasOut:
    """An image a Canvas feature places on a plane or planar face (I12.1). Not a part: it has no shape and no
    element names. The image's bytes are the blob `blob` of the Part Studio; the client fetches them by that key."""
    id: str                  # the canvas feature's id
    name: str
    blob: str                # sha256 key of the image (PNG or JPEG); "" while it is held inline
    origin: list             # the image centre, a 3-list in the studio's coordinates
    xdir: list               # unit 3-list: the image's left-to-right direction (rotation and flip_h applied)
    ydir: list               # unit 3-list: the image's bottom-to-top direction (rotation and flip_v applied)
    normal: list             # unit 3-list: the plane's normal (flips do not change it)
    width: float             # mm, along xdir
    height: float            # mm, along ydir
    opacity: float = 50.0    # 0 (clear) to 100 (opaque)
    flip_h: bool = False
    flip_v: bool = False
    selectable: bool = True
    hidden: bool = False     # the eye in the feature list (doc.hidden_features)
    filename: str = ""
    pixels: list = field(default_factory=list)        # [width, height] of the image in pixels, as shown (upright)


@dataclass
class StudioOutputs(TabOutputs):
    parts: list = field(default_factory=list)          # [PartOut], in the studio's part order
    context: list = field(default_factory=list)        # [PartOut] of the Context bodies (reference parts), for the
    #                                                    window only; never in `parts`, so no consumer takes them as the studio's
    sketches: list = field(default_factory=list)       # [SketchOut]
    connectors: list = field(default_factory=list)     # [MateConnectorOut], in feature order
    variables: dict = field(default_factory=dict)      # name -> number
    # Construction geometry as the studio built it, each feature against the model as it was at that feature:
    # plane feature id -> {"o", "x", "n"} (kernel.Plane.to_dict), axis feature id -> {"o", "d", "span"}. A client
    # that rebuilt these itself from the finished parts would lose any whose face a later feature changed.
    planes: dict = field(default_factory=dict)
    axes: dict = field(default_factory=dict)
    error_refs: dict = field(default_factory=dict)     # failed feature id -> [reference dicts] to where it failed
    # The feature tree (I3.1). Absent in a payload recorded before it: from_wire then fills the defaults below.
    features: list = field(default_factory=list)       # [FeatureOut], in file order (the order they build in)
    folders: list = field(default_factory=list)        # [FolderOut], in the order of their first member
    rollback: int = 0        # the number of features that build: features[:rollback] are active, the rest rolled
    #                          back. len(features) when nothing is rolled back. set_rollback's `index` takes it.
    can_undo: bool = False
    can_redo: bool = False
    # The drag arrows of the dialog being previewed (I6.3), dialog_schema.manipulators' dicts: field, flip, origin,
    # dir, value, symmetric, snap, min, label. Only a preview carries them; the committed outputs have none.
    manipulators: list = field(default_factory=list)
    # The Canvas features' placed images (I12.1), [CanvasOut] in feature order. Absent in an older payload:
    # from_wire then gives [].
    canvases: list = field(default_factory=list)
    # The material the previewed feature takes away (FS-78), as one display mesh in the studio's coordinates:
    # dialog_schema.removed_shape, for a Hole, a Boolean Subtract / Intersect, a feature set to Remove /
    # Intersect, a Chamfer or a Fillet, and only when it took something away. The client draws it as the desktop's red cut ghost (#57).
    # Only a preview carries it; committed outputs, and an older payload, give None.
    removed: MeshOut | None = None
    # The configuration table (I1.5), as the document stores it: `configs` is the rows ({"name", "vars": {name:
    # expression}, "suppress": [feature id]}), `config_names` their names in order, `active_config` the index of
    # the active row (0 with no rows). Absent in an older payload: from_wire then gives [], [] and 0.
    configs: list = field(default_factory=list)
    config_names: list = field(default_factory=list)
    active_config: int = 0


@dataclass
class StudioDisplay(StudioOutputs):
    """A Part Studio's display manifest (I1.2, `Engine.display`): its StudioOutputs with `parts` and `context` as
    [DisplayPart] (no BREP, no mesh arrays; meshes travel as FSM1 blocks by key). Every other field is as `outputs`
    gives it."""
    parts: list = field(default_factory=list)          # [DisplayPart], in the studio's part order
    context: list = field(default_factory=list)        # [DisplayPart] of the Context bodies


@dataclass
class AssemblyOutputs(TabOutputs):
    parts: dict = field(default_factory=dict)          # hash -> PartOut, shared by instances of one part
    instances: list = field(default_factory=list)      # [InstanceOut]
    mates: list = field(default_factory=list)          # [MateOut] -- the mate connectors live here
    relations: list = field(default_factory=list)      # [RelationOut] (I2.3); absent in an older payload: from_wire gives []
    dof: int = 0
    travel: float | None = None    # how far the last move went, when it carried an amount (turn / slide); else None


@dataclass
class AssemblyDisplay(AssemblyOutputs):
    """An Assembly's display manifest (I1.5, `Engine.display`): its AssemblyOutputs with `parts` (still one entry per
    distinct part, keyed by `DisplayPart.hash`) as [DisplayPart], so no BREP and no mesh arrays; meshes travel as
    FSM1 blocks by key, shared with the Part Studio's. Instances keep their transforms; `InstanceOut.part` names the
    DisplayPart's hash. A DisplayPart's `loc` places its mesh in the part's own frame, the instance's `T` then
    places that. Every other field is as `outputs` gives it."""
    parts: dict = field(default_factory=dict)          # hash -> DisplayPart


@dataclass
class VariablesOutputs(TabOutputs):
    """A Variable Studio tab. `errors` maps a row index (as a str) to its message."""
    variables: dict = field(default_factory=dict)      # name -> number, every row that evaluated
    rows: list = field(default_factory=list)           # [{"name", "expression"}], in evaluation order


@dataclass
class DrawingOutputs(TabOutputs):
    source: dict | None = None
    sheet: dict = field(default_factory=dict)
    title: dict = field(default_factory=dict)
    views: list = field(default_factory=list)          # the view dicts as stored
    annots: list = field(default_factory=list)
    curves: dict = field(default_factory=dict)         # view id -> {"visible", "hidden", "tangent"}
    model: str | None = None                           # content hash of the shape being drawn
    # The sheet's picture (I4.2): DrawingDoc.items() grouped as items_by_owner groups them, in its order, so a
    # client can replace one owner's items. Each group is {"owner": None (border and title block) | view id |
    # annotation id, "items": [item]}; an item is DrawingDoc's item tuple as a list, points as [x, y] in paper mm
    # (y up): [kind, layer, owner, ...] -- line p0 p1 · arc c r a0deg a1deg · circle c r · poly [pts] ·
    # tri p0 p1 p2 (filled) · text pos text height angle_deg halign valign. Absent in an older payload: [].
    items: list = field(default_factory=list)
    paper: list = field(default_factory=list)          # [width, height] of the sheet in mm, as oriented ([] if older)
    # What a client hit-tests to pick a dimension end (I4.7): per view id, DrawingDoc.snap_data(view) as plain arrays
    # in paper mm. {"points": [[x, y]] (corners and hole centres; add_dimension's {"point": k}), "centre": [bool]
    # (points[k] is a hole centre), "lines": [[ax, ay, bx, by]] (straight edges as drawn; their ends are {"at"}
    # ends), "circles": [[cx, cy, r]] (round edges and holes seen end-on; {"circle": k})}. Absent if older: {}.
    snap: dict = field(default_factory=dict)


# =========================================================================== plain data

_SCALARS = (str, int, float, bool, bytes, type(None))


def plain(x):
    """`x` as plain data: dicts / lists / tuples of scalars and numeric numpy arrays, numpy scalars turned
    into Python ones. Anything else (an OCCT object, a Sketch, a Plane ...) raises EngineError, so nothing
    the caller cannot pickle or read in another process leaks into an output by accident."""
    if isinstance(x, _SCALARS):
        return x
    if isinstance(x, np.generic):
        return x.item()
    if isinstance(x, np.ndarray):
        if x.dtype.kind not in "biuf":
            raise EngineError(f"not plain data: array of {x.dtype}")
        return x.copy()
    if isinstance(x, dict):
        return {plain(k): plain(v) for k, v in x.items()}
    if isinstance(x, (list, tuple)):
        out = [plain(v) for v in x]
        return out if isinstance(x, list) else tuple(out)
    if isinstance(x, (set, frozenset)):
        return sorted(plain(v) for v in x)
    raise EngineError(f"not plain data: {type(x).__module__}.{type(x).__qualname__}")


# =========================================================================== the interface

class Engine(abc.ABC):
    """`submit_edit(tab, edit)` -> `outputs(tab)`. Tabs are opened from bytes or a file (or made new) and addressed
    by a string tab id. The engine, not the tab, owns cross-tab inputs: a tab is handed the outputs it
    consumes and never opens another tab's file itself."""

    @abc.abstractmethod
    def open_tab(self, path, tab=None) -> str:
        """Open the Part Studio / Assembly / Drawing at `path`; returns its tab id (`tab` if given). A wrapper:
        it reads the file and calls `open_tab_data` with its bytes and `path`."""

    @abc.abstractmethod
    def open_tab_data(self, kind, data, tab=None, name=None, blobs=None, path=None) -> str:
        """Open a tab of `kind` from `data`, its bytes as a Document store holds them; returns its tab id (`tab`
        if given). `name` (if given) replaces the name the data carries. `blobs` is the tab's blob lookup (an
        object with `get`, `has` and `put`, see docstore.DocumentStore.blobs): every tab kind builds through it,
        and `tab_data` puts the blobs a save names back into it. `path` is the file the bytes came from, if
        any (what `open_tab` passes): it names the file in errors, relative link paths are found against its
        folder, and a Part Studio with a path reads its blobs beside it. A tab opened with no path is matched
        by tab id: a link source that names a tab id never falls back to a path or the filesystem."""

    @abc.abstractmethod
    def tab_data(self, tab, blobs=None) -> bytes:
        """The tab's data as a Document store holds it: the bytes a "save" edit writes, without writing any
        file. The blobs those bytes name (a Python feature's stored build, a Context capture) are put into
        `blobs`, else into the lookup the tab was opened with, else beside the tab's file; EngineError if
        there are blobs and none of those is there."""

    @abc.abstractmethod
    def new_tab(self, kind, name=None, tab=None, sources=(), blobs=None) -> str:
        """A new empty tab of `kind` ("studio" | "assembly" | "drawing"). `sources` are the link sources it
        already consumes (a reopened tab): the process executor records their edges at once, before any edit.
        `blobs` is the tab's blob lookup, as `open_tab_data` takes it: a Part Studio reads the blobs its edits
        name (a `set_stored_build`) through it."""

    @abc.abstractmethod
    def close_tab(self, tab) -> None:
        ...

    @abc.abstractmethod
    def tabs(self) -> list:
        """[(tab id, kind, name, path)] of every open tab, including ones opened to feed another."""

    @abc.abstractmethod
    def submit_edit(self, tab, edit) -> int:
        """Apply one edit; returns the tab's new revision."""

    @abc.abstractmethod
    def outputs(self, tab) -> TabOutputs:
        ...

    @abc.abstractmethod
    def refs(self, tab, picks, base=None) -> list:
        """Turn picks into stored references (I4.3). A QUERY: it reads the tab as last built and changes nothing --
        no edit, no revision, no undo step, no rebuild of this tab or of any tab that consumes it. A Part Studio
        only (EngineError for another kind).

        `base` (F3) picks against the model a feature dialog edits on instead of the last build: None (the last
        build), or {"feature": the id of the stored feature being edited (the model before it, as the desktop's
        dialog picks against), or None (a new feature: the model at the rollback bar, where it is added)}. The model
        is `base_outputs(tab, base["feature"])`; EngineError for an unknown feature or a malformed `base`. A new
        feature's base may carry "at" (I5.8, see `start_feature`): the model before index `at`.

        `picks` is a list of dicts, each {"part": part id (a sketch feature id for kinds "region", "sketch_line"
        and "sketch_point"), "kind": "face" | "edge" | "vertex" | "part" | "region" | "sketch_line" |
        "sketch_point", "index": the element's 1-based index (face, edge, vertex, region: the rule of "Element
        indices" above), "entity": a sketch entity id (sketch_line, sketch_point), "point": [x, y, z] (optional),
        "want": [kinds the selection field accepts, from freeshape.picking.WANTED]}. Raises BadPick for a pick that
        is malformed or names something the tab does not have.

        Returns one dict per pick, in order: {"ok": True, "kind": the item's kind, "ref": the reference as a
        feature's params store it, "name": its Element name or None} or {"ok": False, "code", "reason"}."""

    @abc.abstractmethod
    def measure(self, tab, picks):
        """The measurement of a selection (F38), by `freeshape.measure.measure`, the code behind the desktop's
        measure readout. A QUERY like `refs`: it reads the tab as last built and changes nothing. A Part Studio or an
        Assembly (EngineError for another kind).

        `picks` is a list of 1 to picking.MAX_PICKS picks in the `refs` shape without `want`. In an Assembly `part`
        is the instance's id and the element is read on the instance where it is placed. Faces, edges, parts and
        sketch regions are measured; a pick of another kind (a vertex, a sketch line) is checked and left out, as
        the desktop leaves it out. Raises BadPick for a malformed pick or one the tab has no element for.

        Returns None when nothing is left to measure or the measuring fails (the desktop shows nothing then), else
        {"title": text, "rows": [[label, value text], ...], "line": [[x, y, z], [x, y, z]] or None}: `line` joins
        the two measured points of a distance. One item gives its own facts, two the distances and angle between
        them, more the totals. A part's title is its name (in an Assembly the instance's name)."""

    @abc.abstractmethod
    def feature(self, tab, feature) -> dict:
        """One feature of a Part Studio as stored (I5.3), for a dialog that edits it. A QUERY, like `refs`: nothing
        changes. Returns {"feature": a deep copy of the feature dict ("id", "type", "name", "params", ...),
        "variables": {name: number}, the variables defined before the feature, "defaults": the params a new feature of
        its type starts with (a dialog fills in the ones an older feature lacks)}. EngineError for an unknown feature or
        a tab that is not a Part Studio."""

    @abc.abstractmethod
    def start_feature(self, tab, type, picks, at=None) -> dict:
        """A new feature of `type` as a dialog starts it (I6.1). A QUERY: nothing changes, no id is taken. `picks` is
        a list of the refs route's picks (1-based indices; `want` may be left out), possibly empty: they seed the
        feature's selection fields with dialog_schema.apply_preselection, run on this tab's built state. Returns
        {"feature": {"type", "name" (the next free one), "suppressed": False, "params": the defaults, no "id"},
         "variables": {name: number} before the insert position, "defaults": the same params,
         "fields": {key: [[kind, ref], ...]} the selection rows after preselection, "params": params the picks set
         besides the fields ("sketch", a Mate connector's stamp)}. BadPick for a pick the tab cannot read;
        EngineError for a type with no dialog or a tab that is not a Part Studio.

        `at` (I5.8, hosted: one person's own rollback bar) is where the feature goes instead of the stored rollback
        bar: an int from 0, clamped to the feature count; the picks then read the model before it. `base_outputs`,
        `preview` (as `submit_preview`), `sketch_frame` and `project_edge` take the same `at` for a new feature or
        a new sketch; an existing one ignores it. None everywhere is the stored rollback bar, as before."""

    @abc.abstractmethod
    def startable(self, tab, picks) -> dict:
        """{feature type: bool} for every type with a dialog: whether a tool of that type can start with `picks`
        (some pick fills one of its fields; with no picks every type can). A QUERY."""

    def preview(self, tab, feature, type, params) -> dict:
        """What a Part Studio would look like with a feature's proposed parameters (I5.4), for an open dialog. A
        QUERY, like `refs`: the committed model, the revision, the undo stack and the saved data are untouched, and
        no tab that consumes this one is rebuilt. `feature` is the id of the stored feature being edited (the model
        is rebuilt from the state before it, with `params` in its place, and stops there, as the desktop's dialog
        preview does), or None for a new feature of `type` (added where a new feature goes, the rollback bar). For an
        existing feature `type` must be its stored type. Returns
            {"preview": n, the tab's preview number (1, 2, ... per tab, in the order the requests were made),
             "feature": the feature id (None for a new one), "ok": bool,
             "outputs": a StudioOutputs of the previewed model (its revision, features, can_undo and can_redo are
                        the committed tab's; `errors` holds the previewed feature's error, if any; `manipulators`
                        holds the dialog's drag arrows, dialog_schema.manipulators, empty for most types; `removed`
                        the material a removing feature takes away, dialog_schema.removed_shape, else None), or None,
             "error": None, or a message naming the feature when it cannot build ("Extrude 1: ..."),
             "superseded": True only on a request a newer one replaced before it started (no outputs then)}.
        A preview that cannot build is an answer with "ok": False, not an exception. EngineError for an unknown
        feature, a type that does not match, or a tab that is not a Part Studio."""
        return self.submit_preview(tab, feature, type, params)[1].result()

    @abc.abstractmethod
    def hold_blob(self, tab, data) -> str:
        """Hold `data` (bytes: an image a Canvas will name, I12.2) among the blobs of the Part Studio `tab` and return
        its key, the sha256 hex of the bytes. The bytes are written beside the tab only if a feature of the tab names
        the key when it is saved; until then they live in memory and change nothing (no edit, no revision, not
        dirty). Holding the same bytes twice is the same key. EngineError for a tab that is not a Part Studio."""

    @abc.abstractmethod
    def get_blob(self, tab, key) -> bytes:
        """The bytes held (hold_blob) or stored under `key` for the Part Studio `tab`. A query. EngineError for a key
        the tab does not have (or one that is not 64 lowercase hex characters) or a tab that is not a Part Studio."""

    @abc.abstractmethod
    def base_outputs(self, tab, feature, at=None) -> "StudioOutputs":
        """The model an open feature dialog picks against (F3), as a StudioOutputs: the Part Studio built up to just
        before the stored feature `feature` (an id), or, for None (a new feature), up to the rollback bar. A QUERY,
        like `refs`: nothing changes. Its revision, features, can_undo and can_redo are the committed tab's; `errors`
        and `error_refs` are empty. `refs(tab, picks, {"feature": feature})` reads this model, with the same
        element indices. EngineError for an unknown feature or a tab that is not a Part Studio."""

    def display(self, tab, known) -> tuple:
        """(StudioDisplay, {mesh key: FSM1 bytes}) of a Part Studio tab (I1.2): its outputs with every part encoded
        placed (`encode.Encoder.display_part`), plus the encoded mesh of each key not in `known` (a set of mesh
        keys the caller already holds). A mesh whose key is in `known` is not tessellated. A QUERY: the ordinary
        outputs are unchanged. An Assembly tab gives an AssemblyDisplay the same way (I1.5); every other kind
        (Drawing, Variable Studio) gives its ordinary outputs and no blocks, so one route serves every tab."""
        raise EngineError(f"{type(self).__name__} does not build display manifests")

    @abc.abstractmethod
    def outputs_at(self, tab, index) -> "StudioOutputs":
        """The Part Studio as it would be with the rollback bar at `index` (I5.6: one person's rollback view in hosted
        mode), without moving the stored bar: a StudioOutputs built from `features[:index]`, the kind `outputs`
        returns. `index` is an int from 0; past the end, or None, means every feature (as `set_rollback` reads it).
        A QUERY, like `refs`: the stored rollback, the committed outputs, the revision, the undo stack and the
        saved data are untouched, and no tab that consumes this one is rebuilt. Its revision, can_undo and can_redo
        are the committed tab's; `rollback` is `index` (clamped); `errors`, `error_refs` and each FeatureOut's
        `error` are those of the features[:index] build. The tab keeps the last 8 such builds, keyed by a hash of
        the feature-list prefix (and what else changes the outputs), so a repeat is not rebuilt. EngineError for a
        bad `index` or a tab that is not a Part Studio."""

    @abc.abstractmethod
    def submit_preview(self, tab, feature, type, params, at=None) -> tuple:
        """`preview` without waiting: (n, Future of the answer). The process executor keeps at most one preview of a
        tab waiting behind the one its worker has: a newer request supersedes a waiting one, whose Future then
        answers {"preview": its n, "superseded": True, "ok": False, "outputs": None, ...}."""

    @abc.abstractmethod
    def sketch_frame(self, tab, plane, at=None) -> dict:
        """What a sketch session needs of a plane (I7.1). A QUERY, like `refs`: nothing changes. `plane` is a plane
        reference as a sketch feature's `plane` param stores it ({"kind": "std", "name"}, {"kind": "plane", "fid"},
        {"kind": "face", "face": a face reference}) or the id of an existing sketch feature (a string). Returns
            {"origin": [x, y, z], "xdir", "ydir", "normal": the sketch plane's frame in world coordinates,
             "edges": [{"pick": {"part", "kind": "edge", "index": 1-based, "want": ["edge"]}, a pick the refs route
                        accepts, "points": [[u, v], ...] the edge as a polyline in sketch coordinates,
                        "heights": [h, ...] each point's distance from the plane along its normal, signed, one for
                        one with "points": a client draws and hit tests the edge where it is, not where it lands on
                        the plane (FS-78),
                        "height": the largest distance of the edge from the plane, 0 for an edge lying in it}],
             "variables": {name: number, no "#"} the variables in force at the sketch: those defined before an existing
                          sketch feature, or before the rollback bar for a new one (as the desktop's Sketcher has them)},
        for every non-seam edge of the committed model. EngineError, naming the face, for a face that is not
        planar; EngineError for a reference that finds nothing, or a tab that is not a Part Studio."""

    @abc.abstractmethod
    def project_edge(self, tab, plane, pick, at=None) -> dict:
        """One model edge as the sketch entity the desktop's Use tool adds (I7.1). A QUERY. `plane` as in
        `sketch_frame`; `pick` a pick of kind "edge" (the refs route's format; `want` may be left out). Returns
            {"kind": "line" | "circle" | "arc" | "point",
             "entity": {"type": "line", "a", "b"} | {"type": "circle", "c", "r"} | {"type": "arc", "c", "p1", "p2"
                        (counter-clockwise from p1 to p2)} | {"type": "point", "p"}, each with "fixed": True, in
                        sketch coordinates,
             "ref": the reference the entity stores as `src` so it follows the part, or None}.
        EngineError for an edge that is neither straight nor circular on the plane; BadPick for a malformed pick."""

    @abc.abstractmethod
    def export(self, tab, fmt, parts, options) -> dict:
        """The tab as it is now (unsaved edits included) written to STEP or STL in a temporary file that is read back
        and removed (I11.3): {"data": bytes, "skipped": [names of the parts left out]}. `fmt` is "step" or "stl";
        `parts` the ids of the parts to write (a Part Studio; None for all of them); `options` the STL options
        {"defl", "angle", "ascii"} (ignored for STEP). The Part Studio's or Assembly's own `export` does the writing,
        as the desktop's export commands call it: surface bodies are left out of an STL and named in "skipped"; an
        Assembly writes its shown instances placed. A QUERY: nothing changes. EngineError for an unknown part id, a
        `parts` given for an Assembly, nothing left to write, or a tab that is not a Part Studio or Assembly."""

    # ------------------------------------------------------------------ mate dialogs (I10.5, freeshape/mate_session.py)
    @abc.abstractmethod
    def mate_dialog_open(self, tab, dialog, spec) -> dict:
        """Open a mate dialog `dialog` (an id the caller picks) on an Assembly tab: a MateSession kept in the tab (in
        its worker for the process executor) until `mate_dialog_close`. `spec` is {"type": a mate type, "picks":
        [(instance, "face" | "edge", 0-based index, point or None)]} for a new mate, or {"mate": id} for a stored one.
        A QUERY for the tab: no edit, no revision, no undo step; the session previews and puts the Assembly back
        (MateSession.preview_detached). Returns `mate_dialog_update`'s answer. EngineError with the desktop's
        message for an Assembly with fewer than two parts, an unknown type or mate, an id already open, or a tab
        that is not an Assembly."""

    @abc.abstractmethod
    def mate_dialog_update(self, tab, dialog, changes) -> dict:
        """Apply `changes` (mate_session.parse_changes's output) to the open mate dialog and preview it. A QUERY.
        Returns {**MateSession.view(), "placements": {instance id: 4x4} as previewed, "values": [{"dof", "label",
        "value", "unit"}], "error": a refused pick's message, else the previewed mate's error, else None,
        "dof": the previewed degrees of freedom}. EngineError for a dialog that is not open."""

    @abc.abstractmethod
    def mate_dialog_result(self, tab, dialog) -> dict:
        """The edit that accepts the open mate dialog: {"op": "add_mate" | "replace_mate", "mate": the mate}. A QUERY:
        the dialog stays open (the caller submits the edit, then closes it). EngineError with the desktop's message
        while a side is empty, or for a dialog that is not open, or an edited mate that is gone."""

    @abc.abstractmethod
    def mate_dialog_close(self, tab, dialog) -> None:
        """Forget the mate dialog (nothing changes; a dialog that is not open is no error)."""

    # ------------------------------------------------------------------ relation dialogs (I2.4, freeshape/relation_session.py)
    @abc.abstractmethod
    def relation_dialog_open(self, tab, dialog, spec) -> dict:
        """Open a relation dialog `dialog` (an id the caller picks) on an Assembly tab: a RelationSession kept in the
        tab (in its worker for the process executor) until `relation_dialog_close`. `spec` is {"type": a relation
        type} for a new relation, or {"relation": id} for a stored one. A QUERY for the tab: no edit, no revision, no
        undo step; the session previews and puts the Assembly back (RelationSession.preview_detached). Returns
        `relation_dialog_update`'s answer. EngineError for an Assembly with no mate, an unknown type or relation, an
        id already open, or a tab that is not an Assembly."""

    @abc.abstractmethod
    def relation_dialog_update(self, tab, dialog, changes) -> dict:
        """Apply `changes` (relation_session.parse_changes's output) to the open relation dialog and preview it. A
        QUERY. Returns {**RelationSession.view(), "placements": {instance id: 4x4} as previewed, "error": why the
        relation can't be stored or the solver's message for it, else None, "dof": the previewed degrees of
        freedom}. EngineError naming the key for a mate that does not fit its side (nothing is applied), or for a
        dialog that is not open."""

    @abc.abstractmethod
    def relation_dialog_result(self, tab, dialog) -> dict:
        """The edit that accepts the open relation dialog: {"op": "add_relation" | "replace_relation", "relation":
        the relation}. A QUERY: the dialog stays open (the caller submits the edit, then closes it). EngineError
        while a side is empty or the relation is one `_check_relation` refuses, or for a dialog that is not open, or
        an edited relation that is gone."""

    @abc.abstractmethod
    def relation_dialog_close(self, tab, dialog) -> None:
        """Forget the relation dialog (nothing changes; a dialog that is not open is no error)."""

    # ------------------------------------------------------------------ Standard parts (I2.6, freeshape/standard_insert.py)
    @abc.abstractmethod
    def plan_standard(self, tab, type, picks, params=None) -> dict:
        """What `insert_standard` would do with these picks (standard_insert.plan_insert), for the pane's summary. A
        QUERY: nothing changes. `type` and `picks` as the edit takes them; `params` the type's extra params (e.g.
        standard, point), which select the lengths. Returns
            {"type": type, "groups": [{"size", "targets": [target, ...], "lengths": [mm, ...], "default_length": mm or
             None}, ...], "unmatched": [target, ...]},
        a target being {"instance", "edge" (1-based), "diameter" (mm), "centre" (world [x, y, z])}. Both lists are
        empty when no pick finds a hole: the edit then inserts free instances. BadPick for a malformed pick or one
        naming an instance the tab does not have; EngineError for a type that is not installed or a tab that is not
        an Assembly."""

    # ------------------------------------------------------------------ the Link graph
    def rebuild_dependents(self, tab) -> list:
        """Rebuild the tabs that consume `tab`, each once, after the tabs they consume, and only those whose
        consumed output changed. `submit_edit` calls this; returns the tab ids rebuilt, in order."""
        return []

    def rebuild_count(self, tab) -> int:
        """How many times the engine rebuilt `tab` because an output it consumed changed (its own edits do
        not count: see `revision`)."""
        return self.links.graph.rebuilds.get(tab, 0)

    def rebuild_counts(self) -> dict:
        """{tab id: rebuild_count} for every tab rebuilt so far."""
        return dict(self.links.graph.rebuilds)

    def rebuild_order(self) -> list:
        """The tab ids the last `rebuild_dependents` rebuilt, in the order it rebuilt them."""
        return list(self.links.graph.last_order)

    def link_edges(self) -> list:
        """[(consumer tab id, upstream tab id)]: every output one tab has been handed from another."""
        return self.links.graph.edges()

    def close(self) -> None:
        """Close every tab (and so, in the process executor, end every worker)."""
        for tab, *_rest in list(self.tabs()):
            self.close_tab(tab)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
