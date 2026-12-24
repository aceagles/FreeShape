import { centreLines, snapToCentre } from './centreSnap'
import type { CentreLine } from './centreSnap'
import type { DrawingToolDef, Ghost, Paper, PenTool, ToolSession } from './types'

const round = (v: number): number => Math.round(v * 100) / 100
const r2 = (p: Paper): [number, number] => [round(p[0]), round(p[1])]

/** A detail circle smaller than this (mm radius on the paper) is not one. */
export const DETAIL_MIN = 1
/** The enlargement the engine gives a detail view when none is said (add_detail_view). */
export const DETAIL_FACTOR = 2
/** How near (screen px) the pen must be to a crossing of centre lines to snap to it. */
const SNAP_PX = 14

/** The add_detail_view edit: the circle (`centre`, `radius`, paper mm) of `parent` enlarged by `factor`, placed at `place`. */
export const detailViewEdit = (parent: string, centre: Paper, radius: number, place: Paper, factor: number): Record<string, unknown> => ({
  op: 'add_detail_view',
  parent,
  centre: r2(centre),
  radius: round(radius),
  place: r2(place),
  factor,
})

/** The factor the pad's text names: a number above 0, or the words to refuse it with. */
export function parseFactor(text: string): { factor: number } | { refusal: string } {
  const n = Number(text.trim().replace(/^[x×]\s*/i, ''))
  return Number.isFinite(n) && n > 0 ? { factor: n } : { refusal: 'The factor is a number above 0, such as 2.' }
}

const factorText = (f: number): string => `${Number.isInteger(f) ? f : round(f)}x`

/**
 * Detail view: the selected view is the parent (lifting the pen on a view makes it the parent). Pressing the pen puts the
 * circle's centre (pulled onto a crossing of centre lines when near one), dragging sets its radius, and lifting commits it
 * and opens the factor on the pad; lifting again on the sheet places the enlarged view.
 */
function pen(session: ToolSession): PenTool {
  let parent: string | null = null
  let lines: CentreLine[] = []
  let drag: { c: Paper; r: number; on: string | null } | null = null
  let circle: { c: Paper; r: number } | null = null
  let factor = DETAIL_FACTOR
  let at: Paper | null = null
  const reset = () => {
    circle = null
    drag = null
    session.closeNumber()
    session.hint(null)
  }
  const current = (): string | null => {
    const sel = session.selected()
    const view = sel !== null && session.outputs()?.views.some((v) => v.id === sel) ? sel : null
    if (view !== parent) {
      parent = view
      lines = view === null ? [] : centreLines(session.outputs(), view)
      reset()
    }
    return view
  }
  const placed = (view: string, p: Paper) => {
    const c = circle
    const paper = session.outputs()?.paper
    if (c === null || paper === undefined || p[0] < 0 || p[1] < 0 || p[0] > paper[0] || p[1] > paper[1]) return
    session.send(detailViewEdit(view, c.c, c.r, p, factor)).then(
      () => {
        reset()
        session.done()
      },
      () => undefined,
    )
  }
  return {
    down: (p) => {
      at = p
      const view = current()
      if (view === null || circle !== null || session.viewAt(p) !== view) return
      const s = snapToCentre(lines, p, session.near(SNAP_PX), true)
      drag = { c: s.at, r: 0, on: s.on }
    },
    move: (p) => {
      at = p
      if (drag) drag.r = Math.hypot(p[0] - drag.c[0], p[1] - drag.c[1])
    },
    up: (p) => {
      at = null
      const view = current()
      const d = drag
      drag = null
      if (view === null) {
        session.select(session.viewAt(p))
        return
      }
      if (circle !== null) {
        placed(view, p)
        return
      }
      if (d === null) {
        // a lift that began off the parent: another view under the pen becomes the parent
        const over = session.viewAt(p)
        if (over !== null && over !== view) session.select(over)
        return
      }
      const r = Math.hypot(p[0] - d.c[0], p[1] - d.c[1])
      if (r < DETAIL_MIN) return
      circle = { c: d.c, r }
      session.hint(`Detail of ${view} at ${factorText(factor)}: lift the pen where the detail goes. The pad sets the factor.`)
      session.askNumber({
        title: 'Detail',
        label: 'Factor',
        value: String(factor),
        commit: (text) => {
          const f = parseFactor(text)
          if ('refusal' in f) return f.refusal
          factor = f.factor
          session.hint(`Detail of ${view} at ${factorText(factor)}: lift the pen where the detail goes.`)
          return null
        },
      })
    },
    cancel: () => {
      at = null
      drag = null
    },
    ghost: (): Ghost | null => {
      const view = current()
      if (view === null) return null
      if (drag !== null && at !== null) return { at, from: drag.c, label: `Radius ${round(drag.r)} mm`, circles: [{ c: drag.c, r: drag.r }] }
      if (circle !== null) {
        const c = { c: circle.c, r: circle.r }
        return { at: at ?? circle.c, from: at === null ? undefined : circle.c, label: at === null ? '' : `Detail ${factorText(factor)} here`, circles: [c] }
      }
      if (at === null) return null
      const over = session.viewAt(at)
      if (over !== null && over !== view) return { at, label: `Parent ${over}` }
      const s = snapToCentre(lines, at, session.near(SNAP_PX), true)
      return { at: s.at, label: s.on === null ? 'Detail centre' : 'Detail centre on crossing' }
    },
    drag: () => null,
  }
}

export const detailTool: DrawingToolDef = {
  id: 'detail',
  label: 'Detail',
  icon: 'detail_view',
  hint: (s) => (s.selectedView ? `Detail of ${s.selected}: press the pen on the centre, drag out the radius and lift.` : 'Detail: lift the pen on the view to enlarge.'),
  pen,
}
