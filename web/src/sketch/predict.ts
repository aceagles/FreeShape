import type { DragTarget } from './select'
import type { SketchConstraint, SketchData, Uv } from './wire'

// What a drag draws between the server's answers (I5.1). Nothing here solves anything (ADR 0015): an answer is carried on
// by the `follow` it came with, and before the first one only coordinates that are tied together are moved.

/** Where the items of a drag are drawn: moved points, circle radii and dimension labels, over the sketch the server holds. */
export interface LiveDrag {
  points: Readonly<Record<string, Uv>>
  radii: Readonly<Record<string, number>>
  /** A dimension's label position (sketch coordinates), while its label is dragged. */
  labels: Readonly<Record<string, Uv>>
  /** Constraints drawn over the sketch's own and held by no one: the Dimension tool's preview of the dimension being placed (F22). */
  extra?: readonly SketchConstraint[]
}

/** The sketch as a drag shows it: `live` laid over `data`. Returns `data` itself when there is nothing to lay over. */
export function applyLive(data: SketchData, live: LiveDrag | null): SketchData {
  if (live === null) return data
  const points = { ...data.points }
  for (const [id, p] of Object.entries(live.points)) if (id in points) points[id] = p
  const entities = { ...data.entities }
  for (const [id, r] of Object.entries(live.radii)) if (entities[id]) entities[id] = { ...entities[id]!, r }
  // a placed label sits where the drag put it: no anchor, so geometry that moves with it does not shift it again
  const constraints = data.constraints.map((c) => {
    const at = live.labels[c.id]
    if (!at) return c
    const placed: typeof c = { ...c, pos: at }
    delete placed.pos_anchor
    return placed
  })
  return { points, entities, constraints: live.extra ? [...constraints, ...live.extra] : constraints }
}

/** The radius of each entity that has one. */
export function radiiOf(data: SketchData): Record<string, number> {
  return Object.fromEntries(Object.entries(data.entities).flatMap(([id, e]) => (typeof e.r === 'number' ? [[id, e.r]] : [])))
}

/** The points an entity is moved by, as freeshape/sketch.py entity_points has them. */
function entityPoints(data: SketchData, id: string): string[] {
  const e = data.entities[id]
  if (!e) return []
  return [e.p1, e.p2, e.c, e.p, e.a, ...(e.pts ?? [])].filter((p): p is string => typeof p === 'string')
}

/** A radius or diameter dimension, or an equal, fixes the radius of circle `id` (sketch_drag.py _radius_held). */
function radiusHeld(data: SketchData, id: string): boolean {
  return data.constraints.some((c) => ['radius', 'diameter', 'equal'].includes(c.type) && c.refs.includes(id))
}

/** Where the dragged items are when the pointer is at `at` and the drag began at `start`: the server's rule (sketch_drag.py _goal) without the solve. */
export function predict(data: SketchData, target: DragTarget, start: Uv, at: Uv, origin: Uv | null = null): LiveDrag {
  const dx = at[0] - start[0]
  const dy = at[1] - start[1]
  const none = { points: {}, radii: {}, labels: {} }
  if (target.kind === 'point') {
    const p = data.points[target.id]
    return p ? { ...none, points: { [target.id]: [p[0] + dx, p[1] + dy] } } : none
  }
  if (target.kind === 'dimension') return origin ? { ...none, labels: { [target.id]: [origin[0] + dx, origin[1] + dy] } } : none
  const e = data.entities[target.id]
  if (!e) return none
  if (e.type === 'circle') {
    const c = data.points[e.c ?? '']
    // a held radius cannot follow the rim: the circle moves whole, as the server solves it
    if (c && radiusHeld(data, target.id)) return { ...none, points: { [e.c ?? '']: [c[0] + dx, c[1] + dy] } }
    // the rim follows the pointer by how far it has gone from the centre since the press (sketch_drag.py _goal)
    const grown = c ? Math.hypot(at[0] - c[0], at[1] - c[1]) - Math.hypot(start[0] - c[0], start[1] - c[1]) : 0
    return c ? { ...none, radii: { [target.id]: Math.max((e.r ?? 0) + grown, 1e-3) } } : none
  }
  const points: Record<string, Uv> = {}
  for (const id of entityPoints(data, target.id)) {
    const p = data.points[id]
    if (p && id !== 'origin') points[id] = [p[0] + dx, p[1] + dy]
  }
  return { ...none, points }
}

/** How the sketch moves with the pointer from an answer on (sketch_session.py drag_move): mm per mm of the pointer's x and y. */
export interface Follow {
  /** [du/dx, dv/dx, du/dy, dv/dy] of each point that moves. */
  points: Readonly<Record<string, readonly number[]>>
  /** [dr/dx, dr/dy] of each circle whose radius changes. */
  radii: Readonly<Record<string, readonly number[]>>
}

/** The last place the server solved: the sketch there, the pointer it was solved for, and how it goes on. */
export interface Solved {
  points: Readonly<Record<string, Uv>>
  radii: Readonly<Record<string, number>>
  at: Uv
  follow: Follow
}

export const isRecord = (v: unknown): v is Record<string, unknown> => typeof v === 'object' && v !== null

export function parseFollow(v: unknown): Follow {
  const part = (x: unknown): Record<string, readonly number[]> => (isRecord(x) ? (x as Record<string, readonly number[]>) : {})
  return isRecord(v) ? { points: part(v['points']), radii: part(v['radii']) } : { points: {}, radii: {} }
}

/** The solved sketch carried on to the pointer at `at`. Everything moves together, so it keeps its constraints on the way. */
export function carryOn(s: Solved, at: Uv): LiveDrag {
  const dx = at[0] - s.at[0]
  const dy = at[1] - s.at[1]
  const points: Record<string, Uv> = { ...s.points }
  const radii: Record<string, number> = { ...s.radii }
  for (const [id, f] of Object.entries(s.follow.points)) {
    const p = points[id]
    if (p) points[id] = [p[0] + f[0]! * dx + f[2]! * dy, p[1] + f[1]! * dx + f[3]! * dy]
  }
  for (const [id, f] of Object.entries(s.follow.radii)) if (radii[id] !== undefined) radii[id] = Math.max(radii[id] + f[0]! * dx + f[1]! * dy, 1e-3)
  return { points, radii, labels: {} }
}

/** A constraint further off than this at the press is left out of the server's drag (sketch_drag.py WAS_MET). */
const WAS_MET = 1e-4

/** What one constraint joins, and how it ties it together (null: in a way that needs the solver). */
interface Join {
  /** The points it reaches; for the solver's, the entities too (a circle has a radius besides its centre). */
  points: readonly string[]
  tie: { axes: readonly (0 | 1)[]; fixed: boolean } | null
}

/** Each constraint as sketch.py _make_eq has it. An arc's ends share its radius, which is a constraint of its own. */
function joinsOf(data: SketchData): Join[] {
  const solver = (points: readonly string[]): Join => ({ points, tie: null })
  const tied = (c: SketchConstraint, [a, b]: readonly (string | undefined)[], axes: readonly (0 | 1)[]): Join => {
    const p = data.points[a ?? '']
    const q = data.points[b ?? '']
    const met = p && q && axes.every((j) => Math.abs(p[j] - q[j]) <= WAS_MET)
    return met ? { points: [a!, b!], tie: { axes, fixed: false } } : solver(reached(c))
  }
  const reached = (c: SketchConstraint): string[] => c.refs.flatMap((r) => [r, ...entityPoints(data, r)])
  const join = (c: SketchConstraint): Join => {
    const [a, b] = c.refs
    const line = data.entities[a ?? '']
    switch (c.type) {
      case 'horizontal':
      case 'vertical':
        return tied(c, c.refs.length === 1 ? [line?.p1, line?.p2] : [a, b], c.type === 'horizontal' ? [1] : [0])
      case 'coincident':
        return tied(c, [a, b], [0, 1])
      case 'concentric':
        return tied(c, [a, b].map((r) => data.entities[r ?? '']?.c ?? r), [0, 1])
      case 'fix': {
        const p = data.points[a ?? '']
        const at: unknown = c.value
        const met = p && Array.isArray(at) && Math.abs(p[0] - Number(at[0])) <= WAS_MET && Math.abs(p[1] - Number(at[1])) <= WAS_MET
        return met ? { points: [a!], tie: { axes: [0, 1], fixed: true } } : solver(reached(c))
      }
      default:
        return solver(reached(c))
    }
  }
  const arcs = Object.keys(data.entities).filter((id) => data.entities[id]!.type === 'arc')
  return [...data.constraints.map(join), ...arcs.map((id) => solver(entityPoints(data, id)))]
}

/**
 * Where a drag has the sketch before the server's first word, or null when only the server can say. When every constraint
 * that reaches the dragged item ties coordinates together (horizontal, vertical, coincident), the coordinates tied to a
 * dragged one move as it does, and stay when one of them is fixed: the origin's, or a fixed point's. That is the server's
 * answer exactly, and no solve.
 */
export function aheadOfServer(data: SketchData, target: DragTarget, start: Uv, at: Uv): LiveDrag | null {
  const seeds = target.kind === 'point' ? [target.id] : entityPoints(data, target.id)
  const joins = joinsOf(data)
  // everything the constraints join to the item, as sketch_drag.py _joined has it; the origin joins nothing
  const near = new Set([target.id, ...seeds].filter((p) => p !== 'origin'))
  const ties = new Set<Join>()
  for (const p of near) {
    for (const j of joins) {
      if (ties.has(j) || !j.points.includes(p)) continue
      if (j.tie === null) return null
      ties.add(j)
      for (const q of j.points) if (q !== 'origin') near.add(q)
    }
  }
  const moved = predict(data, target, start, at)
  // a circle's rim changes its radius alone, whatever its centre is tied to
  if (Object.keys(moved.radii).length > 0) return moved
  const by = [at[0] - start[0], at[1] - start[1]] as const
  const points: Record<string, [number, number]> = {}
  for (const axis of [0, 1] as const) {
    for (const seed of seeds) {
      if (seed === 'origin') continue
      const same = new Set([seed])
      let fixed = false
      for (const p of same) {
        for (const j of ties) {
          if (!j.tie!.axes.includes(axis) || !j.points.includes(p)) continue
          fixed ||= j.tie!.fixed
          for (const q of j.points) same.add(q)
        }
      }
      if (fixed || same.has('origin')) continue
      for (const p of same) {
        const was = data.points[p]
        if (was) (points[p] ??= [was[0], was[1]])[axis] = was[axis] + by[axis]
      }
    }
  }
  return { points, radii: {}, labels: {} }
}

/** The most a correction moves the drawing in one frame, in CSS pixels; a smaller one is made whole. */
export const EASE_STEP_PX = 0.5
/** A gap under this many pixels is rounding, not a correction. */
const NO_GAP_PX = 1e-3

/** How far what is drawn is from where the sketch should be drawn, item by item (mm). */
export interface Offset {
  points: Readonly<Record<string, Uv>>
  radii: Readonly<Record<string, number>>
}

/** The offset that keeps the drawing where it is (`from`) when it should be at `to`. Only what is in both has one. */
export function gapBetween(from: LiveDrag, to: LiveDrag): Offset {
  const points: Record<string, Uv> = {}
  const radii: Record<string, number> = {}
  for (const [id, p] of Object.entries(to.points)) {
    const q = from.points[id]
    if (q) points[id] = [q[0] - p[0], q[1] - p[1]]
  }
  for (const [id, r] of Object.entries(to.radii)) if (from.radii[id] !== undefined) radii[id] = from.radii[id] - r
  return { points, radii }
}

/** `live` drawn off its place by `offset`. */
export function shifted(live: LiveDrag, offset: Offset): LiveDrag {
  const points = { ...live.points }
  const radii = { ...live.radii }
  for (const [id, d] of Object.entries(offset.points)) {
    const p = points[id]
    if (p) points[id] = [p[0] + d[0], p[1] + d[1]]
  }
  for (const [id, d] of Object.entries(offset.radii)) if (radii[id] !== undefined) radii[id] += d
  return { ...live, points, radii }
}

/** The most an offset moves anything, mm: a circle's rim goes with its centre and its radius both. */
function sizeOf(o: Offset): number {
  const most = (sizes: number[]): number => sizes.reduce((a, b) => Math.max(a, b), 0)
  return most(Object.values(o.points).map((d) => Math.hypot(d[0], d[1]))) + most(Object.values(o.radii).map(Math.abs))
}

/** `offset`, or null when it is too small to see. Without a scale (the view looks along the plane) there is nothing to ease. */
export function visible(offset: Offset, mmPerPx: number | null): Offset | null {
  return mmPerPx !== null && sizeOf(offset) > NO_GAP_PX * mmPerPx ? offset : null
}

/**
 * The offset one frame later: nothing moves more than EASE_STEP_PX, and null when that closes it. All of it shrinks by the
 * same share, so a rectangle stays square on the way (FS-78).
 */
export function eased(offset: Offset, mmPerPx: number | null): Offset | null {
  const size = sizeOf(offset)
  if (mmPerPx === null || size <= EASE_STEP_PX * mmPerPx) return null
  const keep = 1 - (EASE_STEP_PX * mmPerPx) / size
  return {
    points: Object.fromEntries(Object.entries(offset.points).map(([id, d]) => [id, [d[0] * keep, d[1] * keep] as const])),
    radii: Object.fromEntries(Object.entries(offset.radii).map(([id, d]) => [id, d * keep])),
  }
}

/**
 * Sketch millimetres under one CSS pixel at a view position, or null when the view looks along the plane. In a tilted view
 * a pixel is more millimetres one way than the other: this is the lesser, so a length is never longer on screen than it says.
 */
export function mmPerPx(uvAt: (x: number, y: number) => Uv | null, x: number, y: number): number | null {
  const o = uvAt(x, y)
  const r = uvAt(x + 1, y)
  const d = uvAt(x, y + 1)
  if (!o || !r || !d) return null
  const [a, b, c, e] = [r[0] - o[0], r[1] - o[1], d[0] - o[0], d[1] - o[1]]
  // the smaller singular value of the 2 x 2 matrix from pixels to millimetres
  const sum = a * a + b * b + c * c + e * e
  const det = a * e - b * c
  const least = Math.sqrt(Math.max((sum - Math.sqrt(Math.max(sum * sum - 4 * det * det, 0))) / 2, 0))
  return least > 0 ? least : null
}
