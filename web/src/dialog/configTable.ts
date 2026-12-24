/*
 * The Configurations table's draft and the edit it sends: one `set_configs` op of freeshape/engine/contract.py,
 * `rows` ([{name, vars: {variable name: expression}, suppress: [feature id]}]) and `active` (the row's index).
 */
import type { ConfigRow } from '../wire'

export interface DraftRow {
  name: string
  /** Variable name -> expression, for the columns this row fills in. */
  vars: Record<string, string>
  /** Ids of the features this configuration suppresses. */
  suppress: string[]
}

export interface ConfigDraft {
  rows: DraftRow[]
  /** The variable columns, in order: each a variable name. */
  columns: string[]
  /** Index of the active row. */
  active: number
}

/** The draft the dialog opens with: the stored rows, one column for each variable any row sets. */
export function draftOf(configs: readonly ConfigRow[], active: number): ConfigDraft {
  const columns: string[] = []
  for (const r of configs) for (const v of Object.keys(r.vars)) if (!columns.includes(v)) columns.push(v)
  return {
    rows: configs.map((r) => ({ name: r.name, vars: { ...r.vars }, suppress: [...r.suppress] })),
    columns,
    active: configs.length === 0 ? 0 : Math.min(Math.max(active, 0), configs.length - 1),
  }
}

/** A name no row has yet: "Config 1", "Config 2", ... */
export function freshConfigName(rows: readonly DraftRow[]): string {
  const taken = new Set(rows.map((r) => r.name))
  let n = 1
  while (taken.has(`Config ${n}`)) n++
  return `Config ${n}`
}

/** The message that stops Accept, or null when the table can be sent. */
export function draftProblem(draft: ConfigDraft): string | null {
  const names = draft.rows.map((r) => r.name.trim())
  if (names.some((n) => n === '')) return 'Every configuration needs a name.'
  if (new Set(names).size !== names.length) return 'Two configurations have the same name.'
  return null
}

/** The `set_configs` edit for the draft: a column's blank cells send nothing, so that row keeps the variable's own value. */
export function setConfigsEdit(draft: ConfigDraft): Record<string, unknown> {
  const rows = draft.rows.map((r) => {
    const vars: Record<string, string> = {}
    for (const c of draft.columns) {
      const expr = (r.vars[c] ?? '').trim()
      if (expr !== '') vars[c] = expr
    }
    return { name: r.name.trim(), vars, suppress: [...r.suppress] }
  })
  return { op: 'set_configs', rows, active: rows.length === 0 ? 0 : Math.min(draft.active, rows.length - 1) }
}
