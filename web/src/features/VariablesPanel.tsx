import { useState } from 'react'
import { typeVariableIntoPad } from '../pad/padSink'
import { formatNumber } from '../pad/editor'
import type { StudioOutputs } from '../wire'
import './features.css'

/** A variable's name as the pad types it: the outputs key, with the "#" the engine may carry taken off. */
const bare = (key: string): string => key.replace(/^#/, '')

/**
 * The defined variables of the Part Studio at the rollback bar: each name with its value, in the outputs' order. While a
 * number field is being edited on the pad, a tap on a name types `#name` into it. A card floating at the foot left of the
 * view (no layout region changes size), collapsible to a "Variables" button; `lifted` raises it above a sketch's aim hint.
 */
export function VariablesPanel({ outputs, lifted = false }: { outputs: StudioOutputs | null; lifted?: boolean }) {
  const [open, setOpen] = useState(true)
  const entries = outputs === null ? [] : Object.entries(outputs.variables)
  if (!open) {
    return (
      <button type="button" className="variables-toggle" data-testid="variables-open" aria-label="Show defined names" data-lifted={lifted ? '' : undefined} onClick={() => setOpen(true)}>
        Variables
      </button>
    )
  }
  return (
    <section className="variables-panel" data-testid="variables-panel" data-lifted={lifted ? '' : undefined} aria-label="Defined variables">
      <div className="variables-header">
        <div className="panel-title">Variables</div>
        <button type="button" className="variables-collapse" data-testid="variables-collapse" aria-label="Hide the list of defined names" onClick={() => setOpen(false)}>
          ×
        </button>
      </div>
      <div className="panel-body">
        {entries.length === 0 ? (
          <p className="panel-empty">No variables yet</p>
        ) : (
          <ul className="variables-list">
            {entries.map(([key, value]) => (
              <li key={key}>
                <button type="button" className="panel-row variables-row" data-variable={bare(key)} onClick={() => typeVariableIntoPad(bare(key))}>
                  <span className="row-text">#{bare(key)}</span>
                  <span className="variables-value">{formatNumber(value)}</span>
                </button>
              </li>
            ))}
          </ul>
        )}
      </div>
    </section>
  )
}
