import { useState } from 'react'
import type { ConnectionStore } from '../net/connection'
import { useConnection } from '../net/react'
import { NumberPad, PadField } from '../pad/NumberPad'
import { usePadEditor } from '../pad/usePadEditor'
import { ConfirmDialog } from '../shell/Modal'
import type { VariablesOutputs } from '../wire'
import { newRowEdit, removeRowEdit, setRowEdit } from './studioEdits'
import './variables.css'

/** A number as the table shows it: no trailing zeros, no float noise. */
const show = (v: number): string => String(Number.parseFloat(v.toPrecision(12)))

/** Variable Studio has no undo or redo (VARIABLES_OPS), so the toolbar says so instead of offering a button that does nothing. */
const NO_UNDO = 'Variable Studio edits cannot be undone or redone. Delete or change a row to take an edit back.'

interface Props {
  outputs: VariablesOutputs | null
  store: ConnectionStore
  tab: string | null
}

/** The rows of a Variable Studio: name (a text field), expression (on the pad), value, error; add, rename, edit and delete. */
export function StudioTable({ outputs, store, tab }: Props) {
  const { readOnly } = useConnection(store)
  const rows = outputs?.rows ?? []
  const [padRow, setPadRow] = useState<number | null>(null)
  const [deleting, setDeleting] = useState<number | null>(null)
  const [failure, setFailure] = useState<string | null>(null)

  const send = (edit: Record<string, unknown>): Promise<void> => {
    if (tab === null) return Promise.resolve()
    setFailure(null)
    return store.edit(tab, edit).then(
      () => undefined,
      (e: unknown) => setFailure(e instanceof Error ? e.message : 'The edit was refused.'),
    )
  }

  return (
    <div className="variables" data-testid="variables-table">
      <div className="variables-bar" role="toolbar" aria-label="Variable Studio" title={NO_UNDO}>
        <button type="button" className="variables-button" disabled={readOnly} onClick={() => void send(newRowEdit(rows))}>
          Add row
        </button>
        <span className="variables-note" data-testid="variables-no-undo">
          No undo here
        </span>
      </div>
      {failure !== null && (
        <div className="variables-failure" role="alert" data-testid="variables-failure">
          {failure}
        </div>
      )}
      <div className="variables-scroll">
        <table>
          <thead>
            <tr>
              <th scope="col">Name</th>
              <th scope="col">Expression</th>
              <th scope="col">Value</th>
              <th scope="col">Error</th>
              <th scope="col">
                <span className="variables-sr">Row actions</span>
              </th>
            </tr>
          </thead>
          <tbody>
            {rows.map((r, i) => {
              const value = outputs?.variables[r.name]
              const error = outputs?.errors[String(i)]
              return (
                <tr key={i} data-testid="variables-row" data-error={error !== undefined ? '' : undefined} data-editing={padRow === i ? '' : undefined}>
                  <td>
                    <input
                      key={`${i}:${r.name}`}
                      type="text"
                      className="variables-name"
                      aria-label={`Name of row ${i + 1}`}
                      defaultValue={r.name}
                      disabled={readOnly}
                      autoComplete="off"
                      autoCapitalize="off"
                      spellCheck={false}
                      onKeyDown={(e) => {
                        if (e.key === 'Enter') e.currentTarget.blur()
                        else if (e.key === 'Escape') {
                          e.currentTarget.value = r.name
                          e.currentTarget.blur()
                        }
                      }}
                      onBlur={(e) => {
                        const name = e.currentTarget.value.trim()
                        if (name !== r.name) void send(setRowEdit(i, { name }))
                      }}
                    />
                  </td>
                  <td className="variables-expression">
                    <button type="button" className="variables-cell" aria-label={`Expression of row ${i + 1}`} disabled={readOnly} onClick={() => setPadRow(i)}>
                      {r.expression === '' ? ' ' : r.expression}
                    </button>
                  </td>
                  <td className="variables-value" data-testid="variables-value">
                    {value === undefined ? '' : show(value)}
                  </td>
                  <td className="variables-error" data-testid="variables-error">
                    {error ?? ''}
                  </td>
                  <td className="variables-actions">
                    <button type="button" className="variables-button" aria-label={`Add row after row ${i + 1}`} disabled={readOnly} onClick={() => void send(newRowEdit(rows, i))}>
                      + Below
                    </button>
                    <button type="button" className="variables-button variables-delete" aria-label={`Delete row ${i + 1}`} disabled={readOnly} onClick={() => setDeleting(i)}>
                      Delete
                    </button>
                  </td>
                </tr>
              )
            })}
          </tbody>
        </table>
      </div>
      {padRow !== null && rows[padRow] !== undefined && (
        <ExpressionPad
          key={padRow}
          name={rows[padRow]!.name}
          value={rows[padRow]!.expression}
          // the rows before this one are the ones its expression can name
          variables={rows.slice(0, padRow).map((r) => r.name).filter((n) => n !== '')}
          onCommit={(text) => {
            setPadRow(null)
            if (text.trim() !== rows[padRow]!.expression.trim()) void send(setRowEdit(padRow, { expression: text.trim() }))
          }}
          onCancel={() => setPadRow(null)}
        />
      )}
      {deleting !== null && rows[deleting] !== undefined && (
        <ConfirmDialog
          title="Delete row"
          message={`Delete row ${deleting + 1}${rows[deleting]!.name ? `, ${rows[deleting]!.name}` : ''}? This cannot be undone.`}
          confirm={{ label: 'Delete', danger: true }}
          onCancel={() => setDeleting(null)}
          onConfirm={() => {
            const at = deleting
            setDeleting(null)
            setPadRow(null)
            void send(removeRowEdit(at))
          }}
        />
      )}
    </div>
  )
}

/** The pad on one row's expression: the field above, the keys below, over the foot of the table. */
function ExpressionPad({ name, value, variables, onCommit, onCancel }: { name: string; value: string; variables: readonly string[]; onCommit: (t: string) => void; onCancel: () => void }) {
  const editor = usePadEditor({ value, variables, onCommit, onCancel })
  return (
    <div className="variables-pad" data-testid="variables-pad">
      <PadField editor={editor} label={name === '' ? 'Expression' : `Expression of ${name}`} />
      <NumberPad editor={editor} />
    </div>
  )
}
