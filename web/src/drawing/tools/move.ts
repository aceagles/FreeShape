import type { DrawingToolDef, Paper, PenTool, ToolSession } from './types'

const round = (v: number): number => Math.round(v * 100) / 100

/** A drag shorter than this (mm on the paper) moves nothing. */
export const MOVE_MIN = 0.5

/** The move_view edit: the view slides by `delta` (the engine keeps a projected view on its line and brings the views projected from it). */
export const moveViewEdit = (view: string, delta: Paper): Record<string, unknown> => ({ op: 'move_view', view, delta: [round(delta[0]), round(delta[1])] })

/** Move: the pen presses on a view (which it selects) and drags it; lifting places it. A finger moves the selected view by its Drag handle. */
function pen(session: ToolSession): PenTool {
  let grab: { owner: string; from: Paper; delta: Paper } | null = null
  return {
    down: (p) => {
      const view = session.viewAt(p)
      if (view === null) return
      session.select(view)
      grab = { owner: view, from: p, delta: [0, 0] }
    },
    move: (p) => {
      if (grab) grab.delta = [p[0] - grab.from[0], p[1] - grab.from[1]]
    },
    up: (p) => {
      const g = grab
      grab = null
      if (g === null) return
      const delta: Paper = [p[0] - g.from[0], p[1] - g.from[1]]
      if (Math.hypot(delta[0], delta[1]) < MOVE_MIN) return
      session.send(moveViewEdit(g.owner, delta)).catch(() => undefined)
    },
    cancel: () => (grab = null),
    ghost: () => null,
    drag: () => (grab === null ? null : { owner: grab.owner, delta: grab.delta }),
  }
}

export const moveTool: DrawingToolDef = {
  id: 'move',
  label: 'Move',
  icon: 'move',
  hint: (s) => (s.selectedView ? `Move ${s.selected}: drag it with the pen, or a finger on its handle.` : 'Move: press the pen on a view and drag it.'),
  pen,
}
