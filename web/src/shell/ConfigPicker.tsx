import { useState } from 'react'
import { Icon, paths } from './icons'
import { anchorOf, Popover } from './Popover'
import type { Anchor } from './Popover'

export interface ConfigPick {
  /** The Part Studio's configuration names, in order (outputs.configNames). */
  names: readonly string[]
  /** Index of the active one (outputs.activeConfig). */
  active: number
  disabled: boolean
  pick: (name: string) => void
}

/**
 * The active configuration of the Part Studio on screen. It shows only when the Part Studio has configurations, and reads the
 * active one from the outputs on every draw: it is shared by everyone in the Workspace, not a per-person view setting.
 */
export function ConfigPicker({ names, active, disabled, pick }: ConfigPick) {
  const [anchor, setAnchor] = useState<Anchor | null>(null)
  if (names.length === 0) return null
  const current = names[active] ?? names[0]
  return (
    <>
      <button
        type="button"
        className="config-picker"
        data-testid="config-picker"
        aria-label={`Configuration: ${current}`}
        title="Active configuration"
        aria-haspopup="menu"
        aria-expanded={anchor !== null}
        disabled={disabled}
        onClick={(e) => setAnchor(anchorOf(e.currentTarget))}
      >
        <span className="config-picker-name">{current}</span>
        <Icon d={paths.chevronDown} px={14} />
      </button>
      {anchor !== null && (
        <Popover anchor={anchor} label="Configurations" onClose={() => setAnchor(null)}>
          {names.map((n, i) => (
            <button
              key={`${i}:${n}`}
              type="button"
              role="menuitemradio"
              aria-checked={i === active}
              className="popover-item"
              onClick={() => {
                setAnchor(null)
                if (i !== active) pick(n)
              }}
            >
              <Icon d={i === active ? paths.check : ''} />
              <span>{n}</span>
            </button>
          ))}
        </Popover>
      )}
    </>
  )
}
