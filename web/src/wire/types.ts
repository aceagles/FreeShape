/**
 * Typed Part Studio outputs, as decoded from GET /tabs/<id>/outputs.
 *
 * INDEX CONVENTION. Every index in these types is 0-based. The engine mixes two bases: Element names are keyed
 * by 1-based indices (face 1 is the first face) and `tri_face` holds 1-based face numbers, while `face_ranges`
 * and `edge_polys` are positional (entry 0 is face / edge 1). The decoder converts at the boundary: here face,
 * edge and vertex number i is engine index i + 1, and the `names` maps are keyed by the 0-based index. When a
 * message goes back to the server, add 1 to a face / edge / vertex index again.
 *
 * ZERO COPY. Arrays marked "view" are typed arrays over the response ArrayBuffer: keep that buffer alive and do
 * not write to them. `triangleFace` is the one derived array (the engine's 1-based `tri_face` minus 1).
 */

export type Vec3 = readonly [number, number, number]

/** The three kinds of topological element an Element name can name. */
export type ElementKind = 'face' | 'edge' | 'vertex'

/** Element names of one part: 0-based element index -> Element name. Sparse: an unnamed element has no entry. */
export interface ElementNames {
  readonly face: ReadonlyMap<number, string>
  readonly edge: ReadonlyMap<number, string>
  readonly vertex: ReadonlyMap<number, string>
}

/** A display mesh, in the studio's coordinates, millimetres. */
export interface PartMesh {
  /** View. 3 floats per vertex: x y z. Length 3 * vertexCount. */
  readonly positions: Float32Array
  /** View. Per-vertex normals, same order and length as `positions`. */
  readonly normals: Float32Array
  /** View. 3 per triangle; each value is a 0-based VERTEX index (corner k is positions[3k .. 3k+2]). */
  readonly indices: Uint32Array
  /** Derived, one entry per triangle: the 0-based face index of that triangle; -1 if the triangle has no face. */
  readonly triangleFace: Int32Array
  /**
   * Entry f is face f (0-based): its triangles are the triangle numbers start .. end - 1 (end exclusive), so its
   * corner indices are indices[3 * start .. 3 * end). Positional, in triangle numbers, not vertex indices.
   */
  readonly faceRanges: ReadonlyArray<readonly [start: number, end: number]>
  /** Entry e is edge e (0-based): a polyline, views of 3 floats per point, in order along the edge. */
  readonly edges: readonly Float32Array[]
  /** View. The shape's topological vertices, 3 floats each; vertex v (0-based) is vertices[3v .. 3v+2]. */
  readonly vertices: Float32Array
}

export interface Part {
  readonly id: string
  readonly name: string
  /** Display colour, r g b in 0..1 (an engine colour with an alpha keeps it as a fourth entry). */
  readonly color: readonly number[]
  readonly hidden: boolean
  /** View. zlib-compressed BREP text, no triangulation. */
  readonly brep: Uint8Array
  /** sha256 hex of the uncompressed BREP text. */
  readonly hash: string
  readonly names: ElementNames
  /** Null when the part has no mesh. */
  readonly mesh: PartMesh | null
  /** Per-face colour override: 0-based face index -> r g b. Null when no face has one. */
  readonly faceColors: ReadonlyMap<number, Vec3> | null
}

export interface SketchRegion {
  /** Centroid, 3 numbers. */
  readonly c: Vec3
  readonly area: number
  readonly loops: number
  readonly edges: number
}

export interface Sketch {
  readonly id: string
  readonly name: string
  /** The sketch plane in studio coordinates: a point, the x direction and the normal. */
  readonly plane: { readonly origin: Vec3; readonly xdir: Vec3; readonly normal: Vec3 }
  /** The solved sketch (Sketch.to_dict): points, entities, constraints. Opaque to the wire layer. */
  readonly sketch: Readonly<Record<string, unknown>>
  readonly regions: readonly SketchRegion[]
  /** Element names of the sketch's region compound; 0-based indices, as for a part. */
  readonly names: ElementNames
  /** Entry i is the Element name of regions[i], or null. */
  readonly regionNames: ReadonlyArray<string | null>
  readonly hash: string
  /**
   * Entry i is the outline of regions[i] in the sketch plane's (u, v): the outer loop, then one loop per hole, each a
   * list of [u, v] points. Missing or empty when the server sent none (an older server); an entry is empty when it could not make that one.
   */
  readonly outlines?: ReadonlyArray<ReadonlyArray<ReadonlyArray<readonly [number, number]>>>
  /** The curves of the letters of each text entity of the sketch, by entity id: a list of closed loops of [u, v] (card I3.14). Missing or empty from an older server. */
  readonly textOutlines?: Readonly<Record<string, ReadonlyArray<ReadonlyArray<readonly [number, number]>>>>
}

/**
 * An image a Canvas feature places on a plane or a flat face (card I12.1; `CanvasOut`). Not a part: no shape, no Element names.
 * The picture is drawn on the rectangle `origin` +/- `width`/2 along `xdir` and `height`/2 along `ydir`, left to right along
 * `xdir` and bottom to top along `ydir` AS THEY ARE: Rotation and both flips are already in the two directions (a flip reverses
 * one of them), so a viewer maps the picture along them without knowing about either.
 */
export interface Canvas {
  /** The canvas feature's id. */
  readonly id: string
  readonly name: string
  /** sha256 key of the image (PNG or JPEG): `GET .../images/<blob>`; "" while the bytes are held inline. */
  readonly blob: string
  /** The image centre. */
  readonly origin: Vec3
  readonly xdir: Vec3
  readonly ydir: Vec3
  readonly normal: Vec3
  /** mm, along `xdir` and `ydir`. */
  readonly width: number
  readonly height: number
  /** 0 (clear) to 100 (opaque). */
  readonly opacity: number
  readonly flipH: boolean
  readonly flipV: boolean
  /** A click picks it (the feature's own flag). */
  readonly selectable: boolean
  /** The eye in the feature list. */
  readonly hidden: boolean
  readonly filename: string
  /** [width, height] of the image in pixels. */
  readonly pixels: readonly [number, number] | readonly []
}

export interface MateConnector {
  readonly id: string
  readonly name: string
  /** Id of the owning part; "" for a sketch-owned connector. */
  readonly part: string
  /** Origin, z axis and x axis in the studio's coordinates. */
  readonly frame: { readonly o: Vec3; readonly z: Vec3; readonly x: Vec3 }
  readonly hash: string
  /** Id of the owning sketch feature; "" for a part-owned connector. */
  readonly sketch: string
}

/** A mate connector's frame: origin, z axis and x axis (the y axis is z x x). */
export interface Frame {
  readonly o: Vec3
  readonly z: Vec3
  readonly x: Vec3
}

/**
 * A mate connector an Assembly instance offers (card I10.3: `InstanceConnectorOut`): what its Part Studio publishes, or the
 * origin connector added to the instance. `id` is what a mate end names.
 */
export interface InstanceConnector {
  readonly id: string
  readonly name: string
  /** "connector": published by the Part Studio; "origin": added at the instance's origin. */
  readonly kind: 'connector' | 'origin'
  /** In the part's own coordinates. */
  readonly frame: Frame
  /** The same frame placed by the instance's transform. */
  readonly world: Frame
}

/** A construction plane: origin, x direction, normal. Keyed by its feature id in `planes`. */
export interface PlaneOut {
  readonly o: Vec3
  readonly x: Vec3
  readonly n: Vec3
}

/**
 * A construction axis: origin, unit direction, and the stretch [t0, t1] of the source geometry along it, in mm
 * from the origin (null when the axis has no extent). Keyed by feature id.
 */
export interface AxisOut {
  readonly o: Vec3
  readonly d: Vec3
  readonly span: readonly [number, number] | null
}

/**
 * One row of the feature list, in the order the features build (file order). Ids are stable across edits and
 * revisions: use them as React keys and in edits (`feature`, `ids`).
 */
export interface FeatureEntry {
  readonly id: string
  /** The feature type, for the icon: sketch, extrude, revolve, fillet, chamfer, shell, plane, axis, mirror,
   *  linear_pattern, circular_pattern, boolean, import, hole, variable, variable_studio_ref, derived,
   *  mate_connector, context, sweep, rib, loft, draft, split, move, thread, sm_base, sm_flange, sm_hem, sm_jog,
   *  sm_tab, sm_convert, delete_face, move_face, offset_surface, thicken, enclose, fill, delete_part, or
   *  `plugin:<id>` for a plugin's feature. An unknown type is shown with a generic icon. */
  readonly type: string
  /** The type's display label ("Extrude"); a Boundary surface (a loft) says "Boundary surface". */
  readonly label: string
  /** The row's text; what a rename changes. */
  readonly name: string
  /** The feature's own suppressed flag (a feature in a suppressed folder is not marked). */
  readonly suppressed: boolean
  /** The message the feature failed with, or null when it built. The same text as `errors[id]`. */
  readonly error: string | null
  /** Id of the folder the feature sits in (a `FolderEntry.id`), or null. */
  readonly folder: string | null
  /** The eye: a sketch, plane or axis hidden in the viewport. */
  readonly hidden: boolean
}

/** A feature-list folder. Draw it above its first member; its members are contiguous in `features`. */
export interface FolderEntry {
  readonly id: string
  readonly name: string
  /** Expanded in the list. */
  readonly open: boolean
  /** Every member is suppressed. */
  readonly suppressed: boolean
  /** How many members carry an error. */
  readonly failed: number
}

export interface StudioOutputs {
  readonly kind: 'studio'
  readonly tab: string
  readonly name: string
  /** Bumps on every edit applied to the tab. */
  readonly revision: number
  /** Feature id (or "" for the tab) -> message. */
  readonly errors: Readonly<Record<string, string>>
  /** Tab ids this tab read. */
  readonly consumes: readonly string[]
  /** The studio's parts, in the studio's order. */
  readonly parts: readonly Part[]
  /** Reference parts for display only; never the studio's own parts. */
  readonly context: readonly Part[]
  readonly sketches: readonly Sketch[]
  readonly connectors: readonly MateConnector[]
  /** The canvases (card I12.1), in feature order; [] for an older payload. */
  readonly canvases: readonly Canvas[]
  readonly variables: Readonly<Record<string, number>>
  readonly planes: Readonly<Record<string, PlaneOut>>
  readonly axes: Readonly<Record<string, AxisOut>>
  /** Failed feature id -> references to where it failed (as the engine sent them). */
  readonly errorRefs: Readonly<Record<string, readonly unknown[]>>
  /**
   * The feature tree. False when the payload predates it (an older server or recorded fixture): `features` and
   * `folders` are then empty, `rollback` is 0 and both `can` flags are false, so a panel should show "no tree
   * available" rather than an empty Part Studio. A payload with extra unknown fields still decodes.
   */
  readonly hasTree: boolean
  /** The features in file order (the order they build in), rolled-back ones included. */
  readonly features: readonly FeatureEntry[]
  /** Folders in the order of their first member. */
  readonly folders: readonly FolderEntry[]
  /**
   * The rollback position: features[0 .. rollback) are active, the rest are rolled back. Equal to
   * features.length when nothing is rolled back. Send this number as `set_rollback`'s `index` (0-based).
   */
  readonly rollback: number
  readonly canUndo: boolean
  readonly canRedo: boolean
  /** The drag arrows of the dialog being previewed. Only a preview has any; committed outputs give []. */
  readonly manipulators: readonly Manipulator[]
  /**
   * The material the previewed feature takes away (FS-78; dialog_schema.removed_shape): a Hole, a Boolean Subtract or
   * Intersect, a feature set to Remove or Intersect, a Chamfer or a Fillet, when it took something. Drawn as the desktop's red cut ghost.
   * Only a preview has one; committed outputs, and an older payload, give null.
   */
  readonly removed: PartMesh | null
  /** The configuration table as stored (I1.5); [] for an older payload or a studio with none. */
  readonly configs: readonly ConfigRow[]
  /** The row names, in order. */
  readonly configNames: readonly string[]
  /** Index into `configs` of the active row; 0 when there are none or the payload is older. */
  readonly activeConfig: number
}

/**
 * A part as a display manifest lists it (freeshape/engine/contract.py DisplayPart): what a window needs to place and
 * draw it, with the mesh named by key (`mesh`) and fetched apart as an FSM1 block (see mesh.ts), and no BREP.
 */
export interface DisplayPart {
  readonly id: string
  readonly name: string
  /** r g b in 0..1 (an engine colour with an alpha keeps it as a fourth entry). */
  readonly color: readonly number[]
  readonly hidden: boolean
  /** Hash of the part encoded placed (covers geometry and `loc`). */
  readonly hash: string
  readonly names: ElementNames
  /** Per-face colour override: 0-based face index -> r g b. Null when no face has one. */
  readonly faceColors: ReadonlyMap<number, Vec3> | null
  /**
   * The transform that places the mesh: 16 numbers ROW-MAJOR exactly as the server sends the 4 x 4 (element
   * 4 * row + column; the last row is 0 0 0 1), or null when the mesh is the part as it sits. A three.js Matrix4
   * wants column-major: use `Matrix4.set(...loc)` (it takes row-major), not `fromArray`.
   */
  readonly loc: readonly number[] | null
  /** The mesh key: the FSM1 block to draw this part with. Copies of one geometry share it. */
  readonly mesh: string
  /** Triangle count of the mesh, for ordering loads; 0 when the server did not count it. */
  readonly tris: number
  /** [min, max] corners of the part where it sits (placed), mm. */
  readonly bbox: readonly [Vec3, Vec3]
  /** The unplaced geometry's hash: copies of one part share it. */
  readonly group: string
}

/** One configuration row: variable expressions by name, and the ids of the features it suppresses. */
export interface ConfigRow {
  readonly name: string
  readonly vars: Readonly<Record<string, string>>
  readonly suppress: readonly string[]
}

/**
 * A drag arrow (dialog_schema.manipulators). The value is signed: along `dir` from `origin`. A drag to value v sets
 * the `field` param to |v| (twice that when `symmetric`) and the `flip` param to v < 0.
 */
export interface Manipulator {
  /** The param the arrow drives: "depth" (Extrude) or "offset" (Plane). */
  readonly field: string
  /** The param that takes the sign of a drag past the origin, or null. */
  readonly flip: string | null
  readonly origin: Vec3
  /** Unit vector. */
  readonly dir: Vec3
  /** The current signed distance along `dir`; half of the field when `symmetric`. */
  readonly value: number
  readonly symmetric: boolean
  /** "view": snap to a step the viewer picks from its zoom. */
  readonly snap: string
  /** The smallest absolute value a drag may give, or null. */
  readonly min: number | null
  /** The value as the desktop prints it, with its unit. */
  readonly label: string
}

/** A Part Studio's display manifest: its outputs with `parts` and `context` as {@link DisplayPart}s. */
export type StudioDisplay = Omit<StudioOutputs, 'parts' | 'context'> & {
  readonly parts: readonly DisplayPart[]
  readonly context: readonly DisplayPart[]
}

/**
 * A Part Studio as the client loads it (card I2.4): its display manifest, or full outputs (a dialog's base or preview).
 * For code that reads the features, sketches, planes and parts' names and colours, never a part's BREP or mesh arrays.
 */
export type StudioModel = StudioOutputs | StudioDisplay

/** Any other tab kind: the common fields only. */
export interface OtherOutputs {
  readonly kind: string
  readonly tab: string
  readonly name: string
  readonly revision: number
  readonly errors: Readonly<Record<string, string>>
  readonly consumes: readonly string[]
}

/** One instance of an Assembly: a part under a placement (card I8.1). */
export interface InstanceEntry {
  readonly id: string
  readonly name: string
  /** Key into `AssemblyOutputs.parts` (the part's content hash); null when the instance has no part. */
  readonly part: string | null
  /** Placement, row-major 4 x 4 as the engine sends it (the last row is 0 0 0 1). */
  readonly T: readonly (readonly number[])[]
  readonly hidden: boolean
  readonly fixed: boolean
  /** r g b in 0..1. */
  readonly color: readonly number[]
  /** The mate connectors the instance's part offers, placed by `T` (an older payload has none). */
  readonly connectors: readonly InstanceConnector[]
  /** A Standard part instance (its source is `kind: "standard"`): the type id and its params ("size", "length", ...); absent for any other. */
  readonly standard?: { readonly type: string; readonly params: Readonly<Record<string, unknown>> }
  /** What the mates leave the instance free to do; null or absent when nothing holds it (FS-78, `InstanceOut.free`). */
  readonly free?: InstanceFree | null
}

/**
 * The motions an instance's mates leave it, as the solver finds them (FS-78), in world coordinates: each turn about a unit
 * `axis` through `origin` (the point of the axis nearest the middle of the part), each slide along a unit `axis`. Both
 * empty: the mates hold the instance completely.
 */
export interface InstanceFree {
  readonly turn: readonly { readonly axis: Vec3; readonly origin: Vec3 }[]
  readonly slide: readonly { readonly axis: Vec3 }[]
}

/** One mate of an Assembly, as the read-only list shows it. */
export interface MateEntry {
  readonly id: string
  readonly name: string
  readonly type: string
  readonly suppressed: boolean
  /** Ids of the two instances the mate joins (the connectors' `instance`). */
  readonly a: string
  readonly b: string
  /** The world frames of the two ends (ConnectorOut.world); null for an end with no frame. */
  readonly ends: readonly [Frame | null, Frame | null]
}

/** One side of a relation: a freedom (`dof`, e.g. "rz", "tz") of a mate (`mate`, a `MateEntry.id`). */
export interface RelationEnd {
  readonly mate: string
  readonly dof: string
}

/** One relation of an Assembly: ties a freedom of one mate to a freedom of another (engine ops add_relation,
 * replace_relation, set_relation_suppressed, delete_relation). */
export interface RelationEntry {
  readonly id: string
  readonly name: string
  /** "linear" | "gear" | "rack_pinion" | "screw". */
  readonly type: string
  readonly a: RelationEnd
  readonly b: RelationEnd
  /** In the type's own unit (mm/mm, turns/turn or mm/rev). */
  readonly ratio: number
  readonly reverse: boolean
  readonly suppressed: boolean
  /** The solver's message for this relation; null when it holds. */
  readonly error: string | null
}

/** An Assembly's outputs. Indices in `parts` (Element names, faces, edges, vertices) are 0-based like a Part Studio's. */
export interface AssemblyOutputs {
  readonly kind: 'assembly'
  readonly tab: string
  readonly name: string
  readonly revision: number
  /** Instance or mate id (or "" for the tab) -> message. */
  readonly errors: Readonly<Record<string, string>>
  readonly consumes: readonly string[]
  /** Content hash -> part, shared by every instance of one part. */
  readonly parts: Readonly<Record<string, Part>>
  readonly instances: readonly InstanceEntry[]
  readonly mates: readonly MateEntry[]
  /** The relations between mate freedoms (an older payload has none). */
  readonly relations: readonly RelationEntry[]
  /** Degrees of freedom left after solving. */
  readonly dof: number
}

/** An Assembly's display manifest: its outputs with `parts` (hash -> part) as {@link DisplayPart}s. Instances keep their `T`;
 * a DisplayPart's `loc` places its mesh in the part's own frame, then the instance's `T` places that. */
export type AssemblyDisplay = Omit<AssemblyOutputs, 'parts'> & {
  readonly parts: Readonly<Record<string, DisplayPart>>
}

/** One row of a Variable Studio, in evaluation order. */
export interface VariableRow {
  readonly name: string
  readonly expression: string
}

/** A Variable Studio's outputs. `errors` maps a row index (as a string) to its message. */
export interface VariablesOutputs {
  readonly kind: 'variables'
  readonly tab: string
  readonly name: string
  readonly revision: number
  readonly errors: Readonly<Record<string, string>>
  readonly consumes: readonly string[]
  /** Name -> value of every row that evaluated. */
  readonly variables: Readonly<Record<string, number>>
  readonly rows: readonly VariableRow[]
}

/** A point on a Drawing's sheet: paper mm, y up, the origin at the sheet's bottom left corner. */
export type SheetPoint = readonly [number, number]

/** One drawn item of a Drawing's sheet (DrawingOutputs.items, DrawingDoc.items() in freeshape/drawing.py). A circle comes as an arc of 0 to 360 degrees. */
export type SheetItem =
  | { readonly kind: 'line'; readonly layer: string; readonly p0: SheetPoint; readonly p1: SheetPoint }
  | { readonly kind: 'arc'; readonly layer: string; readonly c: SheetPoint; readonly r: number; readonly a0: number; readonly a1: number }
  | { readonly kind: 'poly'; readonly layer: string; readonly pts: readonly SheetPoint[] }
  /** A filled triangle (an arrowhead). */
  | { readonly kind: 'tri'; readonly layer: string; readonly pts: readonly [SheetPoint, SheetPoint, SheetPoint] }
  /** Text at `at`: `height` is the capital height in mm, `angle` degrees anticlockwise; `halign` left | center | right, `valign` baseline | bottom | middle | center | top. */
  | {
      readonly kind: 'text'
      readonly layer: string
      readonly at: SheetPoint
      readonly text: string
      readonly height: number
      readonly angle: number
      readonly halign: string
      readonly valign: string
    }

/** One owner's items: `owner` is null for the border and title block, else a view or annotation id. */
export interface SheetGroup {
  readonly owner: string | null
  readonly items: readonly SheetItem[]
}

/** A view or an annotation of a Drawing, as much as the sheet viewer names it by. */
export interface DrawingPart {
  readonly id: string
  readonly type: string
  /** An annotation's paper point: where a dimension's text sits (card I4.8). */
  readonly pos?: SheetPoint
  /** A dimension's override text, shown instead of its value (card I4.8). */
  readonly text?: string
}

/**
 * What a client hit-tests to pick a dimension end in one view (DrawingOutputs.snap, card I4.7), paper mm: corners and
 * hole centres (`centre[k]` marks a hole centre), straight edges as drawn [ax, ay, bx, by], and round edges and holes
 * seen end-on [cx, cy, r].
 */
export interface ViewSnap {
  readonly points: readonly SheetPoint[]
  readonly centre: readonly boolean[]
  readonly lines: readonly (readonly [number, number, number, number])[]
  readonly circles: readonly (readonly [number, number, number])[]
}

/** A Drawing's outputs (card I4.2): the sheet and its picture, grouped by owner. */
export interface DrawingOutputs {
  readonly kind: 'drawing'
  readonly tab: string
  readonly name: string
  readonly revision: number
  readonly errors: Readonly<Record<string, string>>
  readonly consumes: readonly string[]
  /** [width, height] of the sheet in mm, as oriented. */
  readonly paper: SheetPoint
  /** The sheet size's name (A4 ... A0). */
  readonly size: string
  readonly portrait: boolean
  readonly views: readonly DrawingPart[]
  readonly annots: readonly DrawingPart[]
  /** The picture, in the order the engine draws it. */
  readonly groups: readonly SheetGroup[]
  /** Each view's snap data, by view id (card I4.8); empty from an older server. */
  readonly snap: Readonly<Record<string, ViewSnap>>
}

export type TabOutputs = StudioOutputs | AssemblyOutputs | VariablesOutputs | DrawingOutputs | OtherOutputs

/** What decodeDisplay gives: a Part Studio's or an Assembly's manifest, or the ordinary outputs of any other tab kind. */
export type TabDisplay = StudioDisplay | AssemblyDisplay | VariablesOutputs | DrawingOutputs | OtherOutputs

export function isStudio(o: TabOutputs): o is StudioOutputs {
  return o.kind === 'studio'
}

/** A Part Studio's manifest or full outputs, from a display reply. */
export function isStudioModel(o: TabDisplay): o is StudioDisplay {
  return o.kind === 'studio'
}

export function isVariables(o: TabOutputs): o is VariablesOutputs {
  return o.kind === 'variables' && 'rows' in o
}

export function isDrawing(o: TabOutputs): o is DrawingOutputs {
  return o.kind === 'drawing' && 'groups' in o
}

export function isAssembly(o: TabOutputs): o is AssemblyOutputs {
  return o.kind === 'assembly' && 'instances' in o
}
