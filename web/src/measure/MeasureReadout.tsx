import type { Measure } from './measureApi'
import './measure.css'

/**
 * The measure readout (card F38): the measurement of the selection, at the bottom right of the view where the desktop
 * shows its own (freeshape/ui/mainwindow.py `_selection_changed`). A title and label / value rows, as the server made
 * them. The text can be selected and copied (`data-selectable-text`, which the surface guards leave alone). `pending`:
 * the selection moved on and the answer for it is on its way.
 */
export function MeasureReadout({ measure, pending = false }: { measure: Measure; pending?: boolean }) {
  return (
    <div className="measure-readout" data-testid="measure-readout" data-region="measure" data-selectable-text="" role="status" aria-label="Measurement" aria-busy={pending || undefined}>
      <div className="measure-title" data-testid="measure-title">
        {measure.title}
      </div>
      {measure.rows.length > 0 && (
        <dl className="measure-rows">
          {measure.rows.map(([label, value], i) => (
            <div className="measure-row" key={`${i}|${label}`} data-testid="measure-row">
              <dt>{label}</dt>
              <dd>{value}</dd>
            </div>
          ))}
        </dl>
      )}
    </div>
  )
}
