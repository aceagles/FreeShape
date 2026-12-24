import type { DrawingOutputs } from '../../wire'
import type { Paper } from './types'

/** A view's centre line, paper mm. */
export type CentreLine = readonly [Paper, Paper]

/** The centre lines drawn in view `owner` (its CENTER-layer lines). */
export function centreLines(out: DrawingOutputs | null, owner: string): CentreLine[] {
  const lines: CentreLine[] = []
  for (const g of out?.groups ?? []) {
    if (g.owner !== owner) continue
    for (const it of g.items) if (it.kind === 'line' && it.layer === 'CENTER') lines.push([it.p0, it.p1])
  }
  return lines
}

const dist = (a: Paper, b: Paper): number => Math.hypot(a[0] - b[0], a[1] - b[1])

/** The point of segment `l` nearest `p`. */
function nearestOn(l: CentreLine, p: Paper): Paper {
  const [a, b] = l
  const dx = b[0] - a[0]
  const dy = b[1] - a[1]
  const len2 = dx * dx + dy * dy
  const t = len2 === 0 ? 0 : Math.max(0, Math.min(1, ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / len2))
  return [a[0] + t * dx, a[1] + t * dy]
}

/** Where two segments cross, or null when they are parallel or do not meet. */
function cross(l: CentreLine, m: CentreLine): Paper | null {
  const [a, b] = l
  const [c, d] = m
  const den = (b[0] - a[0]) * (d[1] - c[1]) - (b[1] - a[1]) * (d[0] - c[0])
  if (Math.abs(den) < 1e-9) return null
  const t = ((c[0] - a[0]) * (d[1] - c[1]) - (c[1] - a[1]) * (d[0] - c[0])) / den
  const u = ((c[0] - a[0]) * (b[1] - a[1]) - (c[1] - a[1]) * (b[0] - a[0])) / den
  return t < 0 || t > 1 || u < 0 || u > 1 ? null : [a[0] + t * (b[0] - a[0]), a[1] + t * (b[1] - a[1])]
}

/** What `p` snapped to: where, and what it is (for the ghost's label). */
export interface Snapped {
  at: Paper
  on: 'crossing' | 'centre line' | null
}

/**
 * `p` pulled onto the view's centre lines when within `tol` mm: a crossing of two of them first, else the nearest point of
 * one. With `crossingsOnly` (a detail's centre) a single line does not take it.
 */
export function snapToCentre(lines: readonly CentreLine[], p: Paper, tol: number, crossingsOnly = false): Snapped {
  let best: Snapped = { at: p, on: null }
  let bestD = tol
  for (let i = 0; i < lines.length; i++) {
    for (let j = i + 1; j < lines.length; j++) {
      const x = cross(lines[i]!, lines[j]!)
      if (x !== null && dist(x, p) <= bestD) {
        best = { at: x, on: 'crossing' }
        bestD = dist(x, p)
      }
    }
  }
  if (best.on !== null || crossingsOnly) return best
  for (const l of lines) {
    const q = nearestOn(l, p)
    if (dist(q, p) <= bestD) {
      best = { at: q, on: 'centre line' }
      bestD = dist(q, p)
    }
  }
  return best
}
