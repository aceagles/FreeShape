import type { DrawingToolDef } from './types'

/** The delete_items edit: the owners go, and a view takes its projected views and dimensions with it. */
export const deleteEdit = (ids: readonly string[]): Record<string, unknown> => ({ op: 'delete_items', ids: [...ids] })

/** Delete: an action on the selected view or annotation. */
export const deleteTool: DrawingToolDef = {
  id: 'delete',
  label: 'Delete',
  icon: 'delete',
  enabled: (s) => s.selected !== null,
  run: (session) => {
    const sel = session.selected()
    if (sel === null) return
    session.send(deleteEdit([sel])).then(() => session.select(null), () => undefined)
  },
}
