import { useState, useSyncExternalStore } from 'react'
import { NumberPad, PadField } from '../pad/NumberPad'
import { usePadEditor } from '../pad/usePadEditor'
import type { ShellApi } from '../shell/ShellContext'
import { PolygonPanel } from './PolygonPanel'
import { SplinePanel } from './SplinePanel'
import type { SketchStore } from './store'
import '../dialog/dialog.css'
import './sketch.css'

/*
 * The Slot's width and the Ellipse's minor radius (card I3.4), in a small panel in the dialog area while the tool is on. Either is
 * set by the pen (a third point as far from the axis as the shape is wide) or typed here on the pad; a typed value ends the shape
 * at its second point, and Pen clears it.
 */

export type ShapeKind = 'slot' | 'ellipse'
const LABEL: Record<ShapeKind, string> = { slot: 'Width', ellipse: 'Minor radius' }

/** The length a pad text means: a number above zero, or the words for why not. */
export function parseLength(text: string, label: string): { value: number } | { error: string } {
  const t = text.trim()
  const value = Number(t)
  if (t === '' || !Number.isFinite(value) || value <= 0) return { error: `${label} must be a number above zero.` }
  return { value }
}

function LengthPad({ label, value, onDone, onValue }: { label: string; value: number | null; onDone: () => void; onValue: (v: number) => void }) {
  const [error, setError] = useState<string | null>(null)
  const editor = usePadEditor({
    value: value === null ? '' : String(value),
    onCommit: (text) => {
      const r = parseLength(text, label)
      if ('error' in r) {
        setError(r.error)
        return
      }
      onValue(r.value)
      onDone()
    },
    onCancel: onDone,
  })
  return (
    <div className="dlg-row" data-testid="shape-value-pad">
      <div className="dlg-number">
        <div className="dlg-number-field">
          <PadField editor={editor} label={label} />
        </div>
        <NumberPad editor={editor} />
      </div>
      {error !== null && (
        <div className="dlg-message" role="alert" data-testid="shape-value-refusal">
          {error}
        </div>
      )}
    </div>
  )
}

/** The panel's body: the value (the pad opens on a tap) and the way back to the pen. */
export function ShapeValuePanel({ store, kind }: { store: SketchStore; kind: ShapeKind }) {
  const { dims } = useSyncExternalStore(store.subscribe, store.getState)
  const [padOpen, setPadOpen] = useState(false)
  const label = LABEL[kind]
  const key = kind === 'slot' ? 'width' : 'minor'
  const value = dims[key]
  const set = (v: number | null) => store.setDims({ [key]: v })
  return (
    <div className="dlg-form shape-value-panel" data-testid="shape-value-panel">
      {padOpen ? (
        <LengthPad label={label} value={value} onDone={() => setPadOpen(false)} onValue={set} />
      ) : (
        <div className="dlg-row" data-testid="shape-value-row">
          <div className="dlg-label">{label}</div>
          <div className="dlg-number">
            <button type="button" className="dlg-field" aria-label={`${label}, ${value === null ? 'set by the pen' : value}. Tap to type it on the pad`} onClick={() => setPadOpen(true)}>
              <span>{value === null ? 'By pen' : value}</span>
            </button>
          </div>
        </div>
      )}
      {!padOpen && value !== null && (
        <div className="dlg-row">
          <button type="button" className="dlg-field" aria-label={`Set ${label} by the pen`} onClick={() => set(null)}>
            <span>Use the pen</span>
          </button>
        </div>
      )}
    </div>
  )
}

/** What the dock shows for a tool: the Polygon's panel, the Spline's Finish, the Slot's or Ellipse's value, or nothing. */
export type DockKind = 'polygon' | 'spline' | ShapeKind | null
export const dockKind = (open: boolean, tool: string): DockKind => (open && (tool === 'polygon' || tool === 'spline' || tool === 'slot' || tool === 'ellipse') ? tool : null)

/**
 * Opens a drawing tool's panel in the shell's dialog area while the tool is on and closes it after, but never closes a
 * dialog that is not its own (a tool chosen next may have opened one). The shell binds its API after each render.
 */
export class ShapeDock {
  private api: ShellApi | null = null
  private shown: DockKind = null

  bind(api: ShellApi): void {
    this.api = api
  }
  /** Show the panel of `kind`, or hide the one shown. */
  sync(store: SketchStore, kind: DockKind): void {
    if (kind === this.shown) return
    this.shown = kind
    if (kind === null) this.api?.closeDialog()
    else if (kind === 'polygon') this.api?.openDialog('Polygon', <PolygonPanel store={store} />)
    else if (kind === 'spline') this.api?.openDialog('Spline', <SplinePanel store={store} />)
    else this.api?.openDialog(kind === 'slot' ? 'Slot' : 'Ellipse', <ShapeValuePanel store={store} kind={kind} />)
  }
}
