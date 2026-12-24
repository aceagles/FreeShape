import { pickPoint, SNAP_PX, snapIn } from '../snap'
import type { SnapHit } from '../snap'
import type { DrawingToolDef, Ghost, Mark, Paper, PenTool, ToolOptions, ToolSession } from './types'

/**
 * Dimension (card I4.8), the desktop's tool (freeshape/ui/drawing_ui.py `_dim_click`, `_spec`): the pen aims at a corner,
 * hole, edge or circle (the snap target under it lights up) and lifting picks it. A circle is ready at once (a diameter);
 * two picks make the others; one edge then empty space is its length. The next lift places the text. When the picks fit
 * more than one kind (horizontal, vertical or aligned; diameter or radius) a chooser offers them, the desktop's choice
 * first; until one is tapped a linear dimension's direction follows where the text goes, as on the desktop.
 */

/** What a dimension measures: a linear one's direction (h, v, a: aligned), point to line, angle, diameter, radius. */
export type DimKind = 'h' | 'v' | 'a' | 'pl' | 'ang' | 'dia' | 'rad'

export const DIM_KIND_LABEL: Readonly<Record<DimKind, string>> = {
  h: 'Horizontal',
  v: 'Vertical',
  a: 'Aligned',
  pl: 'Point to line',
  ang: 'Angle',
  dia: 'Diameter',
  rad: 'Radius',
}

/** The annotation types that are dimensions (DIM_TYPES in freeshape/engine/executor.py). */
export const DIM_TYPES: readonly string[] = ['lin', 'pl', 'ang', 'dia', 'rad']

const SAME = 1e-6

/** A linear dimension's direction for ends A, B and text at P: the desktop's rule (drawing_ui `_orient`). */
export function orientOf(A: Paper, B: Paper, P: Paper): 'h' | 'v' | 'a' {
  if (Math.abs(A[1] - B[1]) < SAME) return 'h'
  if (Math.abs(A[0] - B[0]) < SAME) return 'v'
  const [lx, hx, ly, hy] = [Math.min(A[0], B[0]), Math.max(A[0], B[0]), Math.min(A[1], B[1]), Math.max(A[1], B[1])]
  const inX = lx <= P[0] && P[0] <= hx
  const inY = ly <= P[1] && P[1] <= hy
  if (inX && !inY) return 'h'
  if (inY && !inX) return 'v'
  return 'a'
}

/** The directions a linear dimension between A and B can take: one when they line up, else all three. */
function orients(A: Paper, B: Paper): DimKind[] {
  if (Math.abs(A[1] - B[1]) < SAME) return ['h']
  if (Math.abs(A[0] - B[0]) < SAME) return ['v']
  return ['h', 'v', 'a']
}

/** Two edges that are not parallel (they get an angle): drawing_ui `_is_angle`. */
function crossing(p: SnapHit, q: SnapHit): boolean {
  if (p.kind !== 'line' || q.kind !== 'line') return false
  const u = (h: typeof p) => {
    const [dx, dy] = [h.b[0] - h.a[0], h.b[1] - h.a[1]]
    const n = Math.hypot(dx, dy) || 1
    return [dx / n, dy / n]
  }
  const [d1, d2] = [u(p), u(q)]
  return Math.abs(d1[0]! * d2[1]! - d1[1]! * d2[0]!) > 1e-3
}

/** Whether the picks can be placed: a circle alone, two picks, or one edge (its length). */
export function placeable(picks: readonly SnapHit[]): boolean {
  return picks.length === 2 || (picks.length === 1 && (picks[0]!.kind === 'circle' || picks[0]!.kind === 'line'))
}

/** Whether the picks take no more ends: the next lift places the text. */
export function complete(picks: readonly SnapHit[]): boolean {
  return picks.length === 2 || (picks.length === 1 && picks[0]!.kind === 'circle')
}

/**
 * The kinds the picks fit and the one the desktop would make with the text at `pos` (its first choice); null when the picks
 * are not placeable yet.
 */
export function kindsFor(picks: readonly SnapHit[], pos: Paper): { kinds: DimKind[]; auto: DimKind } | null {
  if (!placeable(picks)) return null
  const [p, q] = picks
  if (q === undefined) {
    if (p!.kind === 'circle') return { kinds: ['dia', 'rad'], auto: 'dia' }
    if (p!.kind !== 'line') return null
    return { kinds: orients(p!.a, p!.b), auto: orientOf(p!.a, p!.b, pos) }
  }
  if (crossing(p!, q)) return { kinds: ['ang'], auto: 'ang' }
  if (p!.kind === 'line' || q.kind === 'line') return { kinds: ['pl'], auto: 'pl' }
  const [A, B] = [pickPoint(p!)!, pickPoint(q)!]
  const kinds = orients(A, B)
  const auto = orientOf(A, B, pos)
  return { kinds, auto: kinds.includes(auto) ? auto : kinds[0]! }
}

const round = (v: number): number => Math.round(v * 100) / 100

/** An end as add_dimension takes it: a corner or hole centre by index, a circle by index (its centre). */
function ref(h: SnapHit): Record<string, unknown> {
  if (h.kind === 'point') return { point: h.k }
  if (h.kind === 'circle') return { circle: h.k }
  return { at: [...h.a] }
}
const lineEnds = (h: Extract<SnapHit, { kind: 'line' }>) => [{ at: [...h.a] }, { at: [...h.b] }]

/** The add_dimension edit for the picks as kind `kind` with the text at `pos`; null when the kind does not fit them. */
export function dimensionEdit(picks: readonly SnapHit[], kind: DimKind, pos: Paper): Record<string, unknown> | null {
  const fit = kindsFor(picks, pos)
  if (fit === null || !fit.kinds.includes(kind)) return null
  const [p, q] = [picks[0]!, picks[1]]
  const d: Record<string, unknown> = { view: p.view, pos: [round(pos[0]), round(pos[1])] }
  if (kind === 'dia' || kind === 'rad') Object.assign(d, { type: kind, a: ref(p) })
  else if (kind === 'ang' && p.kind === 'line' && q?.kind === 'line') {
    const [a, b] = lineEnds(p)
    const [c, e] = lineEnds(q)
    Object.assign(d, { type: 'ang', a, b, c, d: e })
  } else if (kind === 'pl' && q !== undefined) {
    // a point (or the first end of the other edge) and the edge: the square distance to it
    const [line, other] = q.kind === 'line' ? [q, p] : [p, q]
    if (line.kind !== 'line') return null
    const [b, b2] = lineEnds(line)
    Object.assign(d, { type: 'pl', a: other.kind === 'line' ? lineEnds(other)[0] : ref(other), b, b2 })
  } else if (q === undefined && p.kind === 'line') {
    const [a, b] = lineEnds(p)
    Object.assign(d, { type: 'lin', a, b, orient: kind })
  } else if (q !== undefined) Object.assign(d, { type: 'lin', a: ref(p), b: ref(q), orient: kind })
  else return null
  return { op: 'add_dimension', dimension: d }
}

/** The set_dimension edit that moves a dimension's text to `pos`. */
export const dimensionTextEdit = (id: string, pos: Paper): Record<string, unknown> => ({ op: 'set_dimension', id, pos: [round(pos[0]), round(pos[1])] })

/** The set_dimension edit of a dimension's override text (empty: its value again). */
export const dimensionValueEdit = (id: string, text: string): Record<string, unknown> => ({ op: 'set_dimension', id, text })

const NAMES: Readonly<Record<SnapHit['kind'], string>> = { point: 'Corner', circle: 'Circle', line: 'Edge' }
const hitName = (h: SnapHit): string => (h.kind === 'point' && h.centre ? 'Hole centre' : NAMES[h.kind])

function markOf(h: SnapHit, state: Mark['state']): Mark {
  if (h.kind === 'point') return { state, kind: 'point', at: h.at, centre: h.centre }
  if (h.kind === 'circle') return { state, kind: 'circle', c: h.c, r: h.r }
  return { state, kind: 'line', a: h.a, b: h.b }
}

/** Where the ghost's line starts from a pick: its point, or an edge's middle. */
const anchor = (h: SnapHit): Paper => (h.kind === 'line' ? [(h.a[0] + h.b[0]) / 2, (h.a[1] + h.b[1]) / 2] : pickPoint(h)!)

const samePoint = (p: SnapHit, q: SnapHit): boolean => {
  const [a, b] = [pickPoint(p), pickPoint(q)]
  return a !== null && b !== null && Math.hypot(a[0] - b[0], a[1] - b[1]) < 1e-9
}

function pen(session: ToolSession): PenTool {
  let picks: SnapHit[] = []
  let aim: Paper | null = null
  let hover: SnapHit | null = null
  /** The last place the pen was: what the chooser shows a lift there would make. */
  let last: Paper | null = null
  let chosen: DimKind | null = null
  let note: string | null = null

  const snapAt = (p: Paper): SnapHit | null => {
    const out = session.outputs()
    const view = session.viewAt(p)
    const s = view === null ? undefined : out?.snap[view]
    return view === null || s === undefined ? null : snapIn(view, s, p, SNAP_PX / session.scale())
  }
  const kindAt = (pos: Paper): DimKind | null => {
    const fit = kindsFor(picks, pos)
    if (fit === null) return null
    return chosen !== null && fit.kinds.includes(chosen) ? chosen : fit.auto
  }
  /** Whether a lift at `p` places the text (else it picks). */
  const placing = (p: Paper): boolean => complete(picks) || (picks.length === 1 && picks[0]!.kind === 'line' && snapAt(p) === null)
  const reset = () => {
    picks = []
    chosen = null
  }
  const place = (p: Paper) => {
    const kind = kindAt(p)
    const edit = kind === null ? null : dimensionEdit(picks, kind, p)
    reset()
    if (edit === null) return
    note = null
    session.send(edit).catch(() => undefined)
  }
  const aimAt = (p: Paper) => {
    aim = p
    last = p
    hover = placing(p) ? null : snapAt(p)
  }
  return {
    down: aimAt,
    move: aimAt,
    up: (p) => {
      aim = null
      hover = null
      last = p
      if (placing(p)) return place(p)
      const s = snapAt(p)
      if (s === null) {
        note = picks.length === 0 ? 'Nothing to dimension there: lift the pen on a corner, a hole, an edge or a circle.' : null
        return
      }
      if (picks.length > 0 && s.view !== picks[0]!.view) {
        note = 'Both ends of a dimension have to be in the same view.'
        return
      }
      if (picks.length > 0 && samePoint(picks[0]!, s)) return
      note = null
      picks = [...picks, s]
    },
    cancel: () => {
      aim = null
      hover = null
    },
    ghost: (): Ghost | null => {
      if (aim === null) return null
      if (placing(aim)) {
        const kind = kindAt(aim)
        const ends = picks.map(anchor)
        const from: Paper = [ends.reduce((s, e) => s + e[0], 0) / ends.length, ends.reduce((s, e) => s + e[1], 0) / ends.length]
        return { at: aim, from, label: kind === null ? 'Dimension' : DIM_KIND_LABEL[kind] }
      }
      if (hover === null) return { at: aim, label: 'Nothing here' }
      return { at: pickPoint(hover) ?? aim, label: hitName(hover) }
    },
    drag: () => null,
    marks: () => [...picks.map((h) => markOf(h, 'picked')), ...(hover === null ? [] : [markOf(hover, 'aim')])],
    hint: () => {
      if (note !== null) return note
      if (picks.length === 0) return null
      if (complete(picks)) return 'Lift the pen where the dimension’s text goes.'
      if (picks[0]!.kind === 'line') return 'Lift where the length goes, or pick another edge or a corner.'
      return 'Now a second corner, a hole centre or an edge.'
    },
    options: (): ToolOptions | null => {
      if (picks.length === 0) return null
      const fit = kindsFor(picks, last ?? [0, 0])
      const items = fit !== null && fit.kinds.length > 1 ? fit.kinds.map((k) => ({ id: k, label: DIM_KIND_LABEL[k] })) : []
      return {
        label: 'Measure',
        items,
        current: last === null ? null : kindAt(last),
        pick: (id) => {
          if (fit?.kinds.includes(id as DimKind)) chosen = id as DimKind
        },
        clear: () => {
          reset()
          note = null
        },
      }
    },
  }
}

export const dimensionTool: DrawingToolDef = {
  id: 'dimension',
  label: 'Dimension',
  icon: 'dimension',
  hint: () => 'Dimension: lift the pen on a corner, a hole, an edge or a circle, then on a second one, then where the text goes.',
  pen,
}
