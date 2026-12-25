import { useEffect, useState, useSyncExternalStore } from 'react'
import { json } from '../net/api'
import { NumberPad, PadField } from '../pad/NumberPad'
import { usePadEditor } from '../pad/usePadEditor'
import { Icon, paths } from '../shell/icons'
import type { ShellApi } from '../shell/ShellContext'
import { parseNumber } from './tools/text'
import type { TextDialogState, TextTools } from './tools/text'
import '../dialog/dialog.css'
import './sketch.css'

/** The font families the server draws text in (GET /fonts), read once. */
let fontList: Promise<string[]> | null = null
function readFonts(): Promise<string[]> {
  fontList ??= json<{ fonts: string[] }>('GET', '/fonts').then(
    (r) => r.fonts,
    () => {
      fontList = null
      return []
    },
  )
  return fontList
}

function useFonts(): readonly string[] {
  const [fonts, setFonts] = useState<readonly string[]>([])
  useEffect(() => {
    let live = true
    void readFonts().then((f) => {
      if (live) setFonts(f)
    })
    return () => {
      live = false
    }
  }, [])
  return fonts
}

type PadKey = 'size' | 'angle'
const PAD: Record<PadKey, { label: string; positive: boolean; unit: string }> = {
  size: { label: 'Size', positive: true, unit: ' mm' },
  angle: { label: 'Angle', positive: false, unit: '°' },
}

/** The pad on one number of the text: Enter keeps it and goes back to the form. */
function NumberRow({ k, value, tool, onDone }: { k: PadKey; value: number; tool: TextTools; onDone: () => void }) {
  const [error, setError] = useState<string | null>(null)
  const look = PAD[k]
  const editor = usePadEditor({
    value: String(value),
    onCommit: (text) => {
      const r = parseNumber(text, look.label, look.positive)
      if ('error' in r) {
        setError(r.error)
        return
      }
      tool.setForm({ [k]: r.value })
      onDone()
    },
    onCancel: onDone,
  })
  return (
    <div className="dlg-row" data-testid={`text-pad-${k}`}>
      <div className="dlg-number">
        <div className="dlg-number-field">
          <PadField editor={editor} label={look.label} />
        </div>
        <NumberPad editor={editor} />
      </div>
      {error !== null && (
        <div className="dlg-message" role="alert" data-testid="text-pad-refusal">
          {error}
        </div>
      )}
    </div>
  )
}

function Form({ dialog, tool }: { dialog: TextDialogState; tool: TextTools }) {
  const [padKey, setPadKey] = useState<PadKey | null>(null)
  const fonts = useFonts()
  const f = dialog.form
  if (padKey !== null) return <NumberRow k={padKey} value={f[padKey]} tool={tool} onDone={() => setPadKey(null)} />
  const choices = fonts.includes(f.font) ? fonts : [f.font, ...fonts]
  const number = (k: PadKey) => (
    <div className="dlg-row" data-testid={`text-row-${k}`}>
      <div className="dlg-label">{PAD[k].label}</div>
      <div className="dlg-number">
        <button type="button" className="dlg-field" aria-label={`${PAD[k].label}, ${f[k]}${PAD[k].unit}. Tap to edit on the pad`} onClick={() => setPadKey(k)}>
          <span>
            {f[k]}
            {PAD[k].unit}
          </span>
        </button>
      </div>
    </div>
  )
  return (
    <form
      className="dlg-form text-dialog"
      data-testid="text-dialog"
      onSubmit={(e) => {
        e.preventDefault()
        tool.accept()
      }}
    >
      <div className="dlg-row">
        <label className="dlg-label" htmlFor="text-dialog-text">
          Text
        </label>
        <input
          id="text-dialog-text"
          className="dlg-field text-input"
          type="text"
          value={f.text}
          maxLength={200}
          autoFocus
          autoCapitalize="sentences"
          autoCorrect="off"
          spellCheck={false}
          enterKeyHint="done"
          onChange={(e) => tool.setForm({ text: e.target.value })}
        />
      </div>
      {number('size')}
      <div className="dlg-row" data-testid="text-row-font">
        <label className="dlg-label" htmlFor="text-dialog-font">
          Font
        </label>
        <select id="text-dialog-font" className="dlg-field text-font" value={f.font} onChange={(e) => tool.setForm({ font: e.target.value })}>
          {choices.map((name) => (
            <option key={name} value={name}>
              {name}
            </option>
          ))}
        </select>
      </div>
      <div className="dlg-row" data-testid="text-row-style">
        <div className="dlg-label">Style</div>
        <div className="dlg-segments">
          <button type="button" role="switch" aria-checked={f.bold} aria-label="Bold" className="dlg-segment text-bold" onClick={() => tool.setForm({ bold: !f.bold })}>
            Bold
          </button>
          <button type="button" role="switch" aria-checked={f.italic} aria-label="Italic" className="dlg-segment text-italic" onClick={() => tool.setForm({ italic: !f.italic })}>
            Italic
          </button>
        </div>
      </div>
      {number('angle')}
      {dialog.error !== null && (
        <div className="dlg-message" role="alert" data-testid="text-refusal">
          {dialog.error}
        </div>
      )}
      {/* Enter in the text field submits through this */}
      <button type="submit" hidden tabIndex={-1} aria-hidden="true" />
    </form>
  )
}

/** The text's dialog body: the text, its size and angle on the pad, the font and the style. */
export function TextDialog({ tool }: { tool: TextTools }) {
  const { dialog } = useSyncExternalStore(tool.subscribe, tool.getState)
  if (dialog === null) return null
  return <Form key={dialog.seq} dialog={dialog} tool={tool} />
}

/** Cancel and Accept in the dialog header, as a feature dialog has them. */
export function TextActions({ tool }: { tool: TextTools }) {
  const { dialog } = useSyncExternalStore(tool.subscribe, tool.getState)
  if (dialog === null) return null
  return (
    <>
      <button type="button" className="dlg-action" aria-label="Cancel" disabled={dialog.pending} onClick={tool.cancel}>
        <Icon d={paths.close} />
      </button>
      <button type="button" className="dlg-action dlg-accept" aria-label="Accept" disabled={dialog.pending} onClick={tool.accept}>
        <Icon d={paths.check} sw={2.2} />
      </button>
    </>
  )
}

/** What Text wants next, over the view's top left under the chips. */
export function TextHint({ tool }: { tool: TextTools }) {
  const { hint } = useSyncExternalStore(tool.subscribe, tool.getState)
  if (hint === null) return null
  return (
    <div className="sketch-hint" role="status" data-testid="text-hint">
      {hint}
    </div>
  )
}

/** Opens and closes the text dialog in the shell's dialog area; the shell binds its current API after each render. */
export class TextDock {
  private api: ShellApi | null = null

  bind(api: ShellApi): void {
    this.api = api
  }
  readonly open = (tool: TextTools): void => this.api?.openDialog('Text', <TextDialog tool={tool} />, <TextActions tool={tool} />)
  readonly close = (): void => this.api?.closeDialog()
}
