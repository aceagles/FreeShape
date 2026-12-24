import { useState, useSyncExternalStore } from 'react'
import { NumberPad, PadField } from '../pad/NumberPad'
import { usePadEditor } from '../pad/usePadEditor'
import type { ShellApi } from '../shell/ShellContext'
import type { SketchStore } from './store'
import { POLYGON_MAX_SIDES, POLYGON_MIN_SIDES } from './tools/shapes'
import type { PolygonMode } from './tools/shapes'
import '../dialog/dialog.css'
import './sketch.css'

/*
 * The Polygon tool's two settings (card I3.3), in a small panel in the dialog area while the tool is on: the number of
 * sides, typed on the pad as a feature dialog's numbers are, and whether the pen's second point is a corner (Inscribed) or
 * the middle of a side (Circumscribed). The settings can be changed before the first point or between polygons.
 */

const MODES: readonly [PolygonMode, string][] = [
  ['inscribed', 'Inscribed'],
  ['circumscribed', 'Circumscribed'],
]

/** The sides a pad text means: a whole number from the server's bounds, or the words for why not. */
export function parseSides(text: string): { sides: number } | { error: string } {
  const t = text.trim()
  if (!/^\d+$/.test(t)) return { error: 'Sides must be a whole number.' }
  const sides = Number(t)
  if (sides < POLYGON_MIN_SIDES || sides > POLYGON_MAX_SIDES) return { error: `A polygon has ${POLYGON_MIN_SIDES} to ${POLYGON_MAX_SIDES} sides.` }
  return { sides }
}

function SidesPad({ sides, onDone, onSides }: { sides: number; onDone: () => void; onSides: (n: number) => void }) {
  const [error, setError] = useState<string | null>(null)
  const editor = usePadEditor({
    value: String(sides),
    onCommit: (text) => {
      const r = parseSides(text)
      if ('error' in r) {
        setError(r.error)
        return
      }
      onSides(r.sides)
      onDone()
    },
    onCancel: onDone,
  })
  return (
    <div className="dlg-row" data-testid="polygon-sides-pad">
      <div className="dlg-number">
        <div className="dlg-number-field">
          <PadField editor={editor} label="Sides" />
        </div>
        <NumberPad editor={editor} />
      </div>
      {error !== null && (
        <div className="dlg-message" role="alert" data-testid="polygon-refusal">
          {error}
        </div>
      )}
    </div>
  )
}

/** The panel's body: Sides (the pad opens on a tap) and Mode. */
export function PolygonPanel({ store }: { store: SketchStore }) {
  const { polygon } = useSyncExternalStore(store.subscribe, store.getState)
  const [padOpen, setPadOpen] = useState(false)
  return (
    <div className="dlg-form polygon-panel" data-testid="polygon-panel">
      {padOpen ? (
        <SidesPad sides={polygon.sides} onDone={() => setPadOpen(false)} onSides={(sides) => store.setPolygon({ sides })} />
      ) : (
        <div className="dlg-row" data-testid="polygon-row-sides">
          <div className="dlg-label">Sides</div>
          <div className="dlg-number">
            <button type="button" className="dlg-field" aria-label={`Sides, ${polygon.sides}. Tap to edit on the pad`} onClick={() => setPadOpen(true)}>
              <span>{polygon.sides}</span>
            </button>
          </div>
        </div>
      )}
      <div className="dlg-row" data-testid="polygon-row-mode">
        <div className="dlg-label">Mode</div>
        <div className="dlg-segments" role="radiogroup" aria-label="Polygon mode">
          {MODES.map(([v, text]) => (
            <button key={v} type="button" role="radio" aria-checked={polygon.mode === v} className="dlg-segment" onClick={() => store.setPolygon({ mode: v })}>
              {text}
            </button>
          ))}
        </div>
      </div>
    </div>
  )
}

/**
 * Opens the polygon panel in the shell's dialog area while the Polygon tool is on and closes it after, but never closes a
 * dialog that is not its own (a tool chosen next may have opened one). The shell binds its API after each render.
 */
export class PolygonDock {
  private api: ShellApi | null = null
  private shown = false

  bind(api: ShellApi): void {
    this.api = api
  }
  /** Show or hide the panel to match the tool. */
  sync(store: SketchStore, on: boolean): void {
    if (on && !this.shown) {
      this.shown = true
      this.api?.openDialog('Polygon', <PolygonPanel store={store} />)
    } else if (!on && this.shown) {
      this.shown = false
      this.api?.closeDialog()
    }
  }
}
