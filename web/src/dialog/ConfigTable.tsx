import { useRef, useState } from 'react'
import { NumberPad, PadField } from '../pad/NumberPad'
import { usePadEditor } from '../pad/usePadEditor'
import { Modal, ModalButtons } from '../shell/Modal'
import type { ConfigRow, FeatureEntry } from '../wire'
import { draftOf, draftProblem, freshConfigName, setConfigsEdit } from './configTable'
import type { ConfigDraft } from './configTable'
import './configTable.css'

/** The features a configuration can suppress: every one but the Variables themselves. */
const suppressible = (features: readonly FeatureEntry[]): FeatureEntry[] => features.filter((f) => f.type !== 'variable' && f.type !== 'variable_studio_ref')

interface Props {
  /** The configuration table as stored (outputs.configs) and the active row. */
  configs: readonly ConfigRow[]
  active: number
  /** The Part Studio's features, for the suppress ticks. */
  features: readonly FeatureEntry[]
  /** The variable names the Part Studio defines, without "#": what a column can be. */
  variables: readonly string[]
  /** Accept: the one `set_configs` edit for the table. */
  onAccept: (edit: Record<string, unknown>) => void
  /** Cancel, Escape, a tap outside: nothing is sent. */
  onCancel: () => void
}

/** The Configurations dialog: a row per configuration, a column per variable (expressions on the pad) and a suppress tick per feature. */
export function ConfigTable({ configs, active, features, variables, onAccept, onCancel }: Props) {
  const [draft, setDraft] = useState<ConfigDraft>(() => draftOf(configs, active))
  const [cell, setCell] = useState<{ row: number; column: string } | null>(null)
  const padOpen = useRef(false)
  padOpen.current = cell !== null
  const shown = suppressible(features)
  const problem = draftProblem(draft)
  const unused = variables.filter((v) => !draft.columns.includes(v))

  const changeRow = (i: number, change: (r: ConfigDraft['rows'][number]) => ConfigDraft['rows'][number]) =>
    setDraft((d) => ({ ...d, rows: d.rows.map((r, k) => (k === i ? change(r) : r)) }))
  const retarget = (index: number, to: string) =>
    setDraft((d) => {
      const from = d.columns[index]!
      return {
        ...d,
        columns: d.columns.map((c, k) => (k === index ? to : c)),
        rows: d.rows.map((r) => {
          const { [from]: moved, ...rest } = r.vars
          return moved === undefined ? r : { ...r, vars: { ...rest, [to]: moved } }
        }),
      }
    })

  return (
    <Modal title="Configurations" className="config-table-modal" onClose={() => !padOpen.current && onCancel()}>
      <div className="config-table" data-testid="config-table">
        <div className="config-table-bar">
          <button type="button" className="config-table-button" data-testid="config-add-row" onClick={() => setDraft((d) => ({ ...d, rows: [...d.rows, { name: freshConfigName(d.rows), vars: {}, suppress: [] }] }))}>
            Add row
          </button>
          <button type="button" className="config-table-button" data-testid="config-add-column" disabled={unused.length === 0} title={unused.length === 0 ? 'Every variable already has a column' : undefined} onClick={() => setDraft((d) => ({ ...d, columns: [...d.columns, unused[0]!] }))}>
            Add column
          </button>
        </div>
        <div className="config-table-scroll">
          <table>
            <thead>
              <tr>
                <th scope="col">Active</th>
                <th scope="col">Name</th>
                {draft.columns.map((c, ci) => (
                  <th scope="col" key={`v${ci}`} className="config-table-variable">
                    <select
                      className="config-table-select"
                      data-testid={`config-column-${ci}`}
                      aria-label={`Variable of column ${ci + 1}`}
                      value={c}
                      onChange={(e) => retarget(ci, e.currentTarget.value)}
                    >
                      {[c, ...unused.filter((v) => v !== c)].map((v) => (
                        <option key={v} value={v}>
                          {v}
                        </option>
                      ))}
                    </select>
                    <button
                      type="button"
                      className="config-table-button config-table-drop"
                      aria-label={`Remove column ${c}`}
                      onClick={() => {
                        setCell(null)
                        setDraft((d) => ({ ...d, columns: d.columns.filter((_, k) => k !== ci), rows: d.rows.map((r) => ({ ...r, vars: Object.fromEntries(Object.entries(r.vars).filter(([k]) => k !== c)) })) }))
                      }}
                    >
                      ×
                    </button>
                  </th>
                ))}
                {shown.map((f) => (
                  <th scope="col" key={f.id} className="config-table-feature" title={`Suppress ${f.name}`}>
                    <span>{f.name}</span>
                  </th>
                ))}
                <th scope="col">
                  <span className="config-table-sr">Row actions</span>
                </th>
              </tr>
            </thead>
            <tbody>
              {draft.rows.map((r, i) => (
                <tr key={i} data-testid="config-row" data-active={draft.active === i ? '' : undefined}>
                  <td>
                    <input type="radio" name="config-active" aria-label={`Make ${r.name || `row ${i + 1}`} the active configuration`} checked={draft.active === i} onChange={() => setDraft((d) => ({ ...d, active: i }))} />
                  </td>
                  <td>
                    <input
                      type="text"
                      className="config-table-name"
                      data-testid={`config-name-${i}`}
                      aria-label={`Name of row ${i + 1}`}
                      value={r.name}
                      autoComplete="off"
                      autoCapitalize="off"
                      spellCheck={false}
                      onChange={(e) => {
                        const name = e.currentTarget.value
                        changeRow(i, (x) => ({ ...x, name }))
                      }}
                    />
                  </td>
                  {draft.columns.map((c) => (
                    <td key={c} className="config-table-expression">
                      <button
                        type="button"
                        className="config-table-cell"
                        data-testid={`config-cell-${i}-${c}`}
                        data-editing={cell?.row === i && cell.column === c ? '' : undefined}
                        aria-label={`${c} in ${r.name || `row ${i + 1}`}`}
                        onClick={() => setCell({ row: i, column: c })}
                      >
                        {r.vars[c] ?? ' '}
                      </button>
                    </td>
                  ))}
                  {shown.map((f) => (
                    <td key={f.id} className="config-table-tick">
                      <input
                        type="checkbox"
                        data-testid={`config-suppress-${i}-${f.id}`}
                        aria-label={`Suppress ${f.name} in ${r.name || `row ${i + 1}`}`}
                        checked={r.suppress.includes(f.id)}
                        onChange={(e) => {
                          const on = e.currentTarget.checked
                          changeRow(i, (x) => ({ ...x, suppress: on ? [...x.suppress, f.id] : x.suppress.filter((s) => s !== f.id) }))
                        }}
                      />
                    </td>
                  ))}
                  <td>
                    <button
                      type="button"
                      className="config-table-button"
                      aria-label={`Remove row ${r.name || i + 1}`}
                      onClick={() => {
                        setCell(null)
                        setDraft((d) => ({ ...d, rows: d.rows.filter((_, k) => k !== i), active: d.active === i ? 0 : d.active > i ? d.active - 1 : d.active }))
                      }}
                    >
                      Remove
                    </button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
          {draft.rows.length === 0 && <p className="config-table-empty">No configurations yet. Add a row.</p>}
        </div>
        {cell !== null && draft.rows[cell.row] !== undefined && (
          <CellPad
            key={`${cell.row}:${cell.column}`}
            label={`${cell.column} in ${draft.rows[cell.row]!.name || `row ${cell.row + 1}`}`}
            value={draft.rows[cell.row]!.vars[cell.column] ?? ''}
            variables={variables.filter((v) => v !== cell.column)}
            onCommit={(text) => {
              const at = cell
              setCell(null)
              changeRow(at.row, (x) => ({ ...x, vars: { ...x.vars, [at.column]: text.trim() } }))
            }}
            onCancel={() => setCell(null)}
          />
        )}
        {problem !== null && (
          <p className="config-table-problem" role="alert" data-testid="config-problem">
            {problem}
          </p>
        )}
      </div>
      <ModalButtons
        buttons={[
          { label: 'Cancel', onClick: onCancel },
          { label: 'Accept', kind: 'primary', disabled: problem !== null, onClick: () => onAccept(setConfigsEdit(draft)) },
        ]}
      />
    </Modal>
  )
}

/** The pad on one cell's expression, under the table. */
function CellPad({ label, value, variables, onCommit, onCancel }: { label: string; value: string; variables: readonly string[]; onCommit: (t: string) => void; onCancel: () => void }) {
  const editor = usePadEditor({ value, variables, onCommit, onCancel })
  return (
    <div className="config-table-pad" data-testid="config-pad">
      <PadField editor={editor} label={`Expression of ${label}`} />
      <NumberPad editor={editor} />
    </div>
  )
}
