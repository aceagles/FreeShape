/*
 * The edits of a Variable Studio, as the POST .../edit body: one per op of freeshape/engine/contract.py VARIABLES_OPS.
 * The engine's field names are `op`, `index`, `name`, `expression`; `index` of add_row is optional (absent = at the end).
 */

export interface StudioRow {
  name: string
  expression: string
}

/** Add a row at `index` (absent: at the end). */
export function addRowEdit(name: string, expression: string, index?: number): Record<string, unknown> {
  return index === undefined ? { op: 'add_row', name, expression } : { op: 'add_row', name, expression, index }
}

/** Change a row's name and / or expression; a field left out stays as it is. */
export function setRowEdit(index: number, change: { name?: string; expression?: string }): Record<string, unknown> {
  return { op: 'set_row', index, ...(change.name === undefined ? {} : { name: change.name }), ...(change.expression === undefined ? {} : { expression: change.expression }) }
}

export function removeRowEdit(index: number): Record<string, unknown> {
  return { op: 'remove_row', index }
}

/** A name no row has yet: v1, v2, ... */
export function freshName(rows: readonly StudioRow[]): string {
  const taken = new Set(rows.map((r) => r.name))
  let n = 1
  while (taken.has(`v${n}`)) n++
  return `v${n}`
}

/** The edit that adds a row after row `after` (absent: at the end), named and valued so it is a well formed row at once. */
export function newRowEdit(rows: readonly StudioRow[], after?: number): Record<string, unknown> {
  return addRowEdit(freshName(rows), '0', after === undefined ? undefined : after + 1)
}
