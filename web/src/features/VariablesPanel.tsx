import { typeVariableIntoPad } from '../pad/padSink'
import { formatNumber } from '../pad/editor'
import type { StudioOutputs } from '../wire'
import './features.css'

/** A variable's name as the pad types it: the outputs key, with the "#" the engine may carry taken off. */
const bare = (key: string): string => key.replace(/^#/, '')

/**
 * The defined variables of the Part Studio at the rollback bar: each name with its value, in the outputs' order. While a
 * number field is being edited on the pad, a tap on a name types `#name` into it.
 */
export function VariablesPanel({ outputs }: { outputs: StudioOutputs | null }) {
  const entries = outputs === null ? [] : Object.entries(outputs.variables)
  return (
    <section className="variables-panel" data-testid="variables-panel" aria-label="Defined variables">
      <div className="panel-header">
        <div className="panel-title">Variables</div>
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
