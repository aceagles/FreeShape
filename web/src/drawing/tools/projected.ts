import type { DrawingToolDef, Ghost, Paper, PenTool, ToolSession } from './types'

const round = (v: number): number => Math.round(v * 100) / 100

/** The add_projected_view edit: a view projected from `parent`, on the side of `point`. */
export const projectedViewEdit = (parent: string, point: Paper): Record<string, unknown> => ({ op: 'add_projected_view', parent, point: [round(point[0]), round(point[1])] })

/**
 * What a view at `point` would be, as the engine decides it (DrawingDoc.add_projected in freeshape/drawing.py): off a
 * corner of the parent's box it is an isometric view, else it is the view to that side. Null at the parent's centre.
 */
export function projectedSide(box: readonly [number, number, number, number], point: Paper): string | null {
  const dx = point[0] - (box[0] + box[2]) / 2
  const dy = point[1] - (box[1] + box[3]) / 2
  if (Math.hypot(dx, dy) < 1e-6) return null
  const [ax, ay] = [Math.abs(dx), Math.abs(dy)]
  if (Math.min(ax, ay) > 0.5 * Math.max(ax, ay)) return 'Isometric view'
  return ax > ay ? (dx > 0 ? 'View to the right' : 'View to the left') : dy > 0 ? 'View above' : 'View below'
}

const inside = (box: readonly [number, number, number, number], p: Paper): boolean => p[0] >= box[0] && p[0] <= box[2] && p[1] >= box[1] && p[1] <= box[3]

/**
 * Projected view: the selected view is the parent (lifting the pen on a view makes it the parent); lifting on the sheet
 * beside the parent places the new view there, and the side the pen is on gives its direction. The tool stays on for
 * more views.
 */
function pen(session: ToolSession): PenTool {
  let at: Paper | null = null
  const parentBox = () => {
    const sel = session.selected()
    return sel !== null && session.outputs()?.views.some((v) => v.id === sel) ? { id: sel, box: session.boxOf(sel) } : null
  }
  return {
    down: (p) => (at = p),
    move: (p) => (at = p),
    up: (p) => {
      at = null
      const parent = parentBox()
      const over = session.viewAt(p)
      if (parent === null || parent.box === null || (over !== null && over !== parent.id)) {
        // no parent yet, or another view under the pen: that view is the parent
        session.select(over)
        return
      }
      if (inside(parent.box, p) || projectedSide(parent.box, p) === null) return
      session.send(projectedViewEdit(parent.id, p)).catch(() => undefined)
    },
    cancel: () => (at = null),
    ghost: (): Ghost | null => {
      const parent = parentBox()
      if (at === null || parent === null || parent.box === null) return null
      const over = session.viewAt(at)
      if (over !== null) return over === parent.id ? null : { at, label: `Parent ${over}` }
      const side = projectedSide(parent.box, at)
      if (side === null || inside(parent.box, at)) return null
      return { at, from: [(parent.box[0] + parent.box[2]) / 2, (parent.box[1] + parent.box[3]) / 2], label: side }
    },
    drag: () => null,
  }
}

export const projectedTool: DrawingToolDef = {
  id: 'projected',
  label: 'Projected',
  icon: 'projected_view',
  hint: (s) => (s.selectedView ? `Projected view from ${s.selected}: lift the pen where the new view goes. Off a corner gives an isometric view.` : 'Projected view: lift the pen on the view to project from.'),
  pen,
}
