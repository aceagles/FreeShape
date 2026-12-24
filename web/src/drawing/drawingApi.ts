import { addTab, deleteTab, postEdit } from '../net/api'
import type { TabInfo } from '../net/connection'

/** The sheet sizes the engine knows (SHEETS in freeshape/drawing.py), in the order the dialog lists them. */
export const SHEET_SIZES = ['A4', 'A3', 'A2', 'A1', 'A0'] as const
export type SheetSize = (typeof SHEET_SIZES)[number]
export type Orientation = 'landscape' | 'portrait'

/** What the new-drawing dialog asks for. `part` null draws the whole Part Studio. */
export interface NewDrawingRequest {
  studio: { tab: string; name: string }
  part: string | null
  size: SheetSize
  orientation: Orientation
  layout: boolean
}

/** The drawing source dict of a Part Studio tab of this Document (`set_source` in freeshape/engine/contract.py). */
export function drawingSource(req: Pick<NewDrawingRequest, 'studio' | 'part'>): Record<string, unknown> {
  return { kind: 'studio', tab: req.studio.tab, part: req.part ?? '*', studio_name: req.studio.name }
}

/** The edits that set a new Drawing tab up, in order: its source, its sheet and, when asked, the standard views. */
export function drawingEdits(req: NewDrawingRequest): Record<string, unknown>[] {
  const edits: Record<string, unknown>[] = [
    { op: 'set_source', source: drawingSource(req) },
    { op: 'set_sheet', size: req.size, orientation: req.orientation },
  ]
  if (req.layout) edits.push({ op: 'auto_layout' })
  return edits
}

/** Add a Drawing tab and set it up as `req` says. A failed edit takes the new tab out again and throws. */
export async function createDrawing(documentId: string, client: string, req: NewDrawingRequest): Promise<{ tab: TabInfo; tabs: TabInfo[] }> {
  const made = await addTab(documentId, 'drawing')
  try {
    for (const edit of drawingEdits(req)) await postEdit(documentId, made.tab.id, edit, client, null)
  } catch (e) {
    await deleteTab(documentId, made.tab.id).catch(() => undefined)
    throw e
  }
  return made
}
