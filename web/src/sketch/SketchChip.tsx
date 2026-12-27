import { useSyncExternalStore } from 'react'
import { Icon, paths } from '../shell/icons'
import { useMode } from '../shell/mode'
import { StripButton } from '../shell/StripButton'
import { DEFAULT_PLANE_NAMES, stdPlaneOf } from './plane'
import { selectionText, statusText } from './store'
import type { SketchStore } from './store'
import '../selection/selection.css'
import './sketch.css'

/**
 * Top left of the view while a sketch is open (layout mock, sketch state): the selection chip with what is selected in the
 * sketch, Multi and Clear, and beside it the sketch's name and how far the solve is ("3 items free", "Fully defined").
 */
export function SketchChip({ store }: { store: SketchStore }) {
  const s = useSyncExternalStore(store.subscribe, store.getState)
  // Desktop mode has no Multi: a click adds to the selection there (I9.9)
  const tablet = useMode() === 'tablet'
  if (!s.open || !s.view) return null
  const empty = s.selected.length === 0
  const status = statusText(s.view)
  return (
    <>
      <div className="selection-chip" data-testid="selection-chip" data-empty={empty || undefined}>
        <span className="selection-chip-count">
          <span className="selection-chip-swatch" aria-hidden="true" />
          <span data-testid="selection-count">{selectionText(s.selected)}</span>
        </span>
        {tablet && (
          <button type="button" className="selection-chip-multi" aria-pressed={s.multi} data-testid="selection-multi" onClick={() => store.setMulti(!s.multi)}>
            Multi
          </button>
        )}
        <button type="button" className="selection-chip-clear" data-testid="selection-clear" disabled={empty} onClick={() => store.clearSelection()}>
          Clear
        </button>
      </div>
      <div className="sketch-status" data-testid="sketch-status" data-tone={status.tone}>
        <span className="sketch-name">{s.view.name}</span>
        <span className="sketch-solve">{status.text}</span>
      </div>
      {s.notice !== null && (
        <div className="sketch-hint" role="status" data-testid="sketch-notice">
          {s.notice}
        </div>
      )}
      {s.error && (
        <div className="sketch-error" role="alert" data-testid="sketch-error">
          {s.error}
        </div>
      )}
    </>
  )
}

/**
 * Show constraints (F41, the desktop sketch dialog's checkbox): a strip-sized button under the view cube, lit and pressed while
 * the constraint glyphs show. It is over the view and not in the strip's right end or the chip row because neither has the
 * room at 1024: the strip has 26 px to spare with its two pins, and the chips reach the view cube.
 *
 * Under it, the plane selector (FS-78): Top, Front and Right, the sketch's own plane pressed, none when it lies on a face or
 * a plane feature. A press moves the sketch to that plane with what is drawn. It replaces the dialog that asked for a plane
 * before a sketch opened: the sketch now opens on `startPlane()` and the plane is changed here afterwards. It is here for
 * the same reason as Show constraints: the chip row is full at 1024.
 */
export function SketchViewOptions({ store }: { store: SketchStore }) {
  const s = useSyncExternalStore(store.subscribe, store.getState)
  if (!s.open || !s.view) return null
  const on = s.showConstraints
  const plane = stdPlaneOf(s.view.plane)
  return (
    <div className="sketch-view-options" data-testid="sketch-view-options">
      <StripButton
        label="Constraints"
        icon={<Icon d={on ? paths.eye : paths.eyeOff} px={24} />}
        active={on}
        aria-pressed={on}
        aria-label="Show constraints"
        title={on ? 'Hide the constraints' : 'Show the constraints'}
        data-testid="show-constraints"
        onClick={() => store.setShowConstraints(!on)}
      />
      <div className="sketch-plane" role="radiogroup" aria-label="Sketch plane" data-testid="sketch-plane">
        {DEFAULT_PLANE_NAMES.map((n) => (
          <button type="button" role="radio" aria-checked={plane === n} key={n} data-plane={n} title={`Sketch on the ${n} plane`} onClick={() => store.setPlane(n)}>
            {n}
          </button>
        ))}
      </div>
    </div>
  )
}
