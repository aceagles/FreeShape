import { DoubleSide, Matrix4, Ray, Mesh, Vector3 } from 'three'
import type { Intersection, Object3D } from 'three'
import type { MeshBVH } from 'three-mesh-bvh'
import type { DisplayPart, ElementKind, Part, PartMesh, StudioDisplay, StudioOutputs, Vec3 } from '../wire'
import { inRegion, visibleRegions } from '../sketch/regions'
import type { RegionShape } from '../sketch/regions'
import type { ViewCamera } from './camera'
import { axisEnds, DEFAULT_PLANES, eyeHidden } from './scene'
import type { BuiltScene } from './scene'
import { pickTriad } from './connectors'
import type { TriadSpec } from './connectors'
import type { CanvasSpec } from './canvases'
import type { SketchCurves } from './sketchCurves'

/**
 * Picking: what is under a view position. A port of `Viewport.pick` in freeshape/ui/viewport.py (the desktop's order
 * of precedence, its rule for hidden edges and vertices, how planes and axes compete with faces), with the card's
 * changes: larger tolerances that depend on the pointer, and a deterministic tie-break. It is a library: no
 * listeners, no drawing, no selection state. The pointer module's caller (card I4.2) turns a pen or finger position
 * into a call.
 *
 * What the desktop's `pick` can return, and what is here:
 *   face, edge, vertex, part ........ here (part only when the filter has `part` and not `face`, as on the desktop)
 *   plane (default and the studio's), axis ... here
 *   region ......................... here (card I7.13): the regions of a sketch the eye shows, found on the sketch plane
 *   connector ...................... here (card I10.3): a mate connector's triad, tried first (ahead of every face), as the
 *                                    desktop's `pick` does; only when the filter names `connector` (the DEFAULT_KINDS leave it out: a
 *                                    connector is picked as a field's value, never selected, in the desktop's own rule)
 *   canvas ......................... here (card I12.5): a Selectable canvas, picked as its feature (key = the feature id). It is
 *                                    behind a part face that is in front of it, ahead of the face it lies on and of the plane it is on
 *                                    (a sketch region on it comes first). `DEFAULT_KINDS` has it; the Select menu has no item for it
 *                                    (the desktop picks a canvas as a feature, whatever the menu says), so `filterKinds` adds it.
 *   sketch_line, sketch_point ....... here (FS-78): a curve or a point entity of a sketch the eye shows, found on screen among
 *                                    the strokes the view draws (sketchCurves.ts). A circle, arc or ellipse is also hit at its
 *                                    centre, which is where a Mate connector on it sits. Only when the filter names them
 *                                    (`DEFAULT_KINDS` leaves them out: they fill a dialog's field and are never selected).
 *                                    Tried after a triad and ahead of the parts; a part's edge or vertex nearer the pointer
 *                                    wins, and sketch geometry behind a face is not hit (it is not seen either).
 *
 * INDEX BASE. `index` is 0-based, as everywhere in the client (see wire/types.ts). Add 1 when it goes back to the
 * server. `name` is the Element name the outputs carry for it (null when the element has none), which needs no index.
 *
 * Order of precedence, as on the desktop: vertex, edge, axis, plane (when level with or in front of the nearest
 * face), then face. Vertices and edges count inside the pointer's tolerance; those behind the nearest face under
 * the pointer are skipped.
 *
 * ROOM. A tolerance wider than the thing beside it would leave that thing no place to be hit: a face 20 px wide between
 * two edges is all within a finger's 22 px of one of them. So an edge that would win gives way to the face under the
 * pointer when another edge (or another stretch of the same one, as around a small round face) lies on the far side of
 * the pointer and the winner is not within `ROOM_SHARE` of the room between them: the edge at d1 wins only while
 * d1 < ROOM_SHARE * (d1 + d2). The middle third of a narrow face is the face's, however narrow. A vertex gives way the
 * same way between two vertices, to the edge between them (or to the face). With the far one beyond twice the
 * tolerance the rule changes nothing. It applies only when something can take the place: an edge gives way only to a
 * face the filter allows and the pointer is over, so a pick for edges alone reaches as far as it always did.
 * The mesh has no table of which edges bound a face, so "the far side" is found on screen (`crowdedOut`), among the
 * edges and vertices a pick could return (the hidden ones do not count); that also measures the room that is seen.
 */

export type PickKind = 'face' | 'edge' | 'vertex' | 'part' | 'plane' | 'axis' | 'region' | 'connector' | 'canvas' | 'sketch_line' | 'sketch_point'

/** `touch` is a finger (the Pointer Events name); the pointer module's pen and mouse use the same words. */
export type PickPointer = 'pen' | 'touch' | 'mouse'

/** Screen-space reach, in CSS pixels, of each kind of pick. */
export interface Tolerances {
  vertex: number
  edge: number
  axis: number
}

/**
 * The card gives the pen 10 and a finger 22 (for vertices and edges alike). The mouse is not named by the card and
 * keeps the desktop's own: 9 for vertices, 7 for edges and axes.
 */
export const TOLERANCE: Readonly<Record<PickPointer, Tolerances>> = {
  pen: { vertex: 10, edge: 10, axis: 10 },
  touch: { vertex: 22, edge: 22, axis: 22 },
  mouse: { vertex: 9, edge: 7, axis: 7 },
}

/** What a pick considers when no filter is given: everything the scene has (the desktop leaves vertices out; the card puts them first). */
export const DEFAULT_KINDS: readonly PickKind[] = ['face', 'edge', 'vertex', 'plane', 'axis', 'region', 'canvas']

interface PickBase {
  /** Where, in the studio's coordinates (mm): the ray's hit on a face or plane, the nearest point of an edge or axis, the vertex. */
  readonly point: Vec3
}

/** A face, edge or vertex of a part. */
export interface ElementPick extends PickBase {
  readonly kind: 'face' | 'edge' | 'vertex'
  /** Id of the part. */
  readonly part: string
  /** 0-based index of the face, edge or vertex in the part. */
  readonly index: number
  /** The Element name, or null when the outputs carry none for it. */
  readonly name: string | null
  /** Screen distance from the pointer in CSS pixels: how far an edge or vertex was; null for a face (the ray hit it). */
  readonly distancePx: number | null
  /** Id of the Assembly instance the element is on (card I8.1); absent for a Part Studio, where `part` is the part's id. In an Assembly `part` is the part's hash. */
  readonly instance?: string
}

/** A whole part (the filter asked for parts, not faces). */
export interface PartPick extends PickBase {
  readonly kind: 'part'
  readonly part: string
  readonly index: -1
  readonly name: null
  readonly distancePx: null
}

/** A construction plane or axis; `key` is its feature id, or Top, Front, Right for the three default planes. */
export interface DatumPick extends PickBase {
  readonly kind: 'plane' | 'axis'
  readonly part: null
  readonly index: -1
  readonly name: null
  readonly key: string
  /** Screen distance for an axis; null for a plane. */
  readonly distancePx: number | null
}

/** A region of a sketch: `part` is the id of the sketch feature, `index` the 0-based region, `name` its Element name (null when it has none). */
export interface RegionPick extends PickBase {
  readonly kind: 'region'
  readonly part: string
  readonly index: number
  readonly name: string | null
  readonly distancePx: null
}

/**
 * A mate connector's triad (card I10.3). `key` is the connector's id: the mate_connector feature's id in a Part Studio; in an
 * Assembly the id of the connector the instance `instance` offers (what a mate end names). `point` is the triad's origin.
 * `distancePx` is how far from the triad (its nearest arm) the pointer was.
 */
export interface ConnectorPick extends PickBase {
  readonly kind: 'connector'
  readonly part: null
  readonly index: -1
  readonly name: null
  readonly key: string
  readonly instance?: string
  readonly distancePx: number
}

/** A Selectable canvas (card I12.5): `key` is the canvas feature's id; `point` is where the ray met its rectangle. */
export interface CanvasPick extends PickBase {
  readonly kind: 'canvas'
  readonly part: null
  readonly index: -1
  readonly name: null
  readonly key: string
  readonly distancePx: null
}

/**
 * A curve (`sketch_line`: a line, circle, arc, ellipse or spline) or a point entity (`sketch_point`) of a shown sketch (FS-78).
 * `part` is the sketch feature's id and `key` the sketch entity's id, which is what a reference to sketch geometry stores
 * (ADR 0011). `point` is the nearest point of the curve, or the centre when a circle or arc was hit at its centre.
 */
export interface SketchPick extends PickBase {
  readonly kind: 'sketch_line' | 'sketch_point'
  readonly part: string
  readonly index: -1
  readonly name: null
  readonly key: string
  readonly distancePx: number
}

export type PickHit = ElementPick | PartPick | DatumPick | RegionPick | ConnectorPick | CanvasPick | SketchPick

/** The pick a triad stands for. */
export function connectorHit(t: TriadSpec, distancePx: number): ConnectorPick {
  const base = { kind: 'connector', part: null, index: -1, name: null, key: t.id, point: t.o, distancePx } as const
  return t.instance === undefined ? base : { ...base, instance: t.instance }
}

export type PickFilter = ReadonlySet<PickKind> | readonly PickKind[]

/** A view position (CSS pixels from the top left) as a ray into the model: a point well in front of everything, looking along the view. */
export function viewRay(view: ViewCamera, x: number, y: number): Ray {
  const { back } = view.axes()
  return new Ray(view.unproject(x, y).addScaledVector(back, view.depthRadius * 8), back.clone().negate())
}

/** The nearest point where a ray meets a drawn part (the Context bodies too), or null. Shared with the controller's `pickPoint`. */
export function rayPoint(root: Object3D, ray: Ray): Vector3 | null {
  let best: Vector3 | null = null
  let bestDistance = Infinity
  root.updateMatrixWorld(true)
  root.traverse((o) => {
    const bvh = o.userData['bvh'] as MeshBVH | undefined
    if (!(o instanceof Mesh) || !bvh) return
    const local = ray.clone().applyMatrix4(o.matrixWorld.clone().invert())
    const hit = bvh.raycastFirst(local, DoubleSide)
    if (!hit) return
    const world = hit.point.clone().applyMatrix4(o.matrixWorld)
    const d = world.distanceTo(ray.origin)
    if (d < bestDistance) {
      bestDistance = d
      best = world
    }
  })
  return best
}

/** The Element name of a part's face, edge or vertex (wire elementName, for a Part Studio part or a {@link DisplayPart}). */
const nameOf = (part: Pick<Part, 'names'>, kind: ElementKind, index: number): string | null => part.names[kind].get(index) ?? null

/** What a picker reads of a studio: its outputs, or its display manifest (parts by mesh key, drawn by placedParts.ts). */
export type PickOutputs = StudioOutputs | StudioDisplay

/** Two screen distances closer than this (pixels) are equal; two depths closer than this (mm) are level. */
const TIE_PX = 1e-6
const TIE_MM = 1e-7

/** Depth the desktop allows between a face and what counts as level with it: 12 screen pixels (`scale * 3 * 4`). */
const LEVEL_PX = 12
/** The desktop's edge tolerance, which its 12 px of depth slack goes with. A larger tolerance gets proportionally more slack. */
const DESKTOP_EDGE_PX = 7

/** The share of the room between two opposite neighbours inside which the nearer one wins: the middle (1 - 2 * share) is left to what lies between. */
export const ROOM_SHARE = 1 / 3
/** Two neighbours are on opposite sides of the pointer when the directions to them are more than 120 degrees apart (a square corner is not opposite). */
const OPPOSITE_COS = -0.5

/** How far a rival can be and still crowd out a winner `d1` away: where d1 = ROOM_SHARE * (d1 + d2). */
export const crowdReach = (d1: number): number => (d1 * (1 - ROOM_SHARE)) / ROOM_SHARE

/**
 * Whether a winner `d1` px from the pointer, in the direction (ux, uy) (its nearest point less the pointer), has no claim
 * because a rival `d2` px away in the direction (vx, vy) is on the far side and the winner is outside its share of the
 * room between them. Shared with the Assembly's picker.
 */
export function crowdedOut(d1: number, ux: number, uy: number, d2: number, vx: number, vy: number): boolean {
  return d1 >= ROOM_SHARE * (d1 + d2) && ux * vx + uy * vy < OPPOSITE_COS * d1 * d2
}

interface PartEntry {
  readonly id: string
  readonly part: Part | DisplayPart
  readonly bvh: MeshBVH
  /** Where the part's object places its mesh (a Repeated part drawn by placement), and the inverse; null when the mesh is already where it sits. */
  readonly matrix: Matrix4 | null
  readonly inverse: Matrix4 | null
  /** A Context body: drawn translucent, picked only when nothing of the studio's own parts is (the desktop's "select through context"). */
  readonly context: boolean
  readonly triangleFace: Int32Array
  /** First edge and vertex of this part in the picker's flat tables. */
  readonly edgeStart: number
  readonly vertexStart: number
  readonly vertexCount: number
}

interface DatumPlane {
  readonly key: string
  readonly o: Vector3
  readonly x: Vector3
  readonly y: Vector3
  readonly n: Vector3
}

interface RegionPlane {
  readonly sketch: string
  readonly o: Vector3
  readonly x: Vector3
  readonly y: Vector3
  readonly n: Vector3
  readonly shapes: readonly RegionShape[]
  readonly names: ReadonlyArray<string | null>
}

interface DatumAxis {
  readonly key: string
  readonly a: Vector3
  readonly b: Vector3
}

const IDENTITY = new Matrix4()

/**
 * The hits of a world-space ray on a part, in world space. A part drawn by placement casts the ray in its mesh's own
 * frame (the BVH is the shared mesh's) and its hits are placed back: `point` where it sits, `distance` along the world
 * ray. `faceIndex` is the triangle's own number either way, so the mesh's triangleFace still names the face.
 */
function castAll(part: PartEntry, ray: Ray): Intersection[] {
  if (part.matrix === null) return part.bvh.raycast(ray, DoubleSide)
  return part.bvh.raycast(ray.clone().applyMatrix4(part.inverse!), DoubleSide).map((h) => toWorld(h, part.matrix!, ray))
}

function castFirst(part: PartEntry, ray: Ray): Intersection | null {
  if (part.matrix === null) return part.bvh.raycastFirst(ray, DoubleSide)
  const hit = part.bvh.raycastFirst(ray.clone().applyMatrix4(part.inverse!), DoubleSide)
  return hit ? toWorld(hit, part.matrix, ray) : null
}

function toWorld(h: Intersection, matrix: Matrix4, ray: Ray): Intersection {
  const point = h.point.clone().applyMatrix4(matrix)
  return { ...h, point, distance: point.clone().sub(ray.origin).dot(ray.direction) }
}

/**
 * What picking needs from one scene: the drawn parts' BVHs, edges and vertices, the planes and the axes. Built when
 * the outputs change (`new PickIndex(outputs, built)`); it caches the screen positions of every edge point and vertex
 * and recomputes them only when the camera changes, so a pick on every pen move costs one pass over flat arrays.
 * A part the eye hides has no mesh in the scene and so is not here: it cannot be hit.
 */
export class PickIndex {
  private readonly parts: PartEntry[] = []
  private readonly planes: DatumPlane[] = []
  private readonly axes: DatumAxis[] = []
  private readonly regions: RegionPlane[] = []
  private readonly planeHalf: number

  // flat tables over every drawn part, in the scene's order
  private edgeFirstPoint: Int32Array
  private edgePointCount: Int32Array
  private edgePart: Int32Array
  private edgeOfPart: Int32Array
  private edgePoints: Float32Array
  private vertexPart: Int32Array
  private vertexOfPart: Int32Array
  private vertexPoints: Float32Array

  // screen cache, valid for `cacheKey`: sx, sy, depth per edge point and vertex, and a screen box per edge
  private cacheKey = ''
  private edgeScreen = new Float64Array(0)
  private vertexScreen = new Float64Array(0)
  private edgeBox = new Float64Array(0)

  /** The mate connector triads drawn (card I10.3). */
  private readonly triads: readonly TriadSpec[]

  /** The canvases a pick can take (card I12.5): drawn, not hidden, not a dialog's preview. */
  private readonly canvases: readonly CanvasSpec[]

  /** The entities of the shown sketches (FS-78), as the view draws them. */
  private readonly sketches: readonly SketchCurves[]

  constructor(outputs: PickOutputs, built: Pick<BuiltScene, 'root' | 'stats'> & Partial<Pick<BuiltScene, 'triads' | 'canvases' | 'sketchCurves'>>) {
    this.triads = built.triads ?? []
    this.sketches = built.sketchCurves ?? []
    this.canvases = (built.canvases ?? []).filter((c) => c.selectable)
    const byId = new Map<string, Part | DisplayPart>()
    const contextIds = new Set<string>()
    for (const p of outputs.parts) byId.set(p.id, p)
    for (const p of outputs.context) {
      if (byId.has(p.id)) continue
      byId.set(p.id, p)
      contextIds.add(p.id)
    }
    const edgeFirst: number[] = []
    const edgeCount: number[] = []
    const edgePart: number[] = []
    const edgeOfPart: number[] = []
    const points: number[] = []
    const vertexPart: number[] = []
    const vertexOfPart: number[] = []
    const vertexPoints: number[] = []
    // the scene lists the studio's parts first and the Context bodies after them; a group marked `placedParts` (the
    // placed-parts layer, placedParts.ts) holds parts drawn by mesh key under their own placement
    built.root.updateMatrixWorld(true)
    const objects = built.root.children.flatMap((o) => (o.userData['placedParts'] === true ? o.children : [o]))
    const at = new Vector3()
    for (const o of objects) {
      const bvh = o.userData['bvh'] as MeshBVH | undefined
      const id = o.userData['partId'] as string | undefined
      if (!(o instanceof Mesh) || !bvh || id === undefined) continue
      const part = byId.get(id)
      // a part drawn by placement carries its mesh on its object: the manifest names it only by key
      const mesh = (o.userData['mesh'] as PartMesh | undefined) ?? (typeof part?.mesh === 'object' ? part.mesh : null)
      if (!part || !mesh) continue
      const matrix = o.matrixWorld.equals(IDENTITY) ? null : o.matrixWorld.clone()
      // edge points and vertices go in the tables where they sit, so the screen cache and every pick read them unchanged
      const push = (out: number[], src: ArrayLike<number>, i: number): void => {
        if (matrix === null) out.push(src[i] as number, src[i + 1] as number, src[i + 2] as number)
        else {
          at.set(src[i] as number, src[i + 1] as number, src[i + 2] as number).applyMatrix4(matrix)
          out.push(at.x, at.y, at.z)
        }
      }
      const pi = this.parts.length
      const edgeStart = edgeFirst.length
      for (let e = 0; e < mesh.edges.length; e++) {
        const poly = mesh.edges[e] as Float32Array
        edgeFirst.push(points.length / 3)
        edgeCount.push(Math.floor(poly.length / 3))
        edgePart.push(pi)
        edgeOfPart.push(e)
        for (let k = 0; k + 2 < poly.length; k += 3) push(points, poly, k)
      }
      const vertexStart = vertexPart.length
      for (let v = 0; v * 3 + 2 < mesh.vertices.length; v++) {
        vertexPart.push(pi)
        vertexOfPart.push(v)
        push(vertexPoints, mesh.vertices, 3 * v)
      }
      this.parts.push({
        id,
        part,
        bvh,
        matrix,
        inverse: matrix ? matrix.clone().invert() : null,
        context: contextIds.has(id),
        triangleFace: mesh.triangleFace,
        edgeStart,
        vertexStart,
        vertexCount: vertexPart.length - vertexStart,
      })
    }
    this.edgeFirstPoint = Int32Array.from(edgeFirst)
    this.edgePointCount = Int32Array.from(edgeCount)
    this.edgePart = Int32Array.from(edgePart)
    this.edgeOfPart = Int32Array.from(edgeOfPart)
    this.edgePoints = Float32Array.from(points)
    this.vertexPart = Int32Array.from(vertexPart)
    this.vertexOfPart = Int32Array.from(vertexOfPart)
    this.vertexPoints = Float32Array.from(vertexPoints)

    this.planeHalf = built.stats.planeHalf
    const frame = (key: string, o: Vec3, x: Vec3, n: Vec3): DatumPlane => {
      const xv = new Vector3(...x).normalize()
      const nv = new Vector3(...n)
      const y = new Vector3().crossVectors(nv, xv).normalize()
      return { key, o: new Vector3(...o), x: xv, y, n: nv.clone().normalize() }
    }
    // default planes that P switched off are not picked either
    // planes, axes, features and sketches are the same in outputs and a display manifest
    const studio = outputs as StudioOutputs
    const hid = eyeHidden(studio)
    for (const p of DEFAULT_PLANES) if (!(built.stats.hiddenDefaultPlanes ?? []).includes(p.name)) this.planes.push(frame(p.name, p.o, p.x, p.n))
    for (const [key, p] of Object.entries(outputs.planes)) if (!hid.has(key)) this.planes.push(frame(key, p.o, p.x, p.n))
    for (const [key, a] of Object.entries(outputs.axes)) {
      if (hid.has(key)) continue
      const [pa, pb] = axisEnds(a.o, a.d, a.span)
      this.axes.push({ key, a: pa, b: pb })
    }
    for (const r of visibleRegions(studio)) {
      const names = outputs.sketches.find((s) => s.id === r.sketch)?.regionNames ?? []
      this.regions.push({ sketch: r.sketch, o: new Vector3(...r.origin), x: new Vector3(...r.x), y: new Vector3(...r.y), n: new Vector3(...r.normal), shapes: r.shapes, names })
    }
  }

  /** Ids of the parts that can be hit (the drawn ones), in the scene's order. */
  get partIds(): string[] {
    return this.parts.map((p) => p.id)
  }

  /**
   * What is at (x, y), CSS pixels from the view's top left, for this kind of pointer, or null. `filter` limits the kinds
   * considered (default `DEFAULT_KINDS`). With Context bodies in the scene the studio's own geometry goes first, as the
   * desktop's "select through context" does: a face, edge, vertex or part of a studio part wins, otherwise everything is tried.
   */
  pick(view: ViewCamera, x: number, y: number, pointer: PickPointer, filter?: PickFilter): PickHit | null {
    const allowed = new Set<PickKind>(filter ?? DEFAULT_KINDS)
    // a triad is tried first, ahead of every face and edge behind it (the desktop's order)
    if (allowed.has('connector')) {
      const t = pickTriad(view, this.triads, x, y, pointer)
      if (t) return connectorHit(t.spec, t.distancePx)
    }
    this.project(view)
    const sketch = allowed.has('sketch_line') || allowed.has('sketch_point') ? this.sketchHit(view, x, y, pointer, allowed) : null
    const other = this.model(view, x, y, pointer, allowed)
    if (sketch === null) return other
    // a part's edge or vertex that is nearer the pointer than the sketch geometry keeps its place
    if (other && (other.kind === 'edge' || other.kind === 'vertex') && other.distancePx !== null && other.distancePx < sketch.distancePx - TIE_PX) return other
    return sketch
  }

  private model(view: ViewCamera, x: number, y: number, pointer: PickPointer, allowed: ReadonlySet<PickKind>): PickHit | null {
    if (this.parts.some((p) => p.context)) {
      const hit = this.pass(view, x, y, pointer, allowed, true)
      if (hit && (hit.kind === 'face' || hit.kind === 'edge' || hit.kind === 'vertex' || hit.kind === 'part')) return hit
    }
    return this.pass(view, x, y, pointer, allowed, false)
  }

  /**
   * The sketch geometry at (x, y): a point entity within the vertex tolerance first, then the nearest of the curves within
   * the edge tolerance and the centres of circles, arcs and ellipses within the vertex tolerance. Whatever lies behind a
   * drawn face is passed over. There are few of these, so nothing is cached.
   */
  private sketchHit(view: ViewCamera, x: number, y: number, pointer: PickPointer, allowed: ReadonlySet<PickKind>): SketchPick | null {
    const tol = TOLERANCE[pointer]
    const found: { kind: 'sketch_line' | 'sketch_point'; sketch: string; id: string; point: Vec3; d: number }[] = []
    const screen = (p: ArrayLike<number>, i: number) => view.project([p[i] as number, p[i + 1] as number, p[i + 2] as number])
    for (const sk of this.sketches) {
      for (const s of sk.strokes) {
        if (s.point) {
          if (!allowed.has('sketch_point')) continue
          const q = screen(s.pts, 0)
          const d = Math.hypot(q.x - x, q.y - y)
          if (d <= tol.vertex) found.push({ kind: 'sketch_point', sketch: sk.sketch, id: s.id, point: [s.pts[0] as number, s.pts[1] as number, s.pts[2] as number], d })
          continue
        }
        if (!allowed.has('sketch_line')) continue
        let best: { d: number; point: Vec3 } | null = null
        let a = screen(s.pts, 0)
        for (let i = 3; i + 2 < s.pts.length; i += 3) {
          const b = screen(s.pts, i)
          const vx = b.x - a.x
          const vy = b.y - a.y
          const len = vx * vx + vy * vy
          const t = len > 0 ? Math.min(1, Math.max(0, ((x - a.x) * vx + (y - a.y) * vy) / len)) : 0
          const d = Math.hypot(a.x + t * vx - x, a.y + t * vy - y)
          if (best === null || d < best.d) {
            const at = (k: number): number => (s.pts[i - 3 + k] as number) + t * ((s.pts[i + k] as number) - (s.pts[i - 3 + k] as number))
            best = { d, point: [at(0), at(1), at(2)] }
          }
          a = b
        }
        if (best !== null && best.d > tol.edge) best = null
        if (s.centre) {
          const q = view.project(s.centre)
          const d = Math.hypot(q.x - x, q.y - y)
          if (d <= tol.vertex && (best === null || d < best.d)) best = { d, point: s.centre }
        }
        if (best !== null) found.push({ kind: 'sketch_line', sketch: sk.sketch, id: s.id, point: best.point, d: best.d })
      }
    }
    // points before curves, then the nearest; equal distances keep the order drawn
    found.sort((p, q) => Number(q.kind === 'sketch_point') - Number(p.kind === 'sketch_point') || p.d - q.d)
    for (const f of found) {
      if (this.behindFace(view, f.point)) continue
      return { kind: f.kind, part: f.sketch, index: -1, name: null, key: f.id, point: f.point, distancePx: f.d }
    }
    return null
  }

  /** Whether a drawn face lies in front of the model point `p` by more than the depth the picker calls level. */
  private behindFace(view: ViewCamera, p: Vec3): boolean {
    const at = view.project(p)
    const ray = viewRay(view, at.x, at.y)
    const depth = new Vector3(p[0], p[1], p[2]).sub(ray.origin).dot(ray.direction)
    for (const part of this.parts) {
      const hit = castFirst(part, ray)
      if (hit && hit.distance < depth - view.scale * LEVEL_PX) return true
    }
    return false
  }

  /** The screen position of every edge point and vertex for this camera, cached until the camera changes. */
  private project(view: ViewCamera): void {
    const s = view.state()
    const key = [...s.target, s.scale, ...s.back, ...s.up, s.roll, s.width, s.height].join(',')
    if (key === this.cacheKey) return
    this.cacheKey = key
    const { right, up, back } = view.axes()
    const { target, scale } = view
    const hw = view.width / 2
    const hh = view.height / 2
    const project = (src: Float32Array, out: Float64Array): void => {
      for (let i = 0, o = 0; i + 2 < src.length; i += 3, o += 3) {
        const dx = (src[i] as number) - target.x
        const dy = (src[i + 1] as number) - target.y
        const dz = (src[i + 2] as number) - target.z
        out[o] = hw + (dx * right.x + dy * right.y + dz * right.z) / scale
        out[o + 1] = hh - (dx * up.x + dy * up.y + dz * up.z) / scale
        out[o + 2] = dx * back.x + dy * back.y + dz * back.z
      }
    }
    if (this.edgeScreen.length !== this.edgePoints.length) this.edgeScreen = new Float64Array(this.edgePoints.length)
    if (this.vertexScreen.length !== this.vertexPoints.length) this.vertexScreen = new Float64Array(this.vertexPoints.length)
    project(this.edgePoints, this.edgeScreen)
    project(this.vertexPoints, this.vertexScreen)
    const n = this.edgeFirstPoint.length
    if (this.edgeBox.length !== n * 4) this.edgeBox = new Float64Array(n * 4)
    for (let e = 0; e < n; e++) {
      let x0 = Infinity
      let x1 = -Infinity
      let y0 = Infinity
      let y1 = -Infinity
      const first = this.edgeFirstPoint[e] as number
      for (let k = 0; k < (this.edgePointCount[e] as number); k++) {
        const sx = this.edgeScreen[(first + k) * 3] as number
        const sy = this.edgeScreen[(first + k) * 3 + 1] as number
        if (sx < x0) x0 = sx
        if (sx > x1) x1 = sx
        if (sy < y0) y0 = sy
        if (sy > y1) y1 = sy
      }
      this.edgeBox[e * 4] = x0
      this.edgeBox[e * 4 + 1] = x1
      this.edgeBox[e * 4 + 2] = y0
      this.edgeBox[e * 4 + 3] = y1
    }
  }

  private pass(view: ViewCamera, x: number, y: number, pointer: PickPointer, allowed: ReadonlySet<PickKind>, skipContext: boolean): PickHit | null {
    const tol = TOLERANCE[pointer]
    const { back } = view.axes()
    const depthOf = (p: Vector3): number => p.clone().sub(view.target).dot(back)
    const ray = viewRay(view, x, y)
    const live = (p: PartEntry): boolean => !(skipContext && p.context)

    // the nearest face under the pointer: what hides edges and vertices, and competes with planes
    let face: { part: PartEntry; index: number; point: Vector3; z: number } | null = null
    let faceDistance = Infinity
    let anySolid = false
    if (allowed.has('face') || allowed.has('part') || allowed.has('edge') || allowed.has('vertex')) {
      for (const part of this.parts) {
        if (!live(part)) continue
        const hits = castAll(part, ray)
        if (hits.length === 0) continue
        let near = Infinity
        for (const h of hits) if (h.distance < near) near = h.distance
        // among hits level with the nearest (a pointer exactly on an edge between two faces) the lowest face index wins
        let pick: (typeof hits)[number] | null = null
        let pickFace = Infinity
        for (const h of hits) {
          if (h.distance > near + TIE_MM * (1 + near)) continue
          const f = part.triangleFace[h.faceIndex ?? -1] ?? -1
          const rank = f < 0 ? Infinity : f
          if (pick === null || rank < pickFace) {
            pick = h
            pickFace = rank
          }
        }
        if (pick && near < faceDistance - TIE_MM * (1 + near)) {
          faceDistance = near
          anySolid = true
          face = { part, index: pickFace === Infinity ? -1 : pickFace, point: pick.point.clone(), z: depthOf(pick.point) }
        }
      }
    }
    const faceZ = anySolid && face ? face.z : -Infinity
    const levelSlack = view.scale * LEVEL_PX
    // an edge, vertex or axis this far behind the nearest face is hidden by it; a larger tolerance allows more slack
    const hiddenSlack = view.scale * Math.max(LEVEL_PX, (LEVEL_PX / DESKTOP_EDGE_PX) * tol.edge)
    const visible = (z: number): boolean => z >= faceZ - hiddenSlack
    // a face that would be returned if nothing nearer took the pick: what an edge or vertex short of room gives way to
    const facePickable = face !== null && (allowed.has('part') || (allowed.has('face') && face.index >= 0))
    // a vertex that is short of room (see ROOM): returned only if no edge and no face takes its place
    let squeezedVertex: ElementPick | null = null

    if (allowed.has('vertex')) {
      let best: { d: number; z: number; v: number } | null = null
      const n = this.vertexPart.length
      for (let v = 0; v < n; v++) {
        if (!live(this.parts[this.vertexPart[v] as number] as PartEntry)) continue
        const dx = (this.vertexScreen[v * 3] as number) - x
        const dy = (this.vertexScreen[v * 3 + 1] as number) - y
        const d = Math.hypot(dx, dy)
        if (d > tol.vertex) continue
        const z = this.vertexScreen[v * 3 + 2] as number
        if (!visible(z)) continue
        if (best === null || d < best.d - TIE_PX || (Math.abs(d - best.d) <= TIE_PX && z > best.z + TIE_MM)) best = { d, z, v }
      }
      if (best) {
        const part = this.parts[this.vertexPart[best.v] as number] as PartEntry
        const index = this.vertexOfPart[best.v] as number
        const p = this.vertexPoints
        const hit: ElementPick = {
          kind: 'vertex',
          part: part.id,
          index,
          name: nameOf(part.part, 'vertex', index),
          point: [p[best.v * 3] as number, p[best.v * 3 + 1] as number, p[best.v * 3 + 2] as number],
          distancePx: best.d,
        }
        let crowded = false
        if (best.d > TIE_PX && (allowed.has('edge') || facePickable)) {
          const ux = (this.vertexScreen[best.v * 3] as number) - x
          const uy = (this.vertexScreen[best.v * 3 + 1] as number) - y
          const reach = crowdReach(best.d)
          for (let v = 0; v < n && !crowded; v++) {
            if (v === best.v || !live(this.parts[this.vertexPart[v] as number] as PartEntry)) continue
            const vx = (this.vertexScreen[v * 3] as number) - x
            const vy = (this.vertexScreen[v * 3 + 1] as number) - y
            if (Math.abs(vx) > reach || Math.abs(vy) > reach || !visible(this.vertexScreen[v * 3 + 2] as number)) continue
            crowded = crowdedOut(best.d, ux, uy, Math.hypot(vx, vy), vx, vy)
          }
        }
        if (!crowded) return hit
        squeezedVertex = hit
      }
    }

    if (allowed.has('edge')) {
      let best: { d: number; z: number; e: number; at: number; t: number } | null = null
      const n = this.edgeFirstPoint.length
      const reach = tol.edge
      for (let e = 0; e < n; e++) {
        if (!live(this.parts[this.edgePart[e] as number] as PartEntry)) continue
        if (x < (this.edgeBox[e * 4] as number) - reach || x > (this.edgeBox[e * 4 + 1] as number) + reach) continue
        if (y < (this.edgeBox[e * 4 + 2] as number) - reach || y > (this.edgeBox[e * 4 + 3] as number) + reach) continue
        const first = this.edgeFirstPoint[e] as number
        const count = this.edgePointCount[e] as number
        for (let k = 0; k + 1 < count; k++) {
          const i = (first + k) * 3
          const ax = this.edgeScreen[i] as number
          const ay = this.edgeScreen[i + 1] as number
          const bx = this.edgeScreen[i + 3] as number
          const by = this.edgeScreen[i + 4] as number
          const abx = bx - ax
          const aby = by - ay
          const l2 = abx * abx + aby * aby || 1e-12
          let t = ((x - ax) * abx + (y - ay) * aby) / l2
          t = t < 0 ? 0 : t > 1 ? 1 : t
          const d = Math.hypot(ax + t * abx - x, ay + t * aby - y)
          if (d > reach) continue
          const za = this.edgeScreen[i + 2] as number
          const z = za + t * ((this.edgeScreen[i + 5] as number) - za)
          if (!visible(z)) continue
          if (best === null || d < best.d - TIE_PX || (Math.abs(d - best.d) <= TIE_PX && z > best.z + TIE_MM)) best = { d, z, e, at: i / 3, t }
        }
      }
      if (best) {
        const part = this.parts[this.edgePart[best.e] as number] as PartEntry
        const index = this.edgeOfPart[best.e] as number
        const p = this.edgePoints
        const a = best.at * 3
        const point: Vec3 = [
          (p[a] as number) + best.t * ((p[a + 3] as number) - (p[a] as number)),
          (p[a + 1] as number) + best.t * ((p[a + 4] as number) - (p[a + 1] as number)),
          (p[a + 2] as number) + best.t * ((p[a + 5] as number) - (p[a + 2] as number)),
        ]
        // short of room over a face that can be picked, the edge gives way to it (see ROOM); the second pass runs only then
        let crowded = false
        if (facePickable && best.d > TIE_PX) {
          const s = this.edgeScreen
          const b = best.at * 3
          const ux = (s[b] as number) + best.t * ((s[b + 3] as number) - (s[b] as number)) - x
          const uy = (s[b + 1] as number) + best.t * ((s[b + 4] as number) - (s[b + 1] as number)) - y
          const far = crowdReach(best.d)
          for (let e = 0; e < n && !crowded; e++) {
            if (!live(this.parts[this.edgePart[e] as number] as PartEntry)) continue
            if (x < (this.edgeBox[e * 4] as number) - far || x > (this.edgeBox[e * 4 + 1] as number) + far) continue
            if (y < (this.edgeBox[e * 4 + 2] as number) - far || y > (this.edgeBox[e * 4 + 3] as number) + far) continue
            const first = this.edgeFirstPoint[e] as number
            const count = this.edgePointCount[e] as number
            for (let k = 0; k + 1 < count && !crowded; k++) {
              const i = (first + k) * 3
              const ax = s[i] as number
              const ay = s[i + 1] as number
              const abx = (s[i + 3] as number) - ax
              const aby = (s[i + 4] as number) - ay
              const l2 = abx * abx + aby * aby || 1e-12
              let t = ((x - ax) * abx + (y - ay) * aby) / l2
              t = t < 0 ? 0 : t > 1 ? 1 : t
              const vx = ax + t * abx - x
              const vy = ay + t * aby - y
              const d = Math.hypot(vx, vy)
              if (d > far) continue
              const za = s[i + 2] as number
              if (!visible(za + t * ((s[i + 5] as number) - za))) continue
              crowded = crowdedOut(best.d, ux, uy, d, vx, vy)
            }
          }
        }
        if (!crowded) return { kind: 'edge', part: part.id, index, name: nameOf(part.part, 'edge', index), point, distancePx: best.d }
      }
    }
    // no edge took the squeezed vertex's place and no face can: it keeps the pick
    if (squeezedVertex && !facePickable) return squeezedVertex

    if (allowed.has('axis')) {
      let best: { d: number; key: string; point: Vec3 } | null = null
      for (const ax of this.axes) {
        const a = this.screen(view, ax.a)
        const b = this.screen(view, ax.b)
        const abx = b.x - a.x
        const aby = b.y - a.y
        const l2 = abx * abx + aby * aby || 1e-12
        let t = ((x - a.x) * abx + (y - a.y) * aby) / l2
        t = t < 0 ? 0 : t > 1 ? 1 : t
        const d = Math.hypot(a.x + t * abx - x, a.y + t * aby - y)
        if (d > tol.axis || !visible(a.z + t * (b.z - a.z))) continue
        if (best === null || d < best.d - TIE_PX) {
          const q = ax.a.clone().lerp(ax.b, t)
          best = { d, key: ax.key, point: [q.x, q.y, q.z] }
        }
      }
      if (best) return { kind: 'axis', part: null, index: -1, name: null, key: best.key, point: best.point, distancePx: best.d }
    }

    // planes win when they are in front of, or level with, the nearest face
    let plane: { depth: number; key: string; point: Vector3 } | null = null
    if (allowed.has('plane')) {
      const d = ray.direction
      for (const pl of this.planes) {
        const denom = d.dot(pl.n)
        if (Math.abs(denom) < 1e-9) continue
        const t = pl.o.clone().sub(ray.origin).dot(pl.n) / denom
        if (t <= 0) continue
        const q = ray.origin.clone().addScaledVector(d, t)
        const rel = q.clone().sub(pl.o)
        if (Math.abs(rel.dot(pl.x)) <= this.planeHalf && Math.abs(rel.dot(pl.y)) <= this.planeHalf && (plane === null || t < plane.depth - TIE_MM)) {
          plane = { depth: t, key: pl.key, point: q }
        }
      }
    }
    const faceWanted = allowed.has('face') || allowed.has('part')
    // a sketch's region, on its plane: in front of the nearest face or level with it, and before the plane it lies in
    if (allowed.has('region')) {
      let region: { depth: number; r: RegionPlane; shape: RegionShape; point: Vector3 } | null = null
      const d = ray.direction
      for (const r of this.regions) {
        const denom = d.dot(r.n)
        if (Math.abs(denom) < 1e-9) continue
        const t = r.o.clone().sub(ray.origin).dot(r.n) / denom
        if (t <= 0 || (region !== null && t >= region.depth - TIE_MM)) continue
        const q = ray.origin.clone().addScaledVector(d, t)
        const rel = q.clone().sub(r.o)
        const u = rel.dot(r.x)
        const v = rel.dot(r.y)
        const shape = r.shapes.find((s) => inRegion(s, u, v))
        if (shape) region = { depth: t, r, shape, point: q }
      }
      if (region && (face === null || !faceWanted || region.depth <= faceDistance + levelSlack)) {
        const p = region.point
        return { kind: 'region', part: region.r.sketch, index: region.shape.index, name: region.r.names[region.shape.index] ?? null, point: [p.x, p.y, p.z], distancePx: null }
      }
    }
    // a Selectable canvas: behind a face in front of it, and ahead of the plane it lies in (a region on it came first)
    if (allowed.has('canvas')) {
      let canvas: { depth: number; c: CanvasSpec; point: Vector3 } | null = null
      const d = ray.direction
      for (const c of this.canvases) {
        const denom = d.dot(c.normal)
        if (Math.abs(denom) < 1e-9) continue
        const t = c.origin.clone().sub(ray.origin).dot(c.normal) / denom
        if (t <= 0 || (canvas !== null && t >= canvas.depth - TIE_MM)) continue
        const q = ray.origin.clone().addScaledVector(d, t)
        const rel = q.clone().sub(c.origin)
        if (Math.abs(rel.dot(c.x)) <= c.width / 2 && Math.abs(rel.dot(c.y)) <= c.height / 2) canvas = { depth: t, c, point: q }
      }
      if (canvas && (face === null || !faceWanted || canvas.depth <= faceDistance + levelSlack) && (plane === null || canvas.depth <= plane.depth + levelSlack)) {
        const p = canvas.point
        return { kind: 'canvas', part: null, index: -1, name: null, key: canvas.c.id, point: [p.x, p.y, p.z], distancePx: null }
      }
    }
    if (plane && (face === null || !faceWanted || plane.depth <= faceDistance + levelSlack)) {
      return { kind: 'plane', part: null, index: -1, name: null, key: plane.key, point: [plane.point.x, plane.point.y, plane.point.z], distancePx: null }
    }
    if (face && faceWanted) {
      const point: Vec3 = [face.point.x, face.point.y, face.point.z]
      if (!allowed.has('face')) return { kind: 'part', part: face.part.id, index: -1, name: null, point, distancePx: null }
      if (face.index >= 0) {
        return { kind: 'face', part: face.part.id, index: face.index, name: nameOf(face.part.part, 'face', face.index), point, distancePx: null }
      }
    }
    return null
  }

  private screen(view: ViewCamera, p: Vector3): { x: number; y: number; z: number } {
    const { right, up, back } = view.axes()
    const d = p.clone().sub(view.target)
    return { x: view.width / 2 + d.dot(right) / view.scale, y: view.height / 2 - d.dot(up) / view.scale, z: d.dot(back) }
  }
}
