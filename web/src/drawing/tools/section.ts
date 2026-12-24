import { centreLines, snapToCentre } from './centreSnap'
import type { CentreLine } from './centreSnap'
import type { DrawingToolDef, Ghost, Paper, PenTool, ToolSession } from './types'

const round = (v: number): number => Math.round(v * 100) / 100
const r2 = (p: Paper): [number, number] => [round(p[0]), round(p[1])]

/** A cut line shorter than this (mm on the paper) is not one. */
export const CUT_MIN = 1

/** How near (screen px) the pen must be to a centre line to snap to it. */
const SNAP_PX = 14

/** The add_section_view edit: `parent` cut along the line a to b, the section placed at `place`. */
export const sectionViewEdit = (parent: string, a: Paper, b: Paper, place: Paper): Record<string, unknown> => ({ op: 'add_section_view', parent, a: r2(a), b: r2(b), place: r2(place) })

/**
 * Section view: the selected view is the parent (lifting the pen on a view makes it the parent). Lifting twice on it commits
 * the two ends of the cut line, each pulled onto a centre line (or a crossing of two) when near one; lifting a third time
 * on the sheet places the section, which is looked at from the side it is placed on.
 */
function pen(session: ToolSession): PenTool {
  let at: Paper | null = null
  let parent: string | null = null
  let cut: Paper[] = []
  let lines: CentreLine[] = []
  const reset = () => {
    cut = []
    session.hint(null)
  }
  /** The selected view, and the cut so far dropped when it is not the one it was made on. */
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
  const aim = (p: Paper) => (cut.length < 2 ? snapToCentre(lines, p, session.near(SNAP_PX)) : { at: p, on: null })
  const onSheet = (p: Paper): boolean => {
    const paper = session.outputs()?.paper
    return paper !== undefined && p[0] >= 0 && p[1] >= 0 && p[0] <= paper[0] && p[1] <= paper[1]
  }
  return {
    down: (p) => (at = p),
    move: (p) => (at = p),
    up: (p) => {
      at = null
      const view = current()
      const over = session.viewAt(p)
      if (view === null || (cut.length === 0 && over !== null && over !== view)) {
        // no parent yet, or another view under the pen before the cut is begun: that view is the parent
        session.select(over)
        return
      }
      if (cut.length < 2) {
        const q = aim(p).at
        if (cut.length === 1 && Math.hypot(q[0] - cut[0]![0], q[1] - cut[0]![1]) < CUT_MIN) return
        cut.push(q)
        session.hint(cut.length === 1 ? `Section of ${view}: lift the pen where the cut line ends.` : `Section of ${view}: lift the pen where the section goes. It is seen from that side.`)
        return
      }
      if (!onSheet(p)) return
      session.send(sectionViewEdit(view, cut[0]!, cut[1]!, p)).then(
        () => {
          reset()
          session.done()
        },
        () => undefined,
      )
    },
    cancel: () => (at = null),
    ghost: (): Ghost | null => {
      const view = current()
      if (view === null) return null
      const done = cut.length > 1 ? ([[cut[0]!, cut[1]!]] as const) : undefined
      if (at === null) return cut.length === 0 ? null : { at: cut[cut.length - 1]!, label: '', lines: done }
      const over = session.viewAt(at)
      if (cut.length === 0 && over !== null && over !== view) return { at, label: `Parent ${over}` }
      const s = aim(at)
      if (cut.length === 0) return { at: s.at, label: s.on === null ? 'Cut line start' : `Cut line start on ${s.on}` }
      if (cut.length === 1) return { at: s.at, from: cut[0], label: s.on === null ? 'Cut line end' : `Cut line end on ${s.on}` }
      return { at, from: [(cut[0]![0] + cut[1]![0]) / 2, (cut[0]![1] + cut[1]![1]) / 2], label: 'Section here', lines: done }
    },
    drag: () => null,
  }
}

export const sectionTool: DrawingToolDef = {
  id: 'section',
  label: 'Section',
  icon: 'section_view',
  hint: (s) => (s.selectedView ? `Section of ${s.selected}: lift the pen where the cut line starts. It snaps to centre lines.` : 'Section: lift the pen on the view to cut.'),
  pen,
}
