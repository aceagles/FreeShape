import type { DrawingToolDef, Ghost, Paper, PenTool, ToolSession } from './types'

/** The orientations a base view can start from: the engine's DIRECTIONS (freeshape/drawing.py), as direction from the part towards the viewer and up. */
export const BASE_ORIENTATIONS = [
  { id: 'front', label: 'Front', direction: [0, -1, 0], up: [0, 0, 1] },
  { id: 'back', label: 'Back', direction: [0, 1, 0], up: [0, 0, 1] },
  { id: 'top', label: 'Top', direction: [0, 0, 1], up: [0, 1, 0] },
  { id: 'bottom', label: 'Bottom', direction: [0, 0, -1], up: [0, -1, 0] },
  { id: 'right', label: 'Right', direction: [1, 0, 0], up: [0, 0, 1] },
  { id: 'left', label: 'Left', direction: [-1, 0, 0], up: [0, 0, 1] },
  { id: 'isometric', label: 'Isometric', direction: [1, -1, 1], up: [0, 0, 1] },
] as const

const round = (v: number): number => Math.round(v * 100) / 100

/** The add_base_view edit for orientation `choice` with the view's centre at `centre`; null for a choice that is not one. */
export function baseViewEdit(choice: string | null, centre: Paper): Record<string, unknown> | null {
  const o = BASE_ORIENTATIONS.find((x) => x.id === choice)
  if (!o) return null
  return { op: 'add_base_view', direction: [...o.direction], up: [...o.up], centre: [round(centre[0]), round(centre[1])] }
}

/** Base view: the pen aims a mark where the view's centre will be, and places the view when it lifts on the sheet. */
function pen(session: ToolSession, choice: string | null): PenTool {
  const label = BASE_ORIENTATIONS.find((x) => x.id === choice)?.label ?? 'Base'
  let at: Paper | null = null
  const onSheet = (p: Paper): boolean => {
    const paper = session.outputs()?.paper
    return paper !== undefined && p[0] >= 0 && p[1] >= 0 && p[0] <= paper[0] && p[1] <= paper[1]
  }
  return {
    down: (p) => (at = p),
    move: (p) => (at = p),
    up: (p) => {
      at = null
      const edit = baseViewEdit(choice, p)
      if (edit === null || !onSheet(p)) return
      session.send(edit).then(session.done, () => undefined)
    },
    cancel: () => (at = null),
    ghost: (): Ghost | null => (at === null ? null : { at, label: `${label} view` }),
    drag: () => null,
  }
}

export const baseTool: DrawingToolDef = {
  id: 'base',
  label: 'Base view',
  icon: 'base_view',
  choices: BASE_ORIENTATIONS.map(({ id, label }) => ({ id, label })),
  hint: (s) => `Base view${s.choice ? ` (${BASE_ORIENTATIONS.find((x) => x.id === s.choice)?.label})` : ''}: press the pen on the sheet where the view goes and lift to place it.`,
  pen,
}
