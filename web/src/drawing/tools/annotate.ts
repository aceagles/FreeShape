import type { DrawingToolDef, Ghost, Paper, PenTool, ToolSession } from './types'

const round = (v: number): number => Math.round(v * 100) / 100
const pt = (p: Paper): [number, number] => [round(p[0]), round(p[1])]

/** The add_note edit: `text` with its first line's top left at `pos`. */
export const noteEdit = (text: string, pos: Paper): Record<string, unknown> => ({ op: 'add_note', text, pos: pt(pos) })

/** The add_balloon edit: the balloon sits at `pos` and points at the part under paper point `at` in `view` (the engine finds the part). */
export const balloonEdit = (view: string, at: Paper, pos: Paper): Record<string, unknown> => ({ op: 'add_balloon', view, at: pt(at), pos: pt(pos) })

/** The add_bom edit: the parts list with its bottom right corner at `pos`. */
export const bomEdit = (pos: Paper): Record<string, unknown> => ({ op: 'add_bom', pos: pt(pos) })

const onSheet = (session: ToolSession, p: Paper): boolean => {
  const paper = session.outputs()?.paper
  return paper !== undefined && p[0] >= 0 && p[1] >= 0 && p[0] <= paper[0] && p[1] <= paper[1]
}

/** A pen tool that aims a mark and acts once, where the pen lifts on the sheet. */
function placeOnce(session: ToolSession, label: string, act: (p: Paper) => Promise<void>): PenTool {
  let at: Paper | null = null
  return {
    down: (p) => (at = p),
    move: (p) => (at = p),
    up: (p) => {
      at = null
      if (!onSheet(session, p)) return
      act(p).then(session.done, () => undefined)
    },
    cancel: () => (at = null),
    ghost: (): Ghost | null => (at === null ? null : { at, label }),
    drag: () => null,
  }
}

/** Note: lifting the pen on the sheet asks for the words (a dialog, never a field under the pen), then puts them there. */
function notePen(session: ToolSession): PenTool {
  return placeOnce(session, 'Note here', async (p) => {
    const text = await session.ask('Note', 'Text of the note')
    if (text === null) throw new Error('cancelled')
    await session.send(noteEdit(text, p))
  })
}

/** BOM: lifting the pen on the sheet puts the parts list there, its bottom right corner at the pen. */
function bomPen(session: ToolSession): PenTool {
  return placeOnce(session, 'Parts list corner', (p) => session.send(bomEdit(p)))
}

/**
 * Balloon: the first lift is on a part in a view (the view it is in is kept, and the point), the second is where the
 * balloon goes. The tool stays on for more balloons; a lift on no view the first time does nothing.
 */
function balloonPen(session: ToolSession): PenTool {
  let at: Paper | null = null
  let picked: { view: string; at: Paper } | null = null
  return {
    down: (p) => (at = p),
    move: (p) => (at = p),
    up: (p) => {
      at = null
      if (picked === null) {
        const view = session.viewAt(p)
        if (view !== null) picked = { view, at: p }
        return
      }
      const first = picked
      picked = null
      if (!onSheet(session, p)) return
      session.send(balloonEdit(first.view, first.at, p)).catch(() => undefined)
    },
    cancel: () => {
      at = null
      picked = null
    },
    ghost: (): Ghost | null => {
      if (at === null) return null
      return picked === null ? { at, label: 'Part' } : { at, from: picked.at, label: 'Balloon' }
    },
    drag: () => null,
  }
}

export const noteTool: DrawingToolDef = {
  id: 'note',
  label: 'Note',
  icon: 'note',
  hint: () => 'Note: lift the pen where the note goes, then type the words.',
  pen: notePen,
}

export const balloonTool: DrawingToolDef = {
  id: 'balloon',
  label: 'Balloon',
  icon: 'balloon',
  hint: () => 'Balloon: lift the pen on a part in a view, then where its balloon goes.',
  pen: balloonPen,
}

export const bomTool: DrawingToolDef = {
  id: 'bom',
  label: 'Parts list',
  icon: 'bom',
  hint: () => 'Parts list: lift the pen where its bottom right corner goes.',
  pen: bomPen,
}
