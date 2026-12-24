import type { ToolOptions } from './types'

/**
 * What a pen tool offers while it is on (card I4.8: a dimension's kind), over the hint at the foot of the sheet: a row of
 * segments when its picks fit more than one kind, the one a lift would make marked, and Start again to drop the picks.
 * Tapping a segment (a finger or the pen) fixes the kind for the next lift.
 */
export function ToolOptionsBar({ options, onChange }: { options: ToolOptions; onChange: () => void }) {
  return (
    <div className="sheet-options" data-testid="sheet-options">
      {options.items.length > 1 && (
        <div className="sheet-options-kinds" role="radiogroup" aria-label={options.label} data-testid="sheet-options-kinds">
          {options.items.map((it) => (
            <button
              key={it.id}
              type="button"
              role="radio"
              aria-checked={options.current === it.id}
              className="sheet-options-kind"
              data-kind={it.id}
              onClick={() => {
                options.pick(it.id)
                onChange()
              }}
            >
              {it.label}
            </button>
          ))}
        </div>
      )}
      <button
        type="button"
        className="sheet-options-clear"
        data-testid="sheet-options-clear"
        onClick={() => {
          options.clear()
          onChange()
        }}
      >
        Start again
      </button>
    </div>
  )
}
