import type { SketchData, SketchEntity, Uv } from '../wire'

/*
 * What Offset shows before it sends: the chain a pick would offset and where its copy would land. The server (sketch_ops.offset)
 * does the real work; this is the same geometry for lines, arcs and circles, drawn as outlines, so the Drag handle and the
 * preview move with the pen. The sign follows the server: a positive distance is outward on a closed chain and a circle,
 * and to the left of the chain's first segment on an open one.
 */

const TOL = 1e-6
const ARC_STEPS = 32

/** Whether Offset takes this entity (the server refuses splines, ellipses and text). */
export const offsetable = (e: SketchEntity | undefined): boolean => e !== undefined && (e.type === 'line' || e.type === 'arc' || e.type === 'circle')

const at = (sk: SketchData, id: string | undefined): Uv | null => (id === undefined ? null : (sk.points[id] ?? null))

interface Link {
  eid: string
  fwd: boolean
}

/** The chain of lines and arcs joined end to end through `eid`, in the server's order (`_chain`): `eid` runs forward; a point two curves share continues it. */
export function chainOf(sk: SketchData, eid: string): { chain: Link[]; closed: boolean } | null {
  const e0 = sk.entities[eid]
  if (!e0 || (e0.type !== 'line' && e0.type !== 'arc')) return null
  const ends = (e: SketchEntity): [string, string] | null => ((e.type === 'line' || e.type === 'arc') && e.p1 !== undefined && e.p2 !== undefined ? [e.p1, e.p2] : null)
  const adj = new Map<string, string[]>()
  for (const [k, e] of Object.entries(sk.entities)) {
    const p = ends(e)
    if (p) for (const pid of p) adj.set(pid, [...(adj.get(pid) ?? []), k])
  }
  const [a0] = ends(e0)!
  const chain: Link[] = [{ eid, fwd: true }]
  const seen = new Set([eid])
  let closed = false
  let cur: string = eid
  let fwd: boolean = true
  for (;;) {
    const p = ends(sk.entities[cur]!)!
    const end: string = fwd ? p[1] : p[0]
    const here: string[] = adj.get(end) ?? []
    const nb: string[] = here.filter((x) => x !== cur)
    if (here.length !== 2 || nb.length === 0) break
    const nxt: string = nb[0]!
    if (nxt === eid) {
      closed = true
      break
    }
    if (seen.has(nxt)) break
    seen.add(nxt)
    const nf: boolean = ends(sk.entities[nxt]!)![0] === end
    chain.push({ eid: nxt, fwd: nf })
    cur = nxt
    fwd = nf
  }
  if (!closed) {
    cur = eid
    let start = a0
    for (;;) {
      const here = adj.get(start) ?? []
      const nb = here.filter((x) => x !== cur)
      if (here.length !== 2 || nb.length === 0 || seen.has(nb[0]!)) break
      const prv = nb[0]!
      seen.add(prv)
      const pp = ends(sk.entities[prv]!)!
      const pf = pp[1] === start
      chain.unshift({ eid: prv, fwd: pf })
      cur = prv
      start = pf ? pp[0] : pp[1]
    }
  }
  return { chain, closed }
}

const angleOf = (c: Uv, p: Uv): number => Math.atan2(p[1] - c[1], p[0] - c[0])

/** Points round the centre from angle `a0` counter-clockwise to `a1` (a full turn when equal). */
function sweep(c: Uv, r: number, a0: number, a1: number): Uv[] {
  let span = a1 - a0
  while (span <= TOL) span += 2 * Math.PI
  const n = Math.max(2, Math.ceil((ARC_STEPS * span) / (2 * Math.PI)))
  const out: Uv[] = []
  for (let i = 0; i <= n; i++) {
    const a = a0 + (span * i) / n
    out.push([c[0] + r * Math.cos(a), c[1] + r * Math.sin(a)])
  }
  return out
}

/** The entity as a polyline in the sketch (a circle closes on its first point), or null when a point is missing. */
export function outlineOf(sk: SketchData, eid: string): Uv[] | null {
  const e = sk.entities[eid]
  if (!e) return null
  if (e.type === 'line') {
    const a = at(sk, e.p1)
    const b = at(sk, e.p2)
    return a && b ? [a, b] : null
  }
  const c = at(sk, e.c)
  if (!c) return null
  if (e.type === 'circle') return e.r === undefined ? null : sweep(c, e.r, 0, 2 * Math.PI)
  const p1 = at(sk, e.p1)
  const p2 = at(sk, e.p2)
  if (e.type !== 'arc' || !p1 || !p2) return null
  return sweep(c, Math.hypot(p1[0] - c[0], p1[1] - c[1]), angleOf(c, p1), angleOf(c, p2))
}

/** The outlines of everything a pick of `eid` would offset: its chain, each curve apart, or the circle. */
export function chainOutlines(sk: SketchData, eid: string): Uv[][] {
  const e = sk.entities[eid]
  if (!e) return []
  if (e.type === 'circle') return [outlineOf(sk, eid) ?? []].filter((o) => o.length > 0)
  const c = chainOf(sk, eid)
  if (!c) return []
  return c.chain.map((l) => outlineOf(sk, l.eid)).filter((o): o is Uv[] => o !== null)
}

type Curve = { kind: 'line'; p: Uv; d: Uv } | { kind: 'circle'; c: Uv; r: number }

const sub = (a: Uv, b: Uv): Uv => [a[0] - b[0], a[1] - b[1]]
const dot = (a: Uv, b: Uv): number => a[0] * b[0] + a[1] * b[1]
const len = (a: Uv): number => Math.hypot(a[0], a[1])
const leftNormal = (v: Uv): Uv => {
  const l = Math.max(len(v), 1e-12)
  return [-v[1] / l, v[0] / l]
}

/** The server's `_intersections` of two curves. */
function intersections(c1: Curve, c2: Curve): Uv[] {
  if (c1.kind === 'line' && c2.kind === 'line') {
    const den = c1.d[0] * c2.d[1] - c1.d[1] * c2.d[0]
    if (Math.abs(den) < 1e-12) return []
    const w = sub(c2.p, c1.p)
    const t = (w[0] * c2.d[1] - w[1] * c2.d[0]) / den
    return [[c1.p[0] + t * c1.d[0], c1.p[1] + t * c1.d[1]]]
  }
  if (c1.kind === 'circle' && c2.kind === 'line') [c1, c2] = [c2, c1]
  if (c1.kind === 'line' && c2.kind === 'circle') {
    const l = len(c1.d)
    const D: Uv = [c1.d[0] / l, c1.d[1] / l]
    const f = sub(c1.p, c2.c)
    const b = dot(f, D)
    const disc = b * b - (dot(f, f) - c2.r * c2.r)
    if (disc < -1e-9) return []
    const s = Math.sqrt(Math.max(disc, 0))
    return [
      [c1.p[0] + (-b - s) * D[0], c1.p[1] + (-b - s) * D[1]],
      [c1.p[0] + (-b + s) * D[0], c1.p[1] + (-b + s) * D[1]],
    ]
  }
  if (c1.kind !== 'circle' || c2.kind !== 'circle') return []
  const d = len(sub(c2.c, c1.c))
  if (d < 1e-12 || d > c1.r + c2.r + 1e-9 || d < Math.abs(c1.r - c2.r) - 1e-9) return []
  const a = (c1.r * c1.r - c2.r * c2.r + d * d) / (2 * d)
  const h = Math.sqrt(Math.max(c1.r * c1.r - a * a, 0))
  const u: Uv = [(c2.c[0] - c1.c[0]) / d, (c2.c[1] - c1.c[1]) / d]
  const m: Uv = [c1.c[0] + a * u[0], c1.c[1] + a * u[1]]
  return [
    [m[0] - h * u[1], m[1] + h * u[0]],
    [m[0] + h * u[1], m[1] - h * u[0]],
  ]
}

interface Item {
  eid: string
  fwd: boolean
  kind: 'line' | 'arc'
  S: Uv
  E: Uv
  C?: Uv
  r2?: number
  curve: Curve
}

/** One side of the chain, each segment moved `s` to its left (the server's `_offset_side`): the items and the new corners; null when the shape cannot take it. */
function side(sk: SketchData, chain: Link[], closed: boolean, s: number): { items: Item[]; joints: Uv[] } | null {
  const items: Item[] = []
  for (const { eid, fwd } of chain) {
    const e = sk.entities[eid]!
    const p1 = at(sk, e.p1)
    const p2 = at(sk, e.p2)
    if (!p1 || !p2) return null
    const [S, E] = fwd ? [p1, p2] : [p2, p1]
    if (e.type === 'line') {
      const n = leftNormal(sub(E, S))
      const S2: Uv = [S[0] + s * n[0], S[1] + s * n[1]]
      const E2: Uv = [E[0] + s * n[0], E[1] + s * n[1]]
      items.push({ eid, fwd, kind: 'line', S: S2, E: E2, curve: { kind: 'line', p: S2, d: sub(E, S) } })
    } else {
      const C = at(sk, e.c)
      if (!C) return null
      const r = Math.hypot(p1[0] - C[0], p1[1] - C[1])
      const r2 = fwd ? r - s : r + s
      if (r2 <= TOL) return null
      const onto = (p: Uv): Uv => {
        const l = Math.max(len(sub(p, C)), 1e-12)
        return [C[0] + ((p[0] - C[0]) / l) * r2, C[1] + ((p[1] - C[1]) / l) * r2]
      }
      items.push({ eid, fwd, kind: 'arc', S: onto(S), E: onto(E), C, r2, curve: { kind: 'circle', c: C, r: r2 } })
    }
  }
  const n = items.length
  const joints: Uv[] = []
  for (let i = 0; i < n; i++) {
    if (i === 0 && !closed) {
      joints.push(items[0]!.S)
      continue
    }
    const a = items[(i - 1 + n) % n]!
    const b = items[i]!
    const guess: Uv = [(a.E[0] + b.S[0]) / 2, (a.E[1] + b.S[1]) / 2]
    if (len(sub(a.E, b.S)) < 1e-6) {
      joints.push(guess)
      continue
    }
    const cand = intersections(a.curve, b.curve)
    joints.push(cand.length === 0 ? guess : cand.reduce((best, p) => (len(sub(p, guess)) < len(sub(best, guess)) ? p : best)))
  }
  if (!closed) joints.push(items[n - 1]!.E)
  for (let i = 0; i < n; i++) {
    const it = items[i]!
    if (it.kind !== 'line') continue
    const a = joints[i]!
    const b = joints[closed ? (i + 1) % joints.length : i + 1]!
    const e = sk.entities[it.eid]!
    let src = sub(at(sk, e.p2)!, at(sk, e.p1)!)
    if (!it.fwd) src = [-src[0], -src[1]]
    if (dot(sub(b, a), src) <= TOL * Math.max(len(src), 1)) return null
  }
  return { items, joints }
}

/** The middle of a polyline: a segment's mid-point, else the point half way along its samples. */
function middleOf(pts: Uv[]): Uv {
  if (pts.length === 2) return [(pts[0]![0] + pts[1]![0]) / 2, (pts[0]![1] + pts[1]![1]) / 2]
  return pts[Math.floor(pts.length / 2)]!
}

/** The outlines of one built side, and the middle of the item for `eid`. */
function sideOutlines(built: { items: Item[]; joints: Uv[] }, closed: boolean, eid: string): { lines: Uv[][]; mark: Uv | null } {
  const { items, joints } = built
  const lines: Uv[][] = []
  let mark: Uv | null = null
  items.forEach((it, i) => {
    const a = joints[i]!
    const b = joints[closed ? (i + 1) % joints.length : i + 1]!
    let pts: Uv[]
    if (it.kind === 'line') pts = [a, b]
    else {
      const [from, to] = it.fwd ? [a, b] : [b, a]
      pts = sweep(it.C!, it.r2!, angleOf(it.C!, from), angleOf(it.C!, to))
      if (!it.fwd) pts = pts.slice().reverse()
    }
    lines.push(pts)
    if (it.eid === eid) mark = middleOf(pts)
  })
  return { lines, mark }
}

/** The signed area of the chain taken in its own order: positive when it runs counter-clockwise. */
function areaOf(sk: SketchData, chain: Link[]): number {
  const pts: Uv[] = []
  for (const l of chain) {
    const pl = outlineOf(sk, l.eid)
    if (pl) pts.push(...(l.fwd ? pl : pl.slice().reverse()))
  }
  let a = 0
  pts.forEach((p, i) => {
    const q = pts[(i + 1) % pts.length]!
    a += p[0] * q[1] - q[0] * p[1]
  })
  return a / 2
}

export interface OffsetShape {
  /** The copies, each a polyline in the sketch. */
  outlines: Uv[][]
  /** A point on the first copy of the picked curve: where the Drag handle goes. */
  mark: Uv
}

/** Where the copy of the chain through `eid` lands at `dist` (and on the other side too with `both`), or null when the shape cannot take it or `dist` is zero. */
export function offsetShape(sk: SketchData, eid: string, dist: number, both: boolean): OffsetShape | null {
  const e = sk.entities[eid]
  if (!e || Math.abs(dist) < TOL) return null
  if (e.type === 'circle') {
    const c = at(sk, e.c)
    if (!c || e.r === undefined) return null
    const radii = [e.r + dist, ...(both ? [e.r - dist] : [])]
    if (Math.min(...radii) <= TOL) return null
    const a = Math.PI / 4
    return { outlines: radii.map((r) => sweep(c, r, 0, 2 * Math.PI)), mark: [c[0] + radii[0]! * Math.cos(a), c[1] + radii[0]! * Math.sin(a)] }
  }
  const found = chainOf(sk, eid)
  if (!found) return null
  const { chain, closed } = found
  const s = closed ? (areaOf(sk, chain) > 0 ? -dist : dist) : dist
  const first = side(sk, chain, closed, s)
  const other = both ? side(sk, chain, closed, -s) : null
  if (!first || (both && !other)) return null
  const one = sideOutlines(first, closed, eid)
  const outlines = [...one.lines, ...(other ? sideOutlines(other, closed, eid).lines : [])]
  return one.mark ? { outlines, mark: one.mark } : null
}


/**
 * The distance (in the server's sign) at which the copy of `eid` passes through the sketch point `uv`: the pen or finger on
 * the Drag handle names where the copy goes. Null when the curve cannot say (a missing point).
 */
export function distanceTo(sk: SketchData, eid: string, uv: Uv): number | null {
  const e = sk.entities[eid]
  if (!e) return null
  if (e.type === 'circle') {
    const c = at(sk, e.c)
    return c && e.r !== undefined ? len(sub(uv, c)) - e.r : null
  }
  const found = chainOf(sk, eid)
  if (!found) return null
  const p1 = at(sk, e.p1)
  const p2 = at(sk, e.p2)
  if (!p1 || !p2) return null
  let s: number
  if (e.type === 'line') s = dot(leftNormal(sub(p2, p1)), sub(uv, p1))
  else {
    const c = at(sk, e.c)
    if (!c) return null
    s = Math.hypot(p1[0] - c[0], p1[1] - c[1]) - len(sub(uv, c))
  }
  return found.closed ? (areaOf(sk, found.chain) > 0 ? -s : s) : s
}
