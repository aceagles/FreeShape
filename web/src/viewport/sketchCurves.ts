import { BufferAttribute, BufferGeometry, Group, Points, PointsMaterial } from 'three'
import type { Material, Vector3 } from 'three'
import { LineMaterial } from 'three/addons/lines/LineMaterial.js'
import { LineSegments2 } from 'three/addons/lines/LineSegments2.js'
import { LineSegmentsGeometry } from 'three/addons/lines/LineSegmentsGeometry.js'
import { drawSketch } from '../sketch/draw'
import { shownSketches } from '../sketch/regions'
import { parseSketchData } from '../sketch/wire'
import type { SketchData, SketchStatus } from '../sketch/wire'
import { sceneColor, sceneDraw } from '../theme/tokens'
import type { Sketch, StudioOutputs, Vec3 } from '../wire'
import { rgb } from './colors'

/**
 * The curves of the sketches the eye shows, drawn in the 3D view while no sketch is open (card F40), as the desktop
 * draws them (freeshape/ui/viewport.py, "sketches (not being edited)"): ordinary curves as solid lines in the sketch
 * colour, construction curves dashed and grey, point entities as dots, helper lines not at all. Open lines and
 * construction lines close no region, so before this card a sketch made of them drew nothing.
 *
 * The drawn objects are never hit-tested. A dialog field that takes sketch geometry (FS-78: a Mate connector on a sketch
 * line, circle, arc or point) picks from `strokes`, each entity's own polyline, and while such a field is active the
 * centres of circles, arcs and ellipses are drawn as dots too (`centres`), since a tap on a circle stands for its centre.
 */

/** One style of a sketch's curves: pairs of points for line segments, and the dots of its point entities. Studio coordinates. */
export interface CurveSet {
  segments: Float32Array
  dots: Float32Array
}

/** A point on one drawn curve (the middle of its middle segment; a point entity's own place): what a test looks at. */
export interface CurveMark {
  /** The sketch entity's id. */
  id: string
  construction: boolean
  at: Vec3
}

/** One drawn sketch entity on its own, in studio coordinates: what a pick of sketch geometry tests and what its highlight draws. */
export interface SketchStroke {
  /** The sketch entity's id. */
  id: string
  /** A point entity: `pts` is its one position. */
  point: boolean
  /** The polyline as x y z triples; a closed curve ends on its first point again. */
  pts: Float32Array
  /** The centre of a circle, arc or ellipse; null for anything else. */
  centre: Vec3 | null
}

/** What the view draws of one shown sketch. */
export interface SketchCurves {
  sketch: string
  normal: Vec3
  ordinary: CurveSet
  construction: CurveSet
  marks: CurveMark[]
  strokes: SketchStroke[]
}

const NO_STATUS: SketchStatus = { ok: true, dof: 0, entities: {}, points: {}, constraints: {} }

const cross = (a: Vec3, b: Vec3): Vec3 => [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]]

/**
 * The lines that only hold a sketch together, which the 3D view leaves out (freeshape/sketch.py helper_ids): entities
 * flagged `helper`, and the diagonal of a centre rectangle in files older than the flag (a construction line between two
 * corners of ordinary lines that a midpoint constraint names second).
 */
export function helperIds(data: SketchData): Set<string> {
  const out = new Set<string>()
  const used = new Set<string>()
  for (const [id, e] of Object.entries(data.entities)) {
    if (e.helper) out.add(id)
    if (e.type === 'line' && !e.construction) {
      if (e.p1) used.add(e.p1)
      if (e.p2) used.add(e.p2)
    }
  }
  for (const c of data.constraints) {
    const id = c.type === 'midpoint' ? c.refs[1] : undefined
    const e = id === undefined ? undefined : data.entities[id]
    if (id !== undefined && e && e.type === 'line' && e.construction && e.p1 && e.p2 && used.has(e.p1) && used.has(e.p2)) out.add(id)
  }
  return out
}

/** The curves of one committed sketch on its plane, or null when its data cannot be read or it has nothing to draw. */
export function curvesOfSketch(sk: Sketch): SketchCurves | null {
  const data = parseSketchData(sk.sketch)
  if (!data) return null
  const o = sk.plane.origin
  const x = sk.plane.xdir
  const y = cross(sk.plane.normal, x)
  const at = (u: number, v: number): Vec3 => [o[0] + u * x[0] + v * y[0], o[1] + u * x[1] + v * y[1], o[2] + u * x[2] + v * y[2]]
  const helpers = helperIds(data)
  const lists = { ordinary: { segments: [] as number[], dots: [] as number[] }, construction: { segments: [] as number[], dots: [] as number[] } }
  const marks: CurveMark[] = []
  const strokes: SketchStroke[] = []
  const drawn = drawSketch(data, NO_STATUS, sk.textOutlines ?? {})
  // a text's letters are closed loops drawn as the other curves are (card I3.14)
  const letters = drawn.texts.flatMap((t) => t.loops.map((pts, i) => ({ id: `${t.id}:${i}`, kind: 'line' as const, pts, closed: true, construction: t.construction })))
  for (const s of [...drawn.strokes, ...letters]) {
    if (helpers.has(s.id) || s.pts.length === 0) continue
    const into = s.construction ? lists.construction : lists.ordinary
    if (s.kind === 'point') {
      const p = at(s.pts[0]![0], s.pts[0]![1])
      into.dots.push(...p)
      marks.push({ id: s.id, construction: s.construction, at: p })
      strokes.push({ id: s.id, point: true, pts: Float32Array.from(p), centre: null })
      continue
    }
    const n = s.closed ? s.pts.length : s.pts.length - 1
    if (n < 1) continue
    const line = (s.closed ? [...s.pts, s.pts[0]!] : s.pts).flatMap((q) => at(q[0], q[1]))
    const c = s.kind === 'circle' || s.kind === 'arc' || s.kind === 'ellipse' ? data.points[data.entities[s.id]?.c ?? ''] : undefined
    strokes.push({ id: s.id, point: false, pts: Float32Array.from(line), centre: c ? at(c[0], c[1]) : null })
    for (let i = 0; i < n; i++) {
      const a = s.pts[i]!
      const b = s.pts[(i + 1) % s.pts.length]!
      into.segments.push(...at(a[0], a[1]), ...at(b[0], b[1]))
    }
    const a = s.pts[Math.floor((n - 1) / 2)]!
    const b = s.pts[(Math.floor((n - 1) / 2) + 1) % s.pts.length]!
    marks.push({ id: s.id, construction: s.construction, at: at((a[0] + b[0]) / 2, (a[1] + b[1]) / 2) })
  }
  if (marks.length === 0) return null
  const set = (l: { segments: number[]; dots: number[] }): CurveSet => ({ segments: Float32Array.from(l.segments), dots: Float32Array.from(l.dots) })
  return { sketch: sk.id, normal: sk.plane.normal, ordinary: set(lists.ordinary), construction: set(lists.construction), marks, strokes }
}

/** The curves of every sketch the eye shows (a hidden or suppressed sketch has none). */
export function shownSketchCurves(outputs: StudioOutputs): SketchCurves[] {
  return shownSketches(outputs).flatMap((s) => curvesOfSketch(s) ?? [])
}

/** Half the widest thing drawn (a curve or a dot), plus a pixel for the soft rim and for a face whose slope is steepest along a diagonal. CSS pixels. */
const LIFT_HALF_WIDTH = Math.max(sceneDraw.sketchWidth, sceneDraw.sketchConstructionWidth, sceneDraw.sketchDot) / 2 + 1
/** The lift when looking straight at the sketch, in pixels of depth: enough to win against a face in the same plane whatever the depth buffer rounds to. */
const LIFT_FLAT = 0.5
/** The tangent the lift stops growing at (about 85 degrees off the normal): past it the sketch is all but edge on. */
const LIFT_MAX_TAN = 12

/**
 * How far (mm) a sketch's curves are moved toward the viewer so they come out on top of a face in the sketch's plane.
 *
 * A wide line is a strip drawn at the depth of its centre line, while the face under it gets deeper or nearer across
 * the strip's width: by (pixels across) x (mm per pixel) x tan(tilt), where tilt is the angle between the view direction
 * and the plane's normal. A fixed offset (the desktop's glDepthRange(0, 0.9995), enough for its 1.6 px lines) leaves the
 * near half of a wide line cut off at a grazing angle, and polygonOffset knows the slope of the strip, not of the face.
 * So the lift is that product for half the width drawn. The camera is orthographic: a move along the view direction
 * changes nothing on screen, only the depth. A solid in front of the sketch still hides it, except within about that
 * half width (in screen pixels) of where the solid meets the sketch's plane. `reach` (mm) caps the lift so a far zoom
 * cannot push the curves out of the camera's slab.
 */
export function curveLift(normal: Vec3, back: Vec3, scale: number, reach = Infinity): number {
  const nl = Math.hypot(normal[0], normal[1], normal[2])
  const bl = Math.hypot(back[0], back[1], back[2])
  if (!(nl > 0) || !(bl > 0) || !(scale > 0)) return 0
  const c = Math.min(Math.abs(normal[0] * back[0] + normal[1] * back[1] + normal[2] * back[2]) / (nl * bl), 1)
  const tan = c < 1e-9 ? LIFT_MAX_TAN : Math.min(Math.sqrt(1 - c * c) / c, LIFT_MAX_TAN)
  return Math.min(scale * (LIFT_HALF_WIDTH * tan + LIFT_FLAT), reach)
}

/** Where the viewer is: the unit vector from the model toward the eye, and how far toward the eye something may be moved (mm). */
export interface Eye {
  back: Vector3
  reach: number
}

export interface SketchCurveLayer {
  group: Group
  /** What was built, per sketch, in the order drawn. */
  curves: readonly SketchCurves[]
  /** Before a frame: the view's scale in mm per CSS pixel (dashes keep their length on screen) and where the viewer is. */
  update(scale: number, eye?: Eye): void
}

/**
 * The colour as the wide-line and point materials need it. Both encode their output to sRGB, which would lighten a value
 * that is already sRGB (see measureLine.ts), so it goes in as linear and comes out the token colour.
 */
const drawnColour = (c: readonly number[]) => rgb(c).convertSRGBToLinear()

/**
 * The three.js objects of the shown sketches' curves: a group named `sketch-curves` with one child group per sketch
 * (`sketch-curves:<id>`), each moved toward the viewer by `curveLift` before every frame. With `centres` the centre of
 * every circle, arc and ellipse is a dot as well. The materials are opaque and
 * depth-tested, so the translucent region fill and the selection overlays drawn after them do not cover them.
 */
export function buildSketchCurves(outputs: StudioOutputs, materials: Material[], geometries: BufferGeometry[], lineMats: LineMaterial[], centres = false): SketchCurveLayer {
  const group = new Group()
  group.name = 'sketch-curves'
  const curves = shownSketchCurves(outputs)
  const solid = new LineMaterial({ linewidth: sceneDraw.sketchWidth })
  solid.color.copy(drawnColour(sceneColor.sketchCurve))
  const dashed = new LineMaterial({ linewidth: sceneDraw.sketchConstructionWidth, dashed: true, dashSize: sceneDraw.sketchDash, gapSize: sceneDraw.sketchDash })
  dashed.color.copy(drawnColour(sceneColor.sketchConstruction))
  const dot = new PointsMaterial({ color: drawnColour(sceneColor.sketchCurve), size: sceneDraw.sketchDot, sizeAttenuation: false })
  const dotConstruction = new PointsMaterial({ color: drawnColour(sceneColor.sketchConstruction), size: sceneDraw.sketchDot, sizeAttenuation: false })
  materials.push(solid, dashed, dot, dotConstruction)
  lineMats.push(solid, dashed)
  const lifted: { g: Group; normal: Vec3 }[] = []
  for (const c of curves) {
    const g = new Group()
    g.name = `sketch-curves:${c.sketch}`
    for (const [set, line, point, name] of [
      [c.construction, dashed, dotConstruction, 'construction'],
      [c.ordinary, solid, dot, 'ordinary'],
    ] as const) {
      if (set.segments.length >= 6) {
        const geo = new LineSegmentsGeometry()
        geo.setPositions(set.segments)
        const l = new LineSegments2(geo, line)
        if (line.dashed) l.computeLineDistances()
        l.name = `sketch-lines:${name}`
        // the group is moved every frame: the bounding sphere made here would cull it wrongly
        l.frustumCulled = false
        l.renderOrder = 3
        geometries.push(geo)
        g.add(l)
      }
      if (set.dots.length >= 3) {
        const geo = new BufferGeometry()
        geo.setAttribute('position', new BufferAttribute(set.dots, 3))
        const p = new Points(geo, point)
        p.name = `sketch-dots:${name}`
        p.frustumCulled = false
        p.renderOrder = 3
        geometries.push(geo)
        g.add(p)
      }
    }
    // the centres a pick of a circle, arc or ellipse stands for, drawn only while a field can take them (FS-78)
    const at = centres ? c.strokes.flatMap((s) => (s.centre ? [...s.centre] : [])) : []
    if (at.length >= 3) {
      const geo = new BufferGeometry()
      geo.setAttribute('position', new BufferAttribute(Float32Array.from(at), 3))
      const p = new Points(geo, dotConstruction)
      p.name = 'sketch-dots:centres'
      p.frustumCulled = false
      p.renderOrder = 3
      geometries.push(geo)
      g.add(p)
    }
    lifted.push({ g, normal: c.normal })
    group.add(g)
  }
  return {
    group,
    curves,
    update(scale, eye) {
      dashed.dashScale = scale > 0 ? 1 / scale : 1
      if (!eye) return
      const back: Vec3 = [eye.back.x, eye.back.y, eye.back.z]
      for (const { g, normal } of lifted) g.position.copy(eye.back).multiplyScalar(curveLift(normal, back, scale, eye.reach))
    },
  }
}
