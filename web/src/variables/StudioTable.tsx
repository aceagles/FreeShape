import type { VariablesOutputs } from '../wire'
import './variables.css'

/** A number as the table shows it: no trailing zeros, no float noise. */
const show = (v: number): string => String(Number.parseFloat(v.toPrecision(12)))

/** The rows of a Variable Studio, read only: name, expression, value, error. */
export function StudioTable({ outputs }: { outputs: VariablesOutputs | null }) {
  const rows = outputs?.rows ?? []
  return (
    <div className="variables" data-testid="variables-table">
      <table>
        <thead>
          <tr>
            <th scope="col">Name</th>
            <th scope="col">Expression</th>
            <th scope="col">Value</th>
            <th scope="col">Error</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((r, i) => {
            const value = outputs?.variables[r.name]
            const error = outputs?.errors[String(i)]
            return (
              <tr key={i} data-testid="variables-row">
                <td>{r.name}</td>
                <td className="variables-expression">{r.expression}</td>
                <td className="variables-value">{value === undefined ? '' : show(value)}</td>
                <td className="variables-error">{error ?? ''}</td>
              </tr>
            )
          })}
        </tbody>
      </table>
    </div>
  )
}
