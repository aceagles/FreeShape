import {
  BufferAttribute,
  Color,
  BufferGeometry,
  DoubleSide,
  Group,
  LineBasicMaterial,
  LineLoop,
  LineDashedMaterial,
  Line,
  Mesh,
  MeshBasicMaterial,
  PointsMaterial,
  Points,
  Vector3,
} from 'three'
import type { Material, ShaderMaterial } from 'three'
import { LineMaterial } from 'three/addons/lines/LineMaterial.js'
import { LineSegments2 } from 'three/addons/lines/LineSegments2.js'
import { LineSegmentsGeometry } from 'three/addons/lines/LineSegmentsGeometry.js'
import { MeshBVH } from 'three-mesh-bvh'
import { color, sceneColor, sceneDraw } from '../theme/tokens'
import type { Part, PartMesh, StudioOutputs, Vec3 } from '../wire'
import { edgeColor, rgb } from './colors'
import type { Bounds, Triple } from './camera'
import { MIN_HALF } from './camera'
import { LookOverlay, strokeKey } from './looks'
import type { LookItem, LookSources, OtherLook } from './looks'
import { buildSketchCurves } from './sketchCurves'
import type { Eye, SketchCurves, SketchStroke } from './sketchCurves'
import { buildSketchRegions } from './sketchRegions'
import type { DrawnRegion } from './sketchRegions'
import { setLook, shadedMaterial } from './shading'
import { buildTriads, studioTriads } from './connectors'
import type { TriadSpec } from './connectors'
import { buildCanvases, canvasesToDraw } from './canvases'
import type { CanvasSpec, TextureCache } from './canvases'

export interface SceneStats {
  /** Meshes drawn for the studio's own parts (hidden parts are not drawn). */
  parts: number
  /** The same count under its plain name: parts the studio has that are drawn (not hidden by the eye). */
  visibleParts: number
  /** Parts the studio has that the eye hides: not drawn, no mesh and no BVH in the scene. */
  hiddenParts: number
  /** Ids of the drawn parts, in the studio's order. */
  visiblePartIds: string[]
  /** Colour each drawn part is built with (its base colour, r g b in 0..1; a face override is not in it). */
  partColors: Record<string, number[]>
  /** Test hook (I1.1): each drawn part's size in mm along x, y and z (the extent of its mesh), so a spec reads a depth change off the part. */
  partSizes: Record<string, [number, number, number]>
  /** Half-size of the default planes, mm. */
  planeHalf: number
  /** Reference parts drawn translucent. */
  context: number
  /** Faces of the drawn parts. */
  faces: number
  /** Edge polylines of the drawn parts. */
  edges: number
  triangles: number
  /** Planes drawn: the three default ones plus the studio's own. */
  planes: number
  axes: number
  /** Sketch regions drawn (those of sketches the eye shows). */
  sketchRegions: number
  /** Curves and point entities drawn of the sketches the eye shows (card F40), and how many of them are construction (drawn dashed). */
  sketchCurves: number
  sketchConstruction: number
  /** Centres of circles, arcs and ellipses drawn as dots (FS-78): 0 unless a field that takes sketch geometry is active. */
  sketchCentres: number
  /** Parts of a dialog's preview drawn as the translucent ghost over the model (see SceneOptions.ghost). */
  ghostParts: number
  /** A preview that takes material away (FS-78): the base parts it replaces, drawn see-through (and still picked). */
  cutParts: number
  /** Triangles of the red ghost of the material that preview takes away; 0 when none is drawn. */
  removedTriangles: number
  /** The default planes the tab's view state hides (not drawn, not picked); a plane a person made follows its eye. */
  hiddenDefaultPlanes: string[]
  /** Parts drawn see-through by Shift+T. */
  transparentParts: number
  /** Mate connector triads drawn (card I10.3). */
  connectors: number
  /** Canvases drawn (card I12.5): the studio's own that the eye shows, and a dialog's preview ones. */
  canvases: number
}

/** What the hook says before any scene: nothing drawn. */
export const EMPTY_STATS: SceneStats = {
  parts: 0,
  visibleParts: 0,
  hiddenParts: 0,
  visiblePartIds: [],
  partColors: {},
  partSizes: {},
  planeHalf: 0,
  context: 0,
  faces: 0,
  edges: 0,
  triangles: 0,
  planes: 0,
  axes: 0,
  sketchRegions: 0,
  sketchCurves: 0,
  sketchConstruction: 0,
  sketchCentres: 0,
  ghostParts: 0,
  cutParts: 0,
  removedTriangles: 0,
  hiddenDefaultPlanes: [],
  transparentParts: 0,
  connectors: 0,
  canvases: 0,
}

export interface SceneOptions {
  /** Half-size the default planes keep when nothing is drawn (something was a moment ago). */
  keepPlaneHalf?: number | null
  /** Part to draw highlighted. */
  selectedPart?: string | null
  /**
   * A feature dialog's preview (card F3), drawn over the model translucent in the accent colour: each of its parts the
   * drawn outputs do not have as they are (`ghostParts`). It is never picked and never highlighted: while a dialog is
   * open the drawn outputs are the model the dialog picks against, and the ghost only shows what the feature would make.
   * A ghost that carries `removed` (a feature that takes material away, FS-78) is drawn as the desktop draws a cut
   * (#57): the base parts it replaces see-through (still picked), its result solid in the part's own colour, and the
   * material it takes away as a red ghost.
   */
  ghost?: StudioOutputs | null
  /** Default planes not to draw (by name). The studio's own planes follow their eyes. */
  hiddenPlanes?: readonly string[]
  /** Ids of parts drawn see-through, like a Context body (Shift+T). They are still picked as parts. */
  transparent?: ReadonlySet<string>
  /** Draw the mate connectors (K); true when left out. */
  connectors?: boolean
  /** Draw the centres of the shown sketches' circles, arcs and ellipses (FS-78: a field that takes sketch geometry is active). */
  sketchCentres?: boolean
  /** The pictures of the canvases (card I12.5); null or absent: the canvases' rectangles wait for ever (nothing is drawn). */
  images?: TextureCache | null
  /**
   * The parts are drawn elsewhere (card I2.4: the placed-parts layer draws a display manifest's parts as their meshes
   * arrive) and this is the unpadded box round them, or null for none: the planes, `bounds`, `hasModel` and `fitBounds`
   * follow it in place of `outputs.parts`, which are then not drawn.
   */
  model?: { lo: readonly number[]; hi: readonly number[] } | null
}

/** How opaque the preview ghost is: the model under it still reads, and so does the shape of the result. */
export const GHOST_ALPHA = 0.45
/** How far a ghost part's colour goes from its own toward the accent colour. */
const GHOST_TINT = 0.6

/**
 * The red of the material a cut takes away, and how opaque it is: the desktop's history.GHOST_COLORS["removed"], which
 * its Extrude dialog draws over a Remove (#57).
 */
export const REMOVED_RGB: readonly [number, number, number] = [0.85, 0.15, 0.12]
export const REMOVED_ALPHA = 0.55

/** Ids of the parts of `base` that the preview `ghost` takes away or changes: drawn see-through under a cut's result. */
export function replacedParts(ghost: StudioOutputs, base: StudioOutputs): Set<string> {
  const now = new Map(ghost.parts.map((p) => [p.id, p.hash]))
  return new Set(base.parts.filter((p) => !p.hidden && now.get(p.id) !== p.hash).map((p) => p.id))
}

/** Parts of the preview `ghost` that `base` does not have as they are: a new part, or one whose BREP hash differs. */
export function ghostParts(ghost: StudioOutputs, base: StudioOutputs): Part[] {
  const had = new Map(base.parts.filter((p) => !p.hidden).map((p) => [p.id, p.hash]))
  return ghost.parts.filter((p) => !p.hidden && p.mesh !== null && had.get(p.id) !== p.hash)
}

/**
 * The ghost of one preview part: shaded faces only, translucent, drawn over coincident faces of the model. No BVH, so nothing picks it.
 * `cut`: the result of a feature that takes material away, drawn solid in the part's own colour over its see-through base (FS-78).
 */
function ghostMesh(part: Part, mesh: PartMesh, materials: Material[], cut = false): Mesh {
  const g = new BufferGeometry()
  g.setAttribute('position', new BufferAttribute(mesh.positions, 3))
  g.setAttribute('normal', new BufferAttribute(mesh.normals, 3))
  g.setIndex(new BufferAttribute(mesh.indices, 1))
  const own = colorOf(part)
  // the accent as plain 0..1 numbers, like the part colours (as previewTint does), not through three's colour management
  const accent = [1, 3, 5].map((i) => parseInt(color.accent.slice(i, i + 2), 16) / 255)
  const tint = cut ? 0 : GHOST_TINT
  const c: Rgb = [0, 1, 2].map((i) => own[i]! * (1 - tint) + accent[i]! * tint) as unknown as Rgb
  const m = shadedMaterial(rgb(c), { alpha: cut ? 1 : GHOST_ALPHA })
  // the model's faces are pushed back (shadedMaterial); the ghost is pulled forward so a face both have shows the ghost
  m.polygonOffsetFactor = -1
  m.polygonOffsetUnits = -1
  materials.push(m)
  const out = new Mesh(g, m)
  out.name = `ghost:${part.id}`
  out.renderOrder = 5
  return out
}

/** The red ghost of the material a cut takes away (FS-78): translucent, pulled in front of the result's walls it shares, never picked. */
function removedMesh(mesh: PartMesh, materials: Material[]): Mesh {
  const g = new BufferGeometry()
  g.setAttribute('position', new BufferAttribute(mesh.positions, 3))
  g.setAttribute('normal', new BufferAttribute(mesh.normals, 3))
  g.setIndex(new BufferAttribute(mesh.indices, 1))
  const m = shadedMaterial(rgb(REMOVED_RGB), { alpha: REMOVED_ALPHA })
  m.polygonOffsetFactor = -2
  m.polygonOffsetUnits = -2
  materials.push(m)
  const out = new Mesh(g, m)
  out.name = 'removed-ghost'
  out.renderOrder = 6
  return out
}

export interface BuiltScene {
  root: Group
  stats: SceneStats
  /** Draw this part highlighted (null: none). Returns whether it is drawn. A shorthand for `setLook` with one part. */
  select(partId: string | null): boolean
  /**
   * Draw the selected items and the Aimed one (see looks.ts): parts as a tint of the whole part, faces, edges, vertices,
   * planes and axes as overlays. Items whose part is hidden or gone are not drawn. Returns the id of the first part drawn
   * with the selected look, or null.
   */
  setLook(selected: readonly LookItem[], aimed: LookItem | null, others?: readonly OtherLook[]): string | null
  /** Something is drawn: the camera and the planes have a model to follow. */
  hasModel: boolean
  /** Box round the drawn parts, never tighter than MIN_HALF; a default box when nothing is drawn. */
  bounds: Bounds
  /** The model and the default planes: what a fit frames (see fitBoundsFor). */
  fitBounds: Bounds
  /** The mate connector triads drawn, which a pick can take (card I10.3); empty when K hides them. */
  triads: readonly TriadSpec[]
  /** The canvases a pick can take (card I12.5), and what puts their pictures on once the cache has them. */
  canvases: readonly CanvasSpec[]
  /** Every canvas drawn and the ones a dialog's preview changes (card I12.6: the ruler's canvas is the one being edited). */
  canvasesDrawn: readonly CanvasSpec[]
  canvasesPreviewed: readonly CanvasSpec[]
  /** Put the textures that have arrived since the build on the canvases. */
  refreshCanvases(): void
  /** Ids of the canvases drawn with their picture (test hook). */
  canvasPictures(): string[]
  /** The curves drawn of the sketches the eye shows (card F40), per sketch. */
  sketchCurves: readonly SketchCurves[]
  /**
   * Keep line widths and the origin triad right for the viewport size and zoom (mm per pixel). `eye` says where the
   * viewer is, so the shown sketches' curves stay on top of a face in their plane (see sketchCurves.ts curveLift).
   */
  update(width: number, height: number, scale: number, eye?: Eye): void
  dispose(): void
}

type Rgb = readonly [number, number, number]

/** The size of a mesh along x, y and z: the largest coordinate minus the smallest. */
function extentOf(p: Float32Array): [number, number, number] {
  const lo = [Infinity, Infinity, Infinity]
  const hi = [-Infinity, -Infinity, -Infinity]
  for (let i = 0; i < p.length; i++) {
    const k = i % 3
    if (p[i]! < lo[k]!) lo[k] = p[i]!
    if (p[i]! > hi[k]!) hi[k] = p[i]!
  }
  return [hi[0]! - lo[0]!, hi[1]! - lo[1]!, hi[2]! - lo[2]!]
}

/** Triangles of a mesh coloured by the part's colour, or by a face's override. Contiguous runs share a group. */
function faceGroups(part: Part, mesh: PartMesh): { start: number; count: number; color: Rgb }[] {
  const base = colorOf(part)
  const overrides = part.faceColors
  const triangles = mesh.indices.length / 3
  if (!overrides || overrides.size === 0) return [{ start: 0, count: triangles * 3, color: base }]
  const out: { start: number; count: number; color: Rgb }[] = []
  let current: Rgb | null = null
  for (let t = 0; t < triangles; t++) {
    const face = mesh.triangleFace[t] ?? -1
    const c: Rgb = (face >= 0 ? overrides.get(face) : undefined) ?? base
    const last = out[out.length - 1]
    if (last && current && c[0] === current[0] && c[1] === current[1] && c[2] === current[2]) last.count += 3
    else {
      out.push({ start: t * 3, count: 3, color: c })
      current = c
    }
  }
  return out
}

function colorOf(part: Part): Rgb {
  const c = part.color
  return c.length >= 3 ? [c[0] ?? 0, c[1] ?? 0, c[2] ?? 0] : sceneColor.part
}

function partGroup(part: Part, mesh: PartMesh, translucent: boolean, materials: Material[]): Mesh {
  const g = new BufferGeometry()
  g.setAttribute('position', new BufferAttribute(mesh.positions, 3))
  g.setAttribute('normal', new BufferAttribute(mesh.normals, 3))
  g.setIndex(new BufferAttribute(mesh.indices, 1))
  const cache = new Map<string, Material>()
  const matFor = (c: Rgb): number => {
    const key = c.join(',')
    let m = cache.get(key)
    if (!m) {
      m = shadedMaterial(rgb(c), { alpha: translucent ? sceneDraw.contextAlpha : 1 })
      cache.set(key, m)
      materials.push(m)
    }
    return [...cache.keys()].indexOf(key)
  }
  const groups = faceGroups(part, mesh)
  for (const grp of groups) g.addGroup(grp.start, grp.count, matFor(grp.color))
  const list = [...cache.values()]
  const mesh3 = new Mesh(g, list.length === 1 ? list[0] : list)
  // Built once so picking can ray-cast it. `indirect` keeps the index buffer as the server sent it (a plain build sorts it
  // in place, which would break `triangleFace[faceIndex]` and rewrite the response's typed array): a hit's `faceIndex`
  // is then the triangle's own number, the one `triangleFace` and `faceRanges` use.
  // A mesh with no triangle gets none: MeshBVH throws on a geometry whose groups hold no triangle, and an imported STEP can
  // hold a solid that meshed to nothing (FS-78). The pickers pass over a mesh without a BVH; there is nothing on it to hit.
  if (mesh.indices.length > 0) mesh3.userData['bvh'] = new MeshBVH(g, { indirect: true })
  mesh3.userData['partId'] = part.id
  mesh3.name = `part:${part.id}`
  mesh3.renderOrder = translucent ? 2 : 0
  return mesh3
}

/** Pairs of points of every polyline, as LineSegments2 wants them. */
function segmentPositions(edges: readonly Float32Array[]): Float32Array {
  let n = 0
  for (const e of edges) n += Math.max(e.length / 3 - 1, 0)
  const out = new Float32Array(n * 6)
  let o = 0
  for (const e of edges) {
    for (let i = 0; i + 5 < e.length; i += 3) {
      out.set(e.subarray(i, i + 6), o)
      o += 6
    }
  }
  return out
}

function edgeLines(part: Part, mesh: PartMesh, materials: Material[], lineMats: LineMaterial[]): LineSegments2 | null {
  if (mesh.edges.length === 0) return null
  const geo = new LineSegmentsGeometry()
  geo.setPositions(segmentPositions(mesh.edges))
  const mat = new LineMaterial({ linewidth: sceneDraw.edgeWidth })
  mat.color.copy(edgeColor())
  materials.push(mat)
  lineMats.push(mat)
  const lines = new LineSegments2(geo, mat)
  lines.name = `edges:${part.id}`
  lines.userData['partId'] = part.id
  lines.userData['edgeCount'] = mesh.edges.length
  lines.renderOrder = 1
  return lines
}

/** Edge colour and width of a highlighted part: a dark amber, a little wider, so the outline reads on the tint. */
const HIGHLIGHT_EDGE: Rgb = [0.5, 0.3, 0.0]
const HIGHLIGHT_EDGE_WIDTH = sceneDraw.edgeWidth * 1.5

const cross = (a: Vec3, b: Vec3): Vec3 => [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]]

function planeObjects(o: Vec3, x: Vec3, n: Vec3, half: number, materials: Material[]): Group {
  const xv = new Vector3(...x).normalize()
  const y = cross(n, [xv.x, xv.y, xv.z])
  const yv = new Vector3(...y).normalize()
  const ov = new Vector3(...o)
  const corners = [
    ov.clone().addScaledVector(xv, -half).addScaledVector(yv, -half),
    ov.clone().addScaledVector(xv, half).addScaledVector(yv, -half),
    ov.clone().addScaledVector(xv, half).addScaledVector(yv, half),
    ov.clone().addScaledVector(xv, -half).addScaledVector(yv, half),
  ]
  const pos = new Float32Array(corners.flatMap((c) => [c.x, c.y, c.z]))
  const fill = new BufferGeometry()
  fill.setAttribute('position', new BufferAttribute(pos, 3))
  fill.setIndex([0, 1, 2, 0, 2, 3])
  const fm = new MeshBasicMaterial({
    color: rgb(sceneColor.plane),
    transparent: true,
    opacity: sceneDraw.planeAlpha,
    depthWrite: false,
    side: DoubleSide,
  })
  const om = new LineBasicMaterial({ color: rgb(sceneColor.planeOutline), transparent: true, opacity: sceneDraw.planeOutlineAlpha, depthWrite: false })
  materials.push(fm, om)
  const outline = new BufferGeometry()
  outline.setAttribute('position', new BufferAttribute(pos.slice(), 3))
  const g = new Group()
  const f = new Mesh(fill, fm)
  const l = new LineLoop(outline, om)
  f.renderOrder = l.renderOrder = 3
  g.add(f, l)
  g.userData['corners'] = corners
  return g
}

/** The two ends of a drawn construction axis: its span padded by a tenth each side, or the default half-length. Picking uses the same ends. */
export function axisEnds(o: Vec3, d: Vec3, span: readonly [number, number] | null): [Vector3, Vector3] {
  let t0 = -sceneDraw.planeHalf
  let t1 = sceneDraw.planeHalf
  if (span && span[1] - span[0] > 1e-9) {
    const pad = 0.1 * (span[1] - span[0])
    t0 = span[0] - pad
    t1 = span[1] + pad
  }
  const dv = new Vector3(...d).normalize()
  return [new Vector3(...o).addScaledVector(dv, t0), new Vector3(...o).addScaledVector(dv, t1)]
}

function axisLine(o: Vec3, d: Vec3, span: readonly [number, number] | null, materials: Material[]): Line {
  const [a, b] = axisEnds(o, d, span)
  const g = new BufferGeometry().setFromPoints([a, b])
  const c = rgb(sceneColor.plane).multiplyScalar(0.8)
  const m = new LineDashedMaterial({ color: c, dashSize: 6, gapSize: 3, depthWrite: false })
  materials.push(m)
  const line = new Line(g, m)
  line.computeLineDistances()
  line.renderOrder = 4
  return line
}

/** The three axes and the origin dot, drawn on top of everything, one unit long (scaled to 28 px per frame). */
function triadObject(materials: Material[]): Group {
  const g = new Group()
  g.name = 'origin'
  const axes: [Rgb, Triple][] = [
    [sceneColor.axisX, [1, 0, 0]],
    [sceneColor.axisY, [0, 1, 0]],
    [sceneColor.axisZ, [0, 0, 1]],
  ]
  for (const [c, d] of axes) {
    const m = new LineBasicMaterial({ color: rgb(c), depthTest: false, depthWrite: false })
    materials.push(m)
    const geo = new BufferGeometry().setFromPoints([new Vector3(0, 0, 0), new Vector3(...d)])
    const l = new Line(geo, m)
    l.renderOrder = 6
    g.add(l)
  }
  const dm = new PointsMaterial({ color: rgb(sceneColor.originDot), size: 5, sizeAttenuation: false, depthTest: false })
  materials.push(dm)
  const dot = new Points(new BufferGeometry().setFromPoints([new Vector3(0, 0, 0)]), dm)
  dot.renderOrder = 7
  g.add(dot)
  return g
}

function boundsOf(parts: readonly Part[]): Bounds {
  const lo: [number, number, number] = [Infinity, Infinity, Infinity]
  const hi: [number, number, number] = [-Infinity, -Infinity, -Infinity]
  for (const p of parts) {
    const pos = p.mesh?.positions
    if (!pos) continue
    for (let i = 0; i + 2 < pos.length; i += 3) {
      for (let k = 0; k < 3; k++) {
        const v = pos[i + k] as number
        if (v < (lo[k] as number)) lo[k] = v
        if (v > (hi[k] as number)) hi[k] = v
      }
    }
  }
  return paddedBounds(lo, hi)
}

/**
 * The drawn box for the corners `lo` and `hi` of what is drawn: never tighter than MIN_HALF about its centre, and the
 * default box when nothing is drawn (`lo` not finite). Shared by the placed-parts layer (placedParts.ts).
 */
export function paddedBounds(lo: readonly number[], hi: readonly number[]): Bounds {
  if (!lo.every(Number.isFinite)) {
    const h = sceneDraw.planeHalf
    return { lo: [-h, -h, -h], hi: [h, h, h] }
  }
  // Never zoom in tighter than a few millimetres (a single point, a thin sheet).
  const centre = lo.map((v, k) => (v + (hi[k] as number)) / 2)
  const half = lo.map((v, k) => Math.max(((hi[k] as number) - v) / 2, 0))
  const m = Math.max(...half) < MIN_HALF
  const h = m ? [MIN_HALF, MIN_HALF, MIN_HALF] : half
  return {
    lo: [centre[0]! - h[0]!, centre[1]! - h[1]!, centre[2]! - h[2]!],
    hi: [centre[0]! + h[0]!, centre[1]! + h[1]!, centre[2]! + h[2]!],
  }
}

/**
 * Half-size of the default planes. The desktop draws them 150 mm square whatever the model size; fitted into a
 * tablet view that fills the screen and clips at its edges, so here they scale with the model: 0.4 times its longest side (so they stay inside the fitted view),
 * never under sceneDraw.planeMin, and the desktop's size when nothing is drawn. buildScene decides what to measure
 * when nothing is drawn: see `planeHalfOf`.
 */
export function planeHalfFor(b: Bounds): number {
  const longest = Math.max(b.hi[0] - b.lo[0], b.hi[1] - b.lo[1], b.hi[2] - b.lo[2])
  return Math.max(longest * 0.4, sceneDraw.planeMin)
}

/**
 * What the camera fits: the model and the default planes, which sit at the origin and are drawn `half` either side of
 * it, so a model that does not straddle the origin (the Hinge's parts) does not push a plane off the view. When the
 * origin is so far from the model that the union's longest side is over 2.5 times the model's, fitting both would
 * shrink the model too much: the planes then run off the view and the model alone is fitted.
 */
export function fitBoundsFor(model: Bounds, half: number): Bounds {
  const lo = model.lo.map((v) => Math.min(v, -half)) as unknown as Bounds['lo']
  const hi = model.hi.map((v) => Math.max(v, half)) as unknown as Bounds['hi']
  const side = (b: Bounds) => Math.max(b.hi[0] - b.lo[0], b.hi[1] - b.lo[1], b.hi[2] - b.lo[2])
  const union = { lo, hi }
  return side(union) <= 2.5 * side(model) ? union : model
}

/** The three default planes: name, origin, x direction and normal (the third axis is normal x x). Picking uses the same frames. */
/** Ids of the plane, axis and sketch features the eye hides (the view draws and picks none of them). */
export function eyeHidden(outputs: StudioOutputs): Set<string> {
  return new Set(outputs.features.filter((f) => f.hidden).map((f) => f.id))
}

export const DEFAULT_PLANES: readonly { name: string; o: Vec3; x: Vec3; n: Vec3 }[] = [
  { name: 'Top', o: [0, 0, 0], x: [1, 0, 0], n: [0, 0, 1] },
  { name: 'Front', o: [0, 0, 0], x: [1, 0, 0], n: [0, -1, 0] },
  { name: 'Right', o: [0, 0, 0], x: [0, 1, 0], n: [1, 0, 0] },
]

/**
 * Build the three.js scene of a Part Studio: a shaded mesh and a wide-line object per drawn part, the three default
 * planes, the studio's own planes and axes, and the origin. Typed-array views of the response are used in place.
 * Draw order follows viewport.py _draw_scene: faces, edges, Context bodies, translucent planes, axes, origin.
 */
export function buildScene(outputs: StudioOutputs, opts: SceneOptions = {}): BuiltScene {
  const root = new Group()
  root.name = 'studio'
  const materials: Material[] = []
  const lineMats: LineMaterial[] = []
  const geometries: BufferGeometry[] = []
  const stats: SceneStats = { ...EMPTY_STATS, visiblePartIds: [], partColors: {}, partSizes: {} }
  /** Per drawn part: what the highlight changes. */
  const looks = new Map<string, { shaders: ShaderMaterial[]; line: LineMaterial | null; edge: Color }>()
  const sources: {
    parts: Map<string, { part: Part; geometry: BufferGeometry }>
    planes: Map<string, readonly Vector3[]>
    axes: Map<string, readonly [Vector3, Vector3]>
    regions: Map<string, DrawnRegion>
    canvases: Map<string, readonly Vector3[]>
    sketchStrokes: Map<string, SketchStroke>
  } = {
    parts: new Map(),
    planes: new Map(),
    axes: new Map(),
    regions: new Map(),
    canvases: new Map(),
    sketchStrokes: new Map(),
  }

  const drawn = outputs.parts.filter((p) => !p.hidden && p.mesh)
  // a preview that takes material away (FS-78): the parts it replaces are seen through, so its result and the cut show
  const cut = opts.ghost?.removed ? opts.ghost : null
  const replaced = cut ? replacedParts(cut, outputs) : new Set<string>()
  for (const [list, translucent] of [
    [drawn, false],
    [outputs.context.filter((p) => !p.hidden && p.mesh), true],
  ] as const) {
    for (const part of list) {
      const mesh = part.mesh as PartMesh
      const seeThrough = !translucent && opts.transparent?.has(part.id) === true
      const faded = !translucent && replaced.has(part.id)
      const m = partGroup(part, mesh, translucent || seeThrough || faded, materials)
      if (seeThrough) stats.transparentParts++
      if (faded) stats.cutParts++
      geometries.push(m.geometry)
      root.add(m)
      const lines = edgeLines(part, mesh, materials, lineMats)
      if (lines) {
        geometries.push(lines.geometry)
        root.add(lines)
      }
      if (translucent) stats.context++
      else {
        const list = Array.isArray(m.material) ? m.material : [m.material]
        const line = lines ? (lines.material as LineMaterial) : null
        sources.parts.set(part.id, { part, geometry: m.geometry })
        looks.set(part.id, { shaders: list as ShaderMaterial[], line, edge: line ? line.color.clone() : new Color() })
        stats.parts++
        stats.visibleParts++
        stats.visiblePartIds.push(part.id)
        stats.partColors[part.id] = [...colorOf(part)]
        stats.partSizes[part.id] = extentOf(mesh.positions)
        stats.faces += mesh.faceRanges.length
        stats.edges += mesh.edges.length
        stats.triangles += mesh.indices.length / 3
      }
    }
  }

  stats.hiddenParts = outputs.parts.filter((p) => p.hidden).length
  const external = opts.model !== undefined
  const bounds = external ? (opts.model ? paddedBounds(opts.model.lo, opts.model.hi) : paddedBounds([NaN], [NaN])) : boundsOf(drawn)
  const hasModel = external ? opts.model != null : drawn.length > 0
  // an emptied studio (every part gone, or hidden by the eye) keeps the planes' last size: the camera is still
  // zoomed for the model that was there. A studio that opens empty gets the default box and the desktop's size.
  const half = hasModel || opts.keepPlaneHalf == null ? planeHalfFor(bounds) : opts.keepPlaneHalf
  stats.planeHalf = half
  const hid = eyeHidden(outputs)
  const planes = new Group()
  planes.name = 'planes'
  const addPlane = (key: string, p: { o: Vec3; x: Vec3; n: Vec3 }) => {
    const g = planeObjects(p.o, p.x, p.n, half, materials)
    sources.planes.set(key, g.userData['corners'] as Vector3[])
    planes.add(g)
  }
  stats.hiddenDefaultPlanes = [...(opts.hiddenPlanes ?? [])]
  for (const p of DEFAULT_PLANES) if (!stats.hiddenDefaultPlanes.includes(p.name)) addPlane(p.name, p)
  for (const [key, p] of Object.entries(outputs.planes)) if (!hid.has(key)) addPlane(key, p)
  stats.planes = planes.children.length
  root.add(planes)
  for (const [key, a] of Object.entries(outputs.axes)) {
    if (hid.has(key)) continue
    sources.axes.set(key, axisEnds(a.o, a.d, a.span))
    const l = axisLine(a.o, a.d, a.span, materials)
    geometries.push(l.geometry)
    root.add(l)
    stats.axes++
  }
  const sketchRegions = buildSketchRegions(outputs, materials, geometries)
  sources.regions = sketchRegions.regions
  stats.sketchRegions = sketchRegions.regions.size
  root.add(sketchRegions.group)
  const sketchCurves = buildSketchCurves(outputs, materials, geometries, lineMats, opts.sketchCentres === true)
  for (const c of sketchCurves.curves) {
    stats.sketchCurves += c.marks.length
    stats.sketchConstruction += c.marks.filter((m) => m.construction).length
    if (opts.sketchCentres) stats.sketchCentres += c.strokes.filter((s) => s.centre !== null).length
    for (const s of c.strokes) sources.sketchStrokes.set(strokeKey(c.sketch, s.id), s)
  }
  root.add(sketchCurves.group)
  // canvases (I12.5): the studio's own, and what a dialog's preview changes (drawn over the model, never picked)
  const previewCanvases = opts.ghost ? opts.ghost.canvases.filter((c) => JSON.stringify(c) !== JSON.stringify(outputs.canvases.find((o) => o.id === c.id))) : []
  const canvasList = canvasesToDraw(outputs.canvases, previewCanvases)
  const canvasLayer = buildCanvases(canvasList, new Set(previewCanvases.map((c) => c.id)), opts.images ?? null)
  root.add(canvasLayer.group)
  stats.canvases = canvasList.length
  for (const c of canvasLayer.specs) sources.canvases.set(c.id, c.corners)
  const triad = triadObject(materials)
  root.add(triad)
  const triads = opts.connectors === false ? [] : studioTriads(outputs)
  const layer = buildTriads(triads)
  root.add(layer.group)
  stats.connectors = triads.length
  if (opts.ghost) {
    const ghost = new Group()
    ghost.name = 'preview-ghost'
    for (const part of ghostParts(opts.ghost, outputs)) {
      const m = ghostMesh(part, part.mesh as PartMesh, materials, cut !== null)
      geometries.push(m.geometry)
      ghost.add(m)
    }
    stats.ghostParts = ghost.children.length
    if (cut?.removed) {
      const m = removedMesh(cut.removed, materials)
      geometries.push(m.geometry)
      ghost.add(m)
      stats.removedTriangles = cut.removed.indices.length / 3
    }
    root.add(ghost)
  }

  const overlay = new LookOverlay(sources as LookSources)
  root.add(overlay.root)
  let size: [number, number] = [1, 1]

  const setLookOf = (selected: readonly LookItem[], aimed: LookItem | null, others: readonly OtherLook[] = []): string | null => {
    const on = overlay.set(selected, aimed, others)
    let first: string | null = null
    for (const [id, look] of looks) {
      const state = id === on.hover ? 'hover' : on.select.has(id) ? 'select' : on.other.has(id) ? 'other' : null
      if (state === 'select' && first === null) first = id
      const theirs = state === 'other' ? rgb(on.other.get(id)!) : undefined
      for (const m of look.shaders) setLook(m, state, theirs)
      if (look.line) {
        look.line.color.copy(theirs ?? (state ? rgb(HIGHLIGHT_EDGE) : look.edge))
        look.line.linewidth = state ? HIGHLIGHT_EDGE_WIDTH : sceneDraw.edgeWidth
      }
    }
    return first
  }
  const select = (partId: string | null): boolean =>
    setLookOf(partId === null ? [] : [{ kind: 'part', part: partId, index: -1 }], null) !== null
  select(opts.selectedPart ?? null)

  return {
    root,
    stats,
    select,
    setLook: setLookOf,
    hasModel,
    bounds,
    fitBounds: hasModel ? fitBoundsFor(bounds, half) : bounds,
    triads,
    canvases: canvasLayer.specs,
    canvasesDrawn: canvasLayer.drawn,
    canvasesPreviewed: canvasLayer.previewed,
    refreshCanvases: () => canvasLayer.refresh(),
    canvasPictures: () => canvasLayer.pictured(),
    sketchCurves: sketchCurves.curves,
    update(width, height, scale, eye) {
      layer.update(width, height, scale)
      sketchCurves.update(scale, eye)
      for (const m of lineMats) m.resolution.set(width, height)
      if (width !== size[0] || height !== size[1]) {
        size = [width, height]
        overlay.update(width, height)
      }
      triad.scale.setScalar(scale * sceneDraw.triad)
    },
    dispose() {
      overlay.dispose()
      layer.dispose()
      canvasLayer.dispose()
      for (const g of geometries) g.dispose()
      root.traverse((o) => {
        if (o instanceof Mesh || o instanceof Line || o instanceof Points) o.geometry.dispose()
      })
      for (const m of materials) m.dispose()
    },
  }
}
