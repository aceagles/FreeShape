import type { Snap } from './snap'
import { splinePoints } from '../draw'
import type { Uv } from '../wire'

/** The tools that place points: the strip's Line, Rectangle, Circle, Arc, Center arc, Polygon, Slot, Ellipse, Spline and Point; 'center_rectangle' is the Rectangle's other form. */
export type DrawTool = 'line' | 'rectangle' | 'center_rectangle' | 'circle' | 'arc' | 'arc_center' | 'polygon' | 'slot' | 'ellipse' | 'spline' | 'point'
export const DRAW_TOOLS: readonly string[] = ['line', 'rectangle', 'center_rectangle', 'circle', 'arc', 'arc_center', 'polygon', 'slot', 'ellipse', 'spline', 'point']

/**
 * The Slot's width and the Ellipse's minor radius when they are typed on the pad (null: the pen sets them, as the distance of a
 * third point from the axis). A set value ends the shape at its second point.
 */
export interface ShapeDims {
  width: number | null
  minor: number | null
}
export const SHAPE_DIMS_DEFAULT: ShapeDims = { width: null, minor: null }

/** The polygon's panel: how many sides (3 to 30, the server's bounds) and whether the pen's point is a corner or the middle of a side. */
export type PolygonMode = 'inscribed' | 'circumscribed'
export interface PolygonSettings {
  sides: number
  mode: PolygonMode
}
export const POLYGON_MIN_SIDES = 3
export const POLYGON_MAX_SIDES = 30
export const POLYGON_DEFAULT: PolygonSettings = { sides: 6, mode: 'inscribed' }

/** What a tool needs beyond its picks: the polygon's settings, and the arc's turn (radians, the pen's signed travel round the centre; below 0 is clockwise). */
export interface ShapeExtra {
  polygon?: PolygonSettings
  turn?: number
  /** The pad's width (Slot) or minor radius (Ellipse), when one is set. */
  fixed?: number | null
  /** A spline whose last pick was a Commit on its first point: the curve closes. */
  closed?: boolean
}
/** How many points the shape takes now: a Slot or Ellipse with its width or minor on the pad has no third point. */
export const picksNeeded = (tool: DrawTool, fixed?: number | null): number => (PICKS[tool] === 3 && (tool === 'slot' || tool === 'ellipse') && fixed ? 2 : PICKS[tool])

export const isDrawTool = (id: string): id is DrawTool => DRAW_TOOLS.includes(id)

/** A committed point of a shape: where, what it snapped to, and (a line's chain) the id of the existing point it is. */
export interface Pick {
  uv: Uv
  snap: Snap
  infer?: 'H' | 'V' | null
  /** The point of the sketch this pick is (the end of the line before it in a chain); the server is told so with {"at", "point"}. */
  point?: string
}

/** How many committed points make the shape: a circle's second is its rim, an arc's third is a point it passes through. */
/** The server's bounds on a spline's points (sketch.add: 2 to 200); a closing spline needs a third to make a loop. */
export const SPLINE_MIN_POINTS = 2
export const SPLINE_MAX_POINTS = 200
export const SPLINE_MIN_CLOSED = 3

export const PICKS: Record<DrawTool, number> = { line: 2, rectangle: 2, center_rectangle: 2, circle: 2, arc: 3, arc_center: 3, polygon: 2, slot: 3, ellipse: 3, spline: SPLINE_MAX_POINTS, point: 1 }

const SHAPE: Record<DrawTool, string> = { line: 'line', rectangle: 'rect', center_rectangle: 'center_rect', circle: 'circle', arc: 'arc3', arc_center: 'arc_center', polygon: 'polygon', slot: 'slot', ellipse: 'ellipse', spline: 'spline', point: 'point' }

export interface Constraint {
  type: string
  refs: string[]
}

/**
 * The constraints the snaps of `picks` imply, in the server's words (sketch.add): a pick on an existing point is a coincident
 * with it, a pick on the middle of a line is a midpoint, a pick on a line or circle is a point_on, and a line whose end was level or plumb with its start is horizontal or
 * vertical. A model edge snap places the point and ties it to nothing (the server's sketch.add has no model reference).
 */
export function snapConstraints(tool: DrawTool, picks: readonly Pick[]): Constraint[] {
  const out: Constraint[] = []
  // the picks that become the sketch's own points: a circle's rim and an arc's through point are not constrained
  // (an arc's end only gives a direction, and a polygon's corner is where its first corner or side goes)
  const placed = tool === 'circle' || tool === 'polygon' ? 1 : tool === 'slot' || tool === 'ellipse' ? 2 : tool === 'arc' || tool === 'arc_center' ? 2 : picks.length
  for (let i = 0; i < Math.min(placed, picks.length); i++) {
    const p = picks[i]!
    if (p.point) continue
    if (p.snap?.kind === 'point') out.push({ type: 'coincident', refs: [`$p${i}`, p.snap.id] })
    else if (p.snap?.kind === 'mid') out.push({ type: 'midpoint', refs: [`$p${i}`, p.snap.id] })
    else if (p.snap?.kind === 'on') out.push({ type: 'point_on', refs: [`$p${i}`, p.snap.id] })
  }
  if (tool === 'line' && picks.length === 2 && picks[1]!.infer) out.push({ type: picks[1]!.infer === 'H' ? 'horizontal' : 'vertical', refs: ['$e0'] })
  return out
}

const pickBody = (p: Pick): Uv | { at: Uv; point: string } => (p.point ? { at: p.uv, point: p.point } : p.uv)

/** The sketch.add message (without its type) for a finished shape. */
export function addBody(tool: DrawTool, picks: readonly Pick[], construction = false, extra: ShapeExtra = {}): Record<string, unknown> {
  const constraints = snapConstraints(tool, picks)
  const kept = tool === 'circle' ? 1 : tool === 'slot' || tool === 'ellipse' ? 2 : picks.length
  const body: Record<string, unknown> = { shape: SHAPE[tool], picks: picks.slice(0, kept).map(pickBody) }
  if (tool === 'circle') {
    const [c, r] = [picks[0]!.uv, picks[1]!.uv]
    body['radius'] = Math.hypot(r[0] - c[0], r[1] - c[1])
  }
  if (tool === 'slot') body['width'] = extra.fixed || 2 * axisDistance(picks[0]!.uv, picks[1]!.uv, picks[2]!.uv)
  if (tool === 'ellipse') body['minor'] = extra.fixed || axisDistance(picks[0]!.uv, picks[1]!.uv, picks[2]!.uv)
  if (tool === 'spline' && extra.closed) body['closed'] = true
  if (tool === 'arc_center') body['sweep'] = arcTurn(picks, extra.turn)
  if (tool === 'polygon') {
    const { sides, mode } = extra.polygon ?? POLYGON_DEFAULT
    body['sides'] = sides
    body['mode'] = mode
  }
  if (construction) body['construction'] = true
  if (constraints.length > 0) body['constraints'] = constraints
  return body
}

/** The sign and size of a centre arc's sweep as the server reads it (below 0 is clockwise): the pen's travel, or without it the side of the start the end is on. */
export function arcTurn(picks: readonly Pick[], turn?: number): number {
  if (turn !== undefined && turn !== 0) return turn
  const [c, a, b] = [picks[0]!.uv, picks[1]!.uv, picks[2]!.uv]
  const x = (a[0] - c[0]) * (b[1] - c[1]) - (a[1] - c[1]) * (b[0] - c[0])
  return x < 0 ? -1 : 1
}

/** How far `p` is from the line through a and b: half the Slot's width and the Ellipse's minor radius when the pen is on the edge. */
export function axisDistance(a: Uv, b: Uv, p: Uv): number {
  const len = dist(a, b)
  return len === 0 ? dist(a, p) : Math.abs(cross(a, b, p)) / len
}

const dist = (a: Uv, b: Uv): number => Math.hypot(a[0] - b[0], a[1] - b[1])

/** Whether the next point is too close to the ones before it to make the shape (a zero length line, a zero radius circle). */
export function degenerate(tool: DrawTool, picks: readonly Pick[], next: Uv): boolean {
  if (tool === 'point') return false
  const eps = 1e-6
  if (picks.some((p) => dist(p.uv, next) < eps)) return true
  if (tool === 'arc' && picks.length === 2) return Math.abs(cross(picks[0]!.uv, picks[1]!.uv, next)) < eps
  if (tool === 'arc_center' && picks.length === 2) {
    // the end only gives a direction: the same direction as the start makes no arc
    const [c, a] = [picks[0]!.uv, picks[1]!.uv]
    return Math.abs(cross(c, a, next)) < eps * Math.max(1, dist(c, a), dist(c, next)) && (a[0] - c[0]) * (next[0] - c[0]) + (a[1] - c[1]) * (next[1] - c[1]) > 0
  }
  // the pen on the axis makes a slot or an ellipse of no width
  if ((tool === 'slot' || tool === 'ellipse') && picks.length === 2) return axisDistance(picks[0]!.uv, picks[1]!.uv, next) < eps
  if (tool.endsWith('rectangle') && picks.length === 1) return Math.abs(next[0] - picks[0]!.uv[0]) < eps || Math.abs(next[1] - picks[0]!.uv[1]) < eps
  return false
}

const cross = (a: Uv, b: Uv, c: Uv): number => (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])

const SEGMENTS = 64

/** The circle through three points: centre and radius, or null when they are in a line. */
export function circleThrough(a: Uv, b: Uv, c: Uv): { c: Uv; r: number } | null {
  const d = 2 * (a[0] * (b[1] - c[1]) + b[0] * (c[1] - a[1]) + c[0] * (a[1] - b[1]))
  if (Math.abs(d) < 1e-12) return null
  const a2 = a[0] * a[0] + a[1] * a[1]
  const b2 = b[0] * b[0] + b[1] * b[1]
  const c2 = c[0] * c[0] + c[1] * c[1]
  const ux = (a2 * (b[1] - c[1]) + b2 * (c[1] - a[1]) + c2 * (a[1] - b[1])) / d
  const uy = (a2 * (c[0] - b[0]) + b2 * (a[0] - c[0]) + c2 * (b[0] - a[0])) / d
  return { c: [ux, uy], r: Math.hypot(a[0] - ux, a[1] - uy) }
}

/** The rubber band: the shape so far as polylines in sketch coordinates, with the pen at `cur`. */
export function rubberBand(tool: DrawTool, picks: readonly Pick[], cur: Uv, extra: ShapeExtra = {}): Uv[][] {
  const p0 = picks[0]?.uv
  if (!p0) return []
  switch (tool) {
    case 'line':
      return [[p0, cur]]
    case 'rectangle':
      return [[p0, [cur[0], p0[1]], cur, [p0[0], cur[1]], p0]]
    case 'center_rectangle': {
      const dx = cur[0] - p0[0]
      const dy = cur[1] - p0[1]
      return [[[p0[0] - dx, p0[1] - dy], [p0[0] + dx, p0[1] - dy], [p0[0] + dx, p0[1] + dy], [p0[0] - dx, p0[1] + dy], [p0[0] - dx, p0[1] - dy]]]
    }
    case 'circle': {
      const r = dist(p0, cur)
      return [Array.from({ length: SEGMENTS + 1 }, (_, i) => [p0[0] + r * Math.cos((2 * Math.PI * i) / SEGMENTS), p0[1] + r * Math.sin((2 * Math.PI * i) / SEGMENTS)] as Uv)]
    }
    case 'arc': {
      if (picks.length === 1) return [[p0, cur]]
      const [a, b] = [p0, picks[1]!.uv]
      const o = circleThrough(a, b, cur)
      if (!o) return [[a, cur, b]]
      // from the start through the pen to the end, the way round that passes the pen
      const ang = (p: Uv) => Math.atan2(p[1] - o.c[1], p[0] - o.c[0])
      const [sa, ma, ea] = [ang(a), ang(cur), ang(b)]
      const ccw = (x: number, y: number) => (((y - x) % (2 * Math.PI)) + 2 * Math.PI) % (2 * Math.PI)
      const sweep = ccw(sa, ma) <= ccw(sa, ea) ? ccw(sa, ea) : -ccw(ea, sa)
      return [Array.from({ length: SEGMENTS + 1 }, (_, i) => [o.c[0] + o.r * Math.cos(sa + (sweep * i) / SEGMENTS), o.c[1] + o.r * Math.sin(sa + (sweep * i) / SEGMENTS)] as Uv)]
    }
    case 'arc_center': {
      if (picks.length === 1) return [[p0, cur]]
      const [c, a] = [p0, picks[1]!.uv]
      const r = dist(c, a)
      const sa = Math.atan2(a[1] - c[1], a[0] - c[0])
      const ea = Math.atan2(cur[1] - c[1], cur[0] - c[0])
      const ccw = (((ea - sa) % TAU) + TAU) % TAU
      const sweep = (extra.turn !== undefined && extra.turn !== 0 ? extra.turn : cross(c, a, cur)) < 0 ? ccw - TAU : ccw
      // the spokes of the arc, so the centre it turns about shows
      return [[c, a], [c, cur], Array.from({ length: SEGMENTS + 1 }, (_, i) => [c[0] + r * Math.cos(sa + (sweep * i) / SEGMENTS), c[1] + r * Math.sin(sa + (sweep * i) / SEGMENTS)] as Uv)]
    }
    case 'polygon': {
      const { sides, mode } = extra.polygon ?? POLYGON_DEFAULT
      return [polygonCorners(p0, cur, sides, mode)]
    }
    case 'slot': {
      if (picks.length === 0) return []
      const b = picks.length === 1 ? cur : picks[1]!.uv
      if (picks.length === 1 && !extra.fixed) return [[p0, cur]]
      const w = extra.fixed || 2 * axisDistance(p0, b, cur)
      return [slotOutline(p0, b, w), [p0, b]]
    }
    case 'ellipse': {
      const b = picks.length === 1 ? cur : picks[1]!.uv
      if (picks.length === 1 && !extra.fixed) return [[p0, cur]]
      return [ellipseOutline(p0, b, extra.fixed || axisDistance(p0, b, cur)), [p0, b]]
    }
    case 'spline': {
      const pts = [...picks.map((q) => q.uv), cur]
      return [splinePoints(pts, extra.closed === true)]
    }
    default:
      return []
  }
}

/** The closed outline of the slot the server makes (sketch_ops.slot): two lines and a half circle round each centre. */
export function slotOutline(a: Uv, b: Uv, width: number): Uv[] {
  const len = dist(a, b)
  if (len === 0 || width <= 0) return [a]
  const w = width / 2
  const d: Uv = [(b[0] - a[0]) / len, (b[1] - a[1]) / len]
  const base = Math.atan2(d[1], d[0])
  const half = SEGMENTS / 2
  const round = (c: Uv, from: number): Uv[] => Array.from({ length: half + 1 }, (_, i) => [c[0] + w * Math.cos(from + (Math.PI * i) / half), c[1] + w * Math.sin(from + (Math.PI * i) / half)] as Uv)
  // round b from its right side to its left, then round a from its left side to its right
  const out = [...round(b, base - Math.PI / 2), ...round(a, base + Math.PI / 2)]
  return [...out, out[0]!]
}

/** The closed outline of the ellipse centred on c, major axis out to `end`, with minor radius `minor`. */
export function ellipseOutline(c: Uv, end: Uv, minor: number): Uv[] {
  const major = dist(c, end)
  if (major === 0 || minor <= 0) return [c]
  const [ux, uy] = [(end[0] - c[0]) / major, (end[1] - c[1]) / major]
  return Array.from({ length: SEGMENTS + 1 }, (_, i) => {
    const t = (TAU * i) / SEGMENTS
    const [x, y] = [major * Math.cos(t), minor * Math.sin(t)]
    return [c[0] + x * ux - y * uy, c[1] + x * uy + y * ux] as Uv
  })
}

const TAU = 2 * Math.PI

/** The closed outline of the polygon the server makes (sketch_ops.polygon): `corner` is a vertex when inscribed, the middle of the first side when circumscribed. */
export function polygonCorners(c: Uv, corner: Uv, sides: number, mode: PolygonMode): Uv[] {
  const r = dist(c, corner)
  if (r === 0) return [c]
  const a0 = Math.atan2(corner[1] - c[1], corner[0] - c[0])
  const step = TAU / sides
  const [from, R] = mode === 'inscribed' ? [a0, r] : [a0 - step / 2, r / Math.cos(step / 2)]
  const out = Array.from({ length: sides }, (_, k) => [c[0] + R * Math.cos(from + k * step), c[1] + R * Math.sin(from + k * step)] as Uv)
  return [...out, out[0]!]
}
