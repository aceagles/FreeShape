import { useState } from 'react'
import { Icon, paths } from '../shell/icons'
import '../dialog/dialog.css'
import './insert.css'

/** A choice that opens a list under it, as the feature dialog's choice rows do. */
export function StandardChoice({
  name,
  label,
  value,
  options,
  onPick,
}: {
  name: string
  label: string
  value: string
  options: ReadonlyArray<readonly [string, string]>
  onPick: (v: string) => void
}) {
  const [open, setOpen] = useState(false)
  const shown = options.find(([v]) => v === value)?.[1] ?? value
  return (
    <div className="dlg-row" data-std-row={name}>
      <div className="dlg-label">{label}</div>
      <button
        type="button"
        className="dlg-field dlg-field-choice"
        aria-haspopup="listbox"
        aria-expanded={open}
        aria-label={`${label}, ${shown}`}
        data-std-field={name}
        onClick={() => setOpen(!open)}
      >
        <span>{shown}</span>
        <Icon d={open ? paths.chevronDown : paths.chevronRight} px={20} stroke="var(--c-muted)" />
      </button>
      {open && (
        <div className="dlg-list std-options" role="radiogroup" aria-label={label}>
          {options.map(([v, text]) => (
            <button
              key={v}
              type="button"
              role="radio"
              aria-checked={v === value}
              className="dlg-list-item"
              data-std-option={v}
              onClick={() => {
                setOpen(false)
                if (v !== value) onPick(v)
              }}
            >
              <span>{text}</span>
              {v === value && <Icon d={paths.check} px={20} sw={2.2} />}
            </button>
          ))}
        </div>
      )}
    </div>
  )
}
