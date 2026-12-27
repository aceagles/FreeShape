import { isSketchToolChord } from '../input/bindings'
import { chordOf, runKeyChord } from '../input/keys'
import type { PickPointer } from '../viewport/pick'
import { formatValue } from './draw'
import { DRAG_THRESHOLD } from './drag'
import { PREVIEW_DIM } from './pick'
import type { SketchHit } from './pick'
import type { SketchPointerTool, SketchStore, SketchTransport } from './store'
import type { SketchConstraint, SketchData, Uv } from './wire'

/** The kinds of dimension the server makes (sketch.dimension's `made.type`). */
export type DimensionType = 'distance' | 'hdistance' | 'vdistance' | 'radius' | 'diameter' | 'angle' | 'offset'

/** What a dimension on the picks would be: its type, the value it measures now (mm; degrees for an angle), and the refs the server stores for it. */
export interface DimensionSpec {
  type: DimensionType
  value: number
  refs: string[]
}

const sub = (a: Uv, b: Uv): Uv => [a[0] - b[0], a[1] - b[1]]
const len = (a: Uv): number => Math.hypot(a[0], a[1])
const cross = (a: Uv, b: Uv): number => a[0] * b[1] - a[1] * b[0]

type Option = { refs: string[]; value: number }

/**
 * The kind the picks take by themselves and every kind they can take (in the order the chooser lists them), as the server's
 * `sketch_ops._dim_options` works them out: keep the two in step (tests/dimension_kinds_cases.json pins both).
 */
function dimensionOptions(sk: SketchData, a: string, b: string | null, pos: Uv | null): { type: DimensionType; options: Partial<Record<DimensionType, Option>> } | null {
  const kind = (id: string): string | null => (id in sk.points ? 'point' : (sk.entities[id]?.type ?? null))
  const P = (id: string | undefined): Uv | null => (id === undefined ? null : (sk.points[id] ?? null))
  /** The id of the point an item stands for: itself, a point entity's point, a circle's or arc's centre, a text's start. */
  const pointOf = (id: string, t: string | null): string | null => {
    if (t === 'point') return id in sk.points ? id : (sk.entities[id]?.p ?? null)
    if (t === 'circle' || t === 'arc' || t === 'ellipse') return sk.entities[id]?.c ?? null
    if (t === 'text') return sk.entities[id]?.p ?? null
    return null
  }
  const ends = (id: string): [Uv, Uv] | null => {
    const e = sk.entities[id]
    const p1 = P(e?.p1)
    const p2 = P(e?.p2)
    return p1 && p2 ? [p1, p2] : null
  }
  const lineDistance = (p: Uv, l: [Uv, Uv]): number => {
    const d = sub(l[1], l[0])
    return Math.abs(cross(d, sub(p, l[0]))) / (len(d) || 1)
  }
  const one = (type: DimensionType, refs: string[], value: number) => ({ type, options: { [type]: { refs, value } } })
  const ta = kind(a)
  const tb = b === null ? null : kind(b)
  if (ta === null || (b !== null && tb === null)) return null
  if (b === null) {
    const e = sk.entities[a]
    if (ta === 'line') {
      const l = ends(a)
      return l ? one('distance', [a], len(sub(l[1], l[0]))) : null
    }
    if (ta === 'circle' && e?.r !== undefined) return one('diameter', [a], 2 * e.r)
    if (ta === 'arc') {
      const c = P(e?.c)
      const p1 = P(e?.p1)
      return c && p1 ? one('radius', [a], len(sub(p1, c))) : null
    }
    if (ta === 'ellipse' && e?.r !== undefined) return one('radius', [a], e.r)
    return null
  }
  if (ta === 'line' && tb === 'line') {
    const l1 = ends(a)
    const l2 = ends(b)
    const e2 = sk.entities[b]
    if (!l1 || !l2 || !e2?.p1 || !e2.p2) return null
    const d1 = sub(l1[1], l1[0])
    const d2 = sub(l2[1], l2[0])
    const n1 = len(d1)
    const n2 = len(d2)
    if (n1 === 0 || n2 === 0) return null
    const cr = Math.abs(cross(d1, d2)) / (n1 * n2)
    const q1 = lineDistance(l2[0], l1)
    if (cr < 1e-3) return one('distance', [e2.p1, a], q1)
    const dt = (d1[0] * d2[0] + d1[1] * d2[1]) / (n1 * n2)
    // not parallel, a distance is that of the end of the second line farther from the first line (its first end when equally far)
    const q2 = lineDistance(l2[1], l1)
    const far: Option = q2 > q1 + 1e-9 ? { refs: [e2.p2, a], value: q2 } : { refs: [e2.p1, a], value: q1 }
    return { type: 'angle', options: { angle: { refs: [a, b], value: (Math.atan2(cr, dt) * 180) / Math.PI }, distance: far } }
  }
  if (ta === 'line' || tb === 'line') {
    const line = ta === 'line' ? a : b
    const other = ta === 'line' ? b : a
    const pid = pointOf(other, ta === 'line' ? tb : ta)
    const p = P(pid ?? undefined)
    const l = ends(line)
    return pid && p && l ? one('distance', [pid, line], lineDistance(p, l)) : null
  }
  const pa = pointOf(a, ta)
  const pb = pointOf(b, tb)
  const A = P(pa ?? undefined)
  const B = P(pb ?? undefined)
  if (!pa || !pb || !A || !B) return null
  if ((ta === 'circle' || ta === 'arc') && (tb === 'circle' || tb === 'arc') && len(sub(A, B)) < 1e-6) {
    // two circles or arcs about one centre: the gap between the curves, as the offset dimension [larger, smaller]
    const radius = (id: string): number => {
      const e = sk.entities[id]
      const p1 = P(e?.p1)
      const c = P(e?.c)
      return e?.type === 'arc' ? (p1 && c ? len(sub(p1, c)) : 0) : (e?.r ?? 0)
    }
    const ra = radius(a)
    const rb = radius(b)
    if (Math.abs(ra - rb) > 1e-6) return one('offset', ra > rb ? [a, b] : [b, a], Math.abs(ra - rb))
  }
  let type: DimensionType = 'distance'
  if (pos !== null && Math.abs(A[0] - B[0]) > 1e-6 && Math.abs(A[1] - B[1]) > 1e-6) {
    const inU = Math.min(A[0], B[0]) <= pos[0] && pos[0] <= Math.max(A[0], B[0])
    const inV = Math.min(A[1], B[1]) <= pos[1] && pos[1] <= Math.max(A[1], B[1])
    if (inU && !inV) type = 'hdistance'
    else if (inV && !inU) type = 'vdistance'
  }
  const refs = [pa, pb]
  return { type, options: { distance: { refs, value: len(sub(A, B)) }, hdistance: { refs, value: Math.abs(A[0] - B[0]) }, vdistance: { refs, value: Math.abs(A[1] - B[1]) } } }
}

/**
 * The kinds of dimension the picks can take, in the order the chooser lists them (the server's `sketch_ops.dim_kinds`): two
 * points (or centres) distance, hdistance, vdistance; two circles or arcs about one centre (and not the same size) offset,
 * the gap between them; two lines angle and distance, or only distance when parallel; anything else the one kind `dimensionSpec` gives. Empty when the picks take no dimension.
 */
export function dimensionKinds(sk: SketchData, a: string, b: string | null): DimensionType[] {
  const got = dimensionOptions(sk, a, b, null)
  return got ? (Object.keys(got.options) as DimensionType[]) : []
}

/**
 * The dimension the picks take, as the server's `sketch_ops.dim_spec` decides it (the desktop's Dimension tool): one line
 * its length, one circle its diameter, one arc its radius; two lines an angle, or their distance when parallel; a point
 * (or a circle's or arc's centre) and a line, or two points, a distance; two circles or arcs about one centre an offset (refs
 * [larger, smaller]): the gap between the two curves. Two points far apart in both directions take a
 * horizontal or vertical distance when `pos` lies beside their box. `kind` asks for one of `dimensionKinds` instead (two
 * lines that are not parallel: the distance of the end of `b` farther from the line `a`). Null when the picks take no
 * dimension, or not that kind. `a` and `b` are ids of points or entities; `b` is null for one item.
 */
export function dimensionSpec(sk: SketchData, a: string, b: string | null, pos: Uv | null, kind?: DimensionType): DimensionSpec | null {
  const got = dimensionOptions(sk, a, b, pos)
  const type = kind ?? got?.type
  const o = got && type ? got.options[type] : undefined
  return o && type ? { type, value: o.value, refs: o.refs } : null
}

/**
 * Where the label of a dimension of kind `spec.type` goes when the user tapped at `at` and then chose the kind on the pad (F39):
 * `at` itself when it suits the kind, else the place a drag to the natural side nearest `at` would give.
 *  - an angle, a plain distance of two points, a length, a radius, a diameter: `at` always suits.
 *  - a horizontal distance of two points suits beside their box above or below it (where the desktop's drag gives it): u is
 *    kept when it lies between the points, else it is their middle; v is kept when it is outside the box, else it goes above or
 *    below the box, whichever is nearer `at` (above on a tie). A vertical distance is the same with u and v swapped (right on a tie).
 *  - a distance of a point from a line (two lines: the far end of the second from the first) suits when `at` is beside the
 *    measured segment, the point to the foot of its perpendicular. Otherwise the label goes beside the middle of that segment,
 *    on the side `at` is on.
 * A label moved off the place tapped sits as far from the geometry as the tap was, within a fifth of the measured size and the
 * whole of it (the box's diagonal; the segment's length).
 */
export function labelPlace(sk: SketchData, spec: DimensionSpec, at: Uv): Uv {
  const P = (id: string | undefined): Uv | null => (id === undefined ? null : (sk.points[id] ?? null))
  const clamp = (x: number, lo: number, hi: number): number => Math.min(Math.max(x, lo), hi)
  const [ra, rb] = spec.refs
  const A = P(ra)
  if (spec.refs.length !== 2 || !A) return at
  const B = P(rb)
  if (spec.type === 'hdistance' || spec.type === 'vdistance') {
    if (!B) return at
    // i: the axis the dimension runs along; j: the one its label is off the box on
    const i = spec.type === 'hdistance' ? 0 : 1
    const j = 1 - i
    const lo = [Math.min(A[0], B[0]), Math.min(A[1], B[1])]
    const hi = [Math.max(A[0], B[0]), Math.max(A[1], B[1])]
    const out = [at[0], at[1]]
    const within = (k: number): boolean => lo[k]! <= at[k]! && at[k]! <= hi[k]!
    if (!within(i)) out[i] = (lo[i]! + hi[i]!) / 2
    if (within(j)) {
      const diag = Math.hypot(hi[0]! - lo[0]!, hi[1]! - lo[1]!)
      const off = clamp(Math.max(lo[i]! - at[i]!, at[i]! - hi[i]!, 0), 0.2 * diag, diag)
      out[j] = at[j]! - lo[j]! < hi[j]! - at[j]! ? lo[j]! - off : hi[j]! + off
    }
    return [out[0]!, out[1]!]
  }
  const line = sk.entities[rb ?? '']
  const l1 = P(line?.p1)
  const l2 = P(line?.p2)
  if (spec.type !== 'distance' || B || !l1 || !l2) return at
  // a point and a line: the measured segment runs from the point to the foot of its perpendicular
  const d = sub(l2, l1)
  const n = len(d)
  if (n === 0) return at
  const u: Uv = [d[0] / n, d[1] / n]
  const t = (A[0] - l1[0]) * u[0] + (A[1] - l1[1]) * u[1]
  const foot: Uv = [l1[0] + u[0] * t, l1[1] + u[1] * t]
  const seg = sub(foot, A)
  const L = len(seg)
  if (L < 1e-9) return at
  const along = ((at[0] - A[0]) * seg[0] + (at[1] - A[1]) * seg[1]) / (L * L)
  if (along >= 0 && along <= 1) return at
  // beside the middle of the segment: off it along the line's direction, towards `at`
  const side = (at[0] - A[0]) * u[0] + (at[1] - A[1]) * u[1]
  const off = clamp(Math.abs(side), 0.2 * L, L) * (side < 0 ? -1 : 1)
  return [(A[0] + foot[0]) / 2 + u[0] * off, (A[1] + foot[1]) / 2 + u[1] * off]
}

/** The text a pad opens with for a value: "25 mm", "45 deg". */
export const padText = (type: string, value: number): string => `${formatValue(value)} ${type === 'angle' ? 'deg' : 'mm'}`

/** A kind's name on the chooser: short, so three fit across the pad. */
export const KIND_NAMES: Record<DimensionType, string> = { distance: 'Distance', hdistance: 'Horizontal', vdistance: 'Vertical', radius: 'Radius', diameter: 'Diameter', angle: 'Angle', offset: 'Offset' }

const LABELS: Record<string, string> = { distance: 'Distance', hdistance: 'Horizontal distance', vdistance: 'Vertical distance', radius: 'Radius', diameter: 'Diameter', angle: 'Angle', offset: 'Offset' }

/** A number typed plainly goes as a JSON number; anything else (units, 2*10, #width) goes as the text the user typed, for the server to evaluate. */
export const valueOf = (text: string): number | string => {
  const t = text.trim()
  return /^[+-]?(\d+\.?\d*|\.\d+)$/.test(t) ? Number(t) : t
}

/** The pad session of the Dimension tool: a new dimension being given its value, or a placed one being changed. */
export interface DimensionPadState {
  mode: 'new' | 'set'
  /** The field's label: "Length", "Diameter", "Vertical distance". */
  label: string
  /** What the field holds when it opens (after a refusal: what was tried). */
  value: string
  /** What the dimension measures or holds now; a "new" dimension sent unedited takes the server's measure. */
  initial: string
  /** The answer to the last Enter is awaited. */
  pending: boolean
  /** The server's refusal of the last Enter, in words. */
  error: string | null
  /** Bumps on a refusal so the pad field starts again on the text that was tried. */
  seq: number
  /** A new dimension whose picks can take more than one kind (F39): the kinds the chooser lists, and the one chosen. Not in the inline box. */
  kinds?: readonly DimensionType[]
  kind?: DimensionType
  /** Desktop mode with a mouse (card I9.16): the value is typed in the inline box at the dimension, not on the pad, and the dialog area stays shut. */
  inline?: true
}

export interface DimensionState {
  /** The Dimension tool is the tool on. */
  active: boolean
  /** The items picked so far (at most two). */
  picks: readonly SketchHit[]
  pad: DimensionPadState | null
  /** What the tool wants next, in words; null when it is off or the pad is open. */
  hint: string | null
}

const OFF: DimensionState = { active: false, picks: [], pad: null, hint: null }
/** Two Commits within this time (ms) on one label are a double tap, for the pen and the mouse (a finger's double tap comes from the pointer module). */
const DOUBLE_MS = 400

export interface DimensionDeps {
  sketch: SketchStore
  transport: SketchTransport
  /** Open the pad in the dialog area (it renders <DimensionPad>); and close it. */
  openPad: (tool: DimensionTool) => void
  closePad: () => void
  now?: () => number
}

/**
 * The Dimension tool (I7.11). Commit on one item (a line, a circle, an arc) or on two (two points, a point and a line, two
 * lines, two circles or arcs about one centre for the gap between them), then Commit once more where the label goes: the pad opens on the measured value and Enter sends sketch.dimension.
 * Where the label goes decides distance, horizontal or vertical distance for two points, as on the desktop; when the picks can
 * take more than one kind (two points; two lines that are not parallel) the pad's chooser changes it before Enter (F39), and
 * the dimension about to be made is drawn on the view while the pad is open. A double tap on
 * a dimension's label opens the pad on its value (any tool) and Enter sends sketch.dimension.set. A refusal keeps the pad open
 * on what was tried, with the server's words, and the sketch as it was.
 */
export class DimensionTool implements SketchPointerTool {
  private state: DimensionState = OFF
  private readonly listeners = new Set<() => void>()
  private off: (() => void)[] = []
  private last: { id: string; t: number } | null = null
  /** What the pad's Enter was for, to match the answer. */
  private sent: { type: string; constraint?: string } | null = null
  /** Where the label of the pending dimension goes (`pos`: what is sent and previewed), and where the user tapped for it (`at`: `pos` until the chooser moves the label, F39). */
  private placing: { picks: string[]; pos: Uv | null; at: Uv | null; kind?: DimensionType } | null = null
  private target: string | null = null
  /** Desktop mode: a mouse's dimension takes its value in the inline box (setDesktop). */
  private desktop = false
  /** Desktop mode, a mouse press in the view: what it went down on and how it has gone since (F22). */
  private gesture: { picked: boolean; uv: Uv | null; moved: boolean; dropped: boolean } | null = null
  /** The preview of the dimension being placed is on the view (it is the store's `live`). */
  private previewKey: string | null = null
  /** The dimension the open pad is about to make, drawn on the view until the pad closes (F39); null with no pad, a placed dimension's pad, or the inline box. */
  private padPreview: SketchConstraint | null = null
  private readonly now: () => number

  constructor(private readonly deps: DimensionDeps) {
    this.now = deps.now ?? (() => Date.now())
    deps.sketch.pointerTool = this
  }

  attach(): void {
    if (this.off.length > 0) return
    this.deps.sketch.pointerTool = this
    this.off = [this.deps.transport.onSketch((m) => this.onMessage(m)), this.deps.sketch.subscribe(() => this.onSketch())]
  }
  detach(): void {
    for (const f of this.off) f()
    this.off = []
    if (this.deps.sketch.pointerTool === this) this.deps.sketch.pointerTool = null
  }

  readonly subscribe = (l: () => void): (() => void) => {
    this.listeners.add(l)
    return () => this.listeners.delete(l)
  }
  readonly getState = (): DimensionState => this.state

  private set(patch: Partial<DimensionState>): void {
    this.state = { ...this.state, ...patch }
    this.listeners.forEach((l) => l())
  }

  /** Desktop mode is on (true) or Tablet mode is (false). A switch closes an open box or pad: nothing is half done. */
  setDesktop(on: boolean): void {
    if (on === this.desktop) return
    if (this.state.pad !== null) this.padCancel()
    this.desktop = on
    this.gesture = null
    this.hidePreview()
    if (this.state.active && this.state.hint !== null && this.state.pad === null) this.set({ hint: this.hintFor(this.state.picks) })
  }

  /** The tool is chosen on the strip (true) or another one is (false). */
  setActive(on: boolean): void {
    if (on === this.state.active) return
    this.closePad()
    this.clearPicks()
    this.gesture = null
    this.hidePreview()
    this.set({ active: on, hint: on ? this.hintFor([]) : null })
  }

  private hintFor(picks: readonly SketchHit[]): string {
    const sk = this.deps.sketch.getState().view?.sketch
    // Desktop mode is a mouse's: Click, and a press that drags to the place (F22)
    const verb = this.desktop ? 'Click' : 'Tap'
    if (picks.length === 0) return this.desktop ? 'Click a line, circle, arc or point, or press on it and drag to where the dimension goes' : 'Pick a line, circle, arc or point to dimension'
    if (picks.length === 2) return `${verb} where the dimension goes`
    const first = picks[0]!
    return sk && dimensionSpec(sk, first.id, null, null) ? `${verb} where the dimension goes, or ${this.desktop ? 'click' : 'pick'} a second item` : this.desktop ? 'Click a second point or a line' : 'Pick a second point or a line'
  }

  /** The dimension the picks take with its label at `at`, as the view draws it before it is placed; null when they take none. */
  private previewOf(picks: readonly SketchHit[], at: Uv): SketchConstraint | null {
    const sk = this.deps.sketch.getState().view?.sketch
    if (!sk || picks.length === 0) return null
    const refs = picks.map((p) => p.id)
    const spec = dimensionSpec(sk, refs[0]!, refs[1] ?? null, at)
    return spec === null ? null : { id: PREVIEW_DIM, type: spec.type, refs: spec.refs, value: spec.value, pos: at }
  }

  private showPreview(c: SketchConstraint | null): void {
    const key = c === null ? null : JSON.stringify(c)
    if (key === this.previewKey) return
    this.previewKey = key
    this.deps.sketch.setLive(c === null ? null : { points: {}, radii: {}, labels: {}, extra: [c] })
  }

  /** The pointer's preview goes; the open pad's own preview (if any) stays. */
  private hidePreview(): void {
    this.showPreview(this.padPreview)
  }

  /**
   * The mouse's Aim, Desktop mode (F22): once an item is picked the dimension follows the pointer, drawn as a placed one is, so
   * the next click clearly places it (the desktop's `_dim_over_item`: while the pointer is over an item it stays off, so the
   * item can be picked as the second). A press-drag past the slop marks the gesture as a drag.
   */
  aim(hit: SketchHit | null, uv: Uv | null, pointer: PickPointer, mmPerPx?: number): void {
    const s = this.state
    if (!this.desktop || pointer !== 'mouse' || !s.active || s.pad !== null || uv === null) return this.hidePreview()
    const g = this.gesture
    if (g && !g.moved && g.uv && Math.hypot(uv[0] - g.uv[0], uv[1] - g.uv[1]) > DRAG_THRESHOLD * (mmPerPx ?? 0)) g.moved = true
    const over = hit !== null && (hit.kind === 'point' || hit.kind === 'entity')
    this.showPreview(s.picks.length === 2 || (s.picks.length === 1 && !over) ? this.previewOf(s.picks, uv) : null)
  }

  /** The mouse went down (Desktop mode): an item under it is picked at once, as the desktop picks on a press; the release then places it if the press dragged. */
  press(hit: SketchHit | null, uv: Uv | null, pointer: PickPointer): void {
    this.gesture = null
    if (!this.desktop || pointer !== 'mouse' || !this.state.active || this.state.pad !== null || !this.deps.sketch.getState().view) return
    const item = hit !== null && (hit.kind === 'point' || hit.kind === 'entity') ? hit : null
    const picked = this.state.picks.length === 0 && item !== null
    if (picked) this.setPicks([item])
    this.gesture = { picked, uv, moved: false, dropped: false }
  }

  private clearPicks(): void {
    if (this.state.picks.length > 0) {
      this.set({ picks: [] })
      this.deps.sketch.clearSelection()
    }
  }

  private setPicks(picks: readonly SketchHit[], hint?: string): void {
    this.set({ picks, hint: hint ?? this.hintFor(picks) })
    this.deps.sketch.setSelection(picks)
  }

  /** The sketch closed under the tool: nothing is half done. An answer that cleared the view's live state leaves the open pad's preview on. */
  private onSketch(): void {
    if (this.padPreview !== null && this.deps.sketch.getState().open && this.deps.sketch.getState().live === null) {
      this.previewKey = null
      this.showPreview(this.padPreview)
    }
    if (!this.deps.sketch.getState().open && (this.state.active || this.state.pad !== null || this.state.picks.length > 0)) {
      this.closePad()
      this.set({ ...OFF })
    }
  }

  /** The pointer's Commit: true when the tool took it (the selection then does nothing). */
  commit(hit: SketchHit | null, uv: Uv | null, pointer: PickPointer, mmPerPx?: number): boolean {
    const g = this.gesture
    this.gesture = null
    this.hidePreview()
    if (g && this.desktop && pointer === 'mouse' && this.state.active) {
      if (g.dropped) return true // Esc during the press: nothing is picked or placed by its release
      if (g.uv && uv && Math.hypot(uv[0] - g.uv[0], uv[1] - g.uv[1]) > DRAG_THRESHOLD * (mmPerPx ?? 0)) g.moved = true
      // a press that picked an item and let go in place is only the pick; the label goes at the next click
      if (g.picked && !g.moved) return true
    }
    if (pointer !== 'touch' && hit?.kind === 'dimension') {
      const prev = this.last
      const t = this.now()
      this.last = { id: hit.id, t }
      if (prev && prev.id === hit.id && t - prev.t < DOUBLE_MS) {
        this.last = null
        if (this.doubleTap(hit, pointer)) return true
      }
    } else this.last = null
    const s = this.state
    if (!s.active) return false
    // the pad has the say while it is open; a Commit in the view neither picks nor places
    if (s.pad !== null) return true
    const sk = this.deps.sketch.getState().view?.sketch
    if (!sk) return true
    const item = hit !== null && (hit.kind === 'point' || hit.kind === 'entity') ? hit : null
    const picks = s.picks
    if (picks.length === 0) {
      if (item) this.setPicks([item])
      return true
    }
    const first = picks[0]!
    if (picks.length === 1 && item && item.id !== first.id && !this.isEndOf(sk, item, first)) {
      if (dimensionSpec(sk, first.id, item.id, null) === null) {
        this.set({ hint: 'Those two items take no dimension. Pick another, or Select to start over' })
        return true
      }
      this.setPicks([first, item])
      return true
    }
    // a Commit anywhere else places the label
    if (picks.length === 1 && dimensionSpec(sk, first.id, null, null) === null) {
      this.set({ hint: this.hintFor(picks) })
      return true
    }
    this.place(sk, picks.map((p) => p.id), uv, pointer)
    return true
  }

  /** `item` is a point of the line `first`: the end of the very line being dimensioned is no second item. */
  private isEndOf(sk: SketchData, item: SketchHit, first: SketchHit): boolean {
    const e = sk.entities[first.id]
    return item.kind === 'point' && e !== undefined && (e.p1 === item.id || e.p2 === item.id)
  }

  private place(sk: SketchData, picks: string[], uv: Uv | null, pointer: PickPointer): void {
    const spec = dimensionSpec(sk, picks[0]!, picks[1] ?? null, uv)
    if (spec === null) {
      this.clearPicks()
      this.set({ hint: 'Those items take no dimension' })
      return
    }
    const kind = spec.type === 'hdistance' || spec.type === 'vdistance' ? spec.type : undefined
    this.placing = { picks, pos: uv, at: uv, ...(kind ? { kind } : {}) }
    const text = padText(spec.type, spec.value)
    this.target = null
    this.sent = null
    // the inline box has no chooser: there the label's place decides, as on the desktop
    const inline = this.desktop && pointer === 'mouse'
    const kinds = inline ? [] : dimensionKinds(sk, picks[0]!, picks[1] ?? null)
    const pad: DimensionPadState = { mode: 'new', label: this.labelOf(picks, spec.type), value: text, initial: text, pending: false, error: null, seq: 0, ...(kinds.length > 1 ? { kinds, kind: spec.type } : {}) }
    this.padPreview = inline ? null : this.previewConstraint(spec, uv)
    this.openSession(pad, pointer)
    this.hidePreview()
  }

  private labelOf(picks: readonly string[], type: DimensionType): string {
    return picks.length === 1 && type === 'distance' ? 'Length' : (LABELS[type] ?? 'Value')
  }

  private previewConstraint(spec: DimensionSpec, pos: Uv | null): SketchConstraint {
    return { id: PREVIEW_DIM, type: spec.type, refs: spec.refs, value: spec.value, ...(pos ? { pos } : {}) }
  }

  /**
   * The pad's chooser (F39): the new dimension measures `kind` instead (one of the pad's `kinds`). The pad's label and value,
   * and the preview on the view (drawn as the pointer's preview is, with its label where `labelPlace` puts it for that kind),
   * become that kind's; the value starts again on its measure. Enter then sends the kind and that label place.
   */
  setKind = (kind: DimensionType): void => {
    const pad = this.state.pad
    const p = this.placing
    const sk = this.deps.sketch.getState().view?.sketch
    if (pad === null || pad.mode !== 'new' || pad.pending || p === null || !sk || pad.kind === kind || !pad.kinds?.includes(kind)) return
    const spec = dimensionSpec(sk, p.picks[0]!, p.picks[1] ?? null, p.at, kind)
    if (spec === null) return
    // the label stays where it was tapped when that suits the kind, else it goes to the natural side (labelPlace)
    const pos = p.at === null ? null : labelPlace(sk, spec, p.at)
    this.placing = { ...p, kind, pos }
    const text = padText(spec.type, spec.value)
    this.padPreview = this.previewConstraint(spec, pos)
    this.set({ pad: { ...pad, kind, label: this.labelOf(p.picks, spec.type), value: text, initial: text, error: null, seq: pad.seq + 1 } })
    this.hidePreview()
  }

  /** Shows the value's session: in the inline box for a mouse in Desktop mode, else on the pad in the dialog area. */
  private openSession(pad: DimensionPadState, pointer: PickPointer): void {
    const inline = this.desktop && pointer === 'mouse'
    this.set({ pad: inline ? { ...pad, inline } : pad, hint: null })
    if (!inline) this.deps.openPad(this)
  }

  /** Where the inline box goes: the label of the dimension being changed (its id), or the point where the new label goes. */
  inlineAnchor(): { constraint: string } | { uv: Uv; picks: readonly string[]; points: Readonly<Record<string, Uv>> } | null {
    if (this.state.pad?.inline !== true) return null
    if (this.target !== null) return { constraint: this.target }
    const p = this.placing
    const points = this.deps.sketch.getState().view?.sketch.points ?? {}
    return p === null ? null : { uv: p.pos ?? [0, 0], picks: p.picks, points }
  }

  /** A double tap (or double click) on a dimension's label: the pad (Desktop mode with a mouse: the inline box) opens on its value. True when it did. */
  doubleTap(hit: SketchHit, pointer: PickPointer = 'touch'): boolean {
    if (hit.kind !== 'dimension') return false
    const c = this.deps.sketch.getState().view?.sketch.constraints.find((k) => k.id === hit.id)
    if (!c || c.value === undefined) return false
    this.closePad()
    this.clearPicks()
    // a dimension made from an expression opens on that text, so it can be edited
    const text = c.expr ?? padText(c.type, c.value)
    this.placing = null
    this.target = c.id
    this.sent = null
    this.openSession({ mode: 'set', label: c.type === 'distance' && c.refs.length === 1 ? 'Length' : (LABELS[c.type] ?? 'Value'), value: text, initial: text, pending: false, error: null, seq: 0 }, pointer)
    return true
  }

  /**
   * Esc (Desktop mode): the open value box or pad closes, or else the picks made so far are dropped and the tool stays on, as the
   * desktop's escape does. True when there was something to close.
   */
  escape(): boolean {
    if (this.gesture) this.gesture.dropped = true
    this.hidePreview()
    if (this.state.pad !== null) {
      this.padCancel()
      return true
    }
    if (this.state.picks.length === 0) return false
    this.clearPicks()
    this.set({ hint: this.hintFor([]) })
    return true
  }

  /**
   * A key pressed in a new dimension's value box or pad while the value is as it opened (the desktop's `_offer_dims` tool_key):
   * when it is a tool key, the box closes with no dimension and the key then does what it does in the sketch. True when it took the key.
   */
  readonly toolKey = (e: Parameters<typeof chordOf>[0]): boolean => {
    if (this.state.pad?.mode !== 'new' || !isSketchToolChord(chordOf(e))) return false
    this.padCancel()
    return runKeyChord(e)
  }

  /** The pad's Enter. */
  padCommit = (text: string): void => {
    const pad = this.state.pad
    if (pad === null || pad.pending) return
    const typed = text.trim()
    if (pad.mode === 'set') {
      if (typed === pad.initial) return this.padCancel()
      const msg = { type: 'sketch.dimension.set', constraint: this.target ?? '', value: valueOf(typed) }
      this.sent = { type: msg.type, constraint: msg.constraint }
      this.send(msg, typed)
      return
    }
    const p = this.placing
    if (p === null) return
    // left as measured, the value is not sent: the server keeps the exact measure, not the rounded text
    const msg = {
      type: 'sketch.dimension',
      picks: p.picks,
      ...(p.pos ? { pos: [p.pos[0], p.pos[1]] } : {}),
      ...(p.kind ? { kind: p.kind } : {}),
      ...(typed !== pad.initial ? { value: valueOf(typed) } : {}),
    }
    this.sent = { type: msg.type }
    this.send(msg, typed)
  }

  private send(msg: Record<string, unknown>, typed: string): void {
    const pad = this.state.pad!
    this.set({ pad: { ...pad, pending: true, error: null, value: typed } })
    if (!this.deps.transport.send(msg)) this.refused('The connection is down.')
  }

  /** The pad's Cancel (or the dialog's close): nothing is sent, nothing is changed. */
  padCancel = (): void => {
    if (this.state.pad === null) return
    this.closePad()
    this.clearPicks()
    this.set({ hint: this.state.active ? this.hintFor([]) : null })
  }

  /** The dialog area was closed under the pad. */
  padGone(): void {
    // the inline box is not in the dialog area: the dialog area being shut says nothing about it
    if (this.state.pad === null || this.state.pad.inline) return
    this.sent = null
    this.placing = null
    this.target = null
    this.padPreview = null
    this.hidePreview()
    this.clearPicks()
    this.set({ pad: null, hint: this.state.active ? this.hintFor([]) : null })
  }

  private closePad(): void {
    const pad = this.state.pad
    if (pad === null) return
    this.sent = null
    this.placing = null
    this.target = null
    this.padPreview = null
    this.hidePreview()
    this.set({ pad: null })
    if (!pad.inline) this.deps.closePad()
  }

  private refused(message: string): void {
    const pad = this.state.pad
    if (pad === null) return
    this.sent = null
    // the pad shows the words; the chip over the view need not say them again
    this.deps.sketch.clearError()
    this.set({ pad: { ...pad, pending: false, error: message, seq: pad.seq + 1 } })
  }

  private onMessage(m: Record<string, unknown>): void {
    const sent = this.sent
    if (sent === null || this.state.pad === null) return
    if (m['type'] === 'error') {
      const f = m['for']
      if (f === sent.type) this.refused(typeof m['message'] === 'string' ? m['message'] : 'The sketch could not take that.')
      return
    }
    if (m['type'] !== 'sketch.changed') return
    const made = m['made']
    const c = typeof made === 'object' && made !== null ? (made as Record<string, unknown>)['constraint'] : undefined
    if (typeof c !== 'string' || (sent.constraint !== undefined && c !== sent.constraint)) return
    this.closePad()
    this.clearPicks()
    this.set({ hint: this.state.active ? this.hintFor([]) : null })
  }
}
