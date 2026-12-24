import type { ViewSnap } from '../wire'

/**
 * What the Dimension tool picks under the pen (card I4.8), from a view's snap data (DrawingOutputs.snap): a corner or hole
 * centre, a round edge or hole seen end-on, or a straight edge. `k` is the index into the snap data's list, which is how
 * add_dimension names an end ({point: k}, {circle: k}; a line's ends go as {at: [x, y]}). Paper mm, y up.
 */
export type SnapHit =
  | { kind: 'point'; view: string; k: number; at: readonly [number, number]; centre: boolean }
  | { kind: 'circle'; view: string; k: number; c: readonly [number, number]; r: number }
  | { kind: 'line'; view: string; k: number; a: readonly [number, number]; b: readonly [number, number] }

/** The touch radius: the pen picks what lies within this many screen pixels (the desktop's mouse uses 9; a pen tip is coarser). */
export const SNAP_PX = 14

/** A hole centre wins a tie with a corner at the same spot by this much (mm), as on the desktop (drawing_ui `_find_snap`). */
const CENTRE_BIAS = 1e-9

/**
 * The snap target nearest paper point `p` in one view, within `tol` mm, in the desktop's order: a corner or hole centre
 * first (a centre wins a tie); else the nearer of a circle's rim and a straight edge. Null when nothing is within `tol`.
 */
export function snapIn(view: string, s: ViewSnap, p: readonly [number, number], tol: number): SnapHit | null {
  let best = -1
  let bestD = Infinity
  s.points.forEach((q, k) => {
    const d = Math.hypot(q[0] - p[0], q[1] - p[1]) - (s.centre[k] ? CENTRE_BIAS : 0)
    if (d < bestD) {
      best = k
      bestD = d
    }
  })
  if (best >= 0 && bestD <= tol) return { kind: 'point', view, k: best, at: s.points[best]!, centre: s.centre[best] === true }

  let hit: SnapHit | null = null
  let hitD = tol
  s.circles.forEach(([cx, cy, r], k) => {
    const d = Math.abs(Math.hypot(p[0] - cx, p[1] - cy) - r)
    if (d <= hitD) {
      hit = { kind: 'circle', view, k, c: [cx, cy], r }
      hitD = d
    }
  })
  s.lines.forEach(([ax, ay, bx, by], k) => {
    const [dx, dy] = [bx - ax, by - ay]
    const t = Math.max(0, Math.min(1, ((p[0] - ax) * dx + (p[1] - ay) * dy) / Math.max(dx * dx + dy * dy, 1e-24)))
    const d = Math.hypot(ax + dx * t - p[0], ay + dy * t - p[1])
    if (d < hitD) {
      hit = { kind: 'line', view, k, a: [ax, ay], b: [bx, by] }
      hitD = d
    }
  })
  return hit
}

/** Where a pick sits as a point: a corner or hole centre, or a circle's centre; null for an edge. */
export function pickPoint(h: SnapHit): readonly [number, number] | null {
  return h.kind === 'point' ? h.at : h.kind === 'circle' ? h.c : null
}
