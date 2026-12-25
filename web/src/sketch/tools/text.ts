import type { SketchHit } from '../pick'
import type { SketchPointerTool, SketchStore, SketchTransport } from '../store'
import type { PickPointer } from '../../viewport/pick'
import type { Uv } from '../wire'

/** What the text dialog edits: the fields `sketch.text` takes. */
export interface TextForm {
  text: string
  /** Height in mm. */
  size: number
  /** A font family from GET /fonts. */
  font: string
  bold: boolean
  italic: boolean
  /** Degrees, counter-clockwise. */
  angle: number
}

/** The dialog's session: a new text at a corner, or an existing text being edited. */
export interface TextDialogState {
  /** The text being edited, or null when a new one is being placed. */
  entity: string | null
  /** The corner of a new text (its bottom left), in sketch coordinates; null when editing. */
  at: Uv | null
  form: TextForm
  pending: boolean
  /** The refusal, in words: the server's, or the field that cannot be sent. */
  error: string | null
  /** Bumps when the dialog opens on another text or corner, so the form starts again on it. */
  seq: number
}

export interface TextState {
  /** Text is the sketch's tool. */
  on: boolean
  dialog: TextDialogState | null
  hint: string | null
}

const OFF: TextState = { on: false, dialog: null, hint: null }
const HINT = 'Text: tap where the text starts (its bottom left corner), or tap a text to change it.'
export const TEXT_DEFAULTS: TextForm = { text: '', size: 10, font: 'Arial', bold: false, italic: false, angle: 0 }
/** The cross that marks the corner is this many view pixels across each arm. */
const CROSS_PX = 9

export interface TextDeps {
  sketch: SketchStore
  transport: SketchTransport
  /** Open the dialog in the dialog area (it renders <TextDialog>); and close it. */
  openDialog: (tool: TextTools) => void
  closeDialog: () => void
}

/** The text a pad means as a number, or the words for why not. */
export function parseNumber(text: string, label: string, positive: boolean): { value: number } | { error: string } {
  const t = text.trim().replace(/\s*(mm|°|deg)$/, '')
  const value = Number(t)
  if (t === '' || !Number.isFinite(value) || (positive && value <= 0)) return { error: positive ? `${label} must be a number above zero.` : `${label} must be a number.` }
  return { value }
}

/**
 * Text (card I3.9). A Commit on empty sketch places the text's corner (a Commit on a point puts it there) and opens a dialog
 * in the dialog area: the text itself (the one field of the client that takes the keyboard), the size and the angle on the pad,
 * the font from the server's list, Bold and Italic. Accept sends sketch.text {at, ...}. A Commit on a text (its box picks it)
 * opens the same dialog on that text, and Accept sends sketch.text.set. The letters are drawn from the outlines the server
 * sends with the sketch. The tool stays on for the next text.
 */
export class TextTools implements SketchPointerTool {
  private state: TextState = OFF
  private readonly listeners = new Set<() => void>()
  private off: (() => void)[] = []
  private awaiting = false
  private lastSeq = -1
  /** The size, font and style of the last text, which the next one starts with. */
  private last: Omit<TextForm, 'text'> = { size: TEXT_DEFAULTS.size, font: TEXT_DEFAULTS.font, bold: false, italic: false, angle: 0 }
  private seq = 0
  /** The scale of the view at the last Commit, for the size of the corner's mark. */
  private mmPerPx = 0.1

  constructor(private readonly deps: TextDeps) {}

  attach(): void {
    if (this.off.length > 0) return
    this.off = [this.deps.sketch.addPointerTool(this), this.deps.transport.onSketch((m) => this.onMessage(m)), this.deps.sketch.subscribe(() => this.onSketch())]
    this.onSketch()
  }
  detach(): void {
    for (const f of this.off) f()
    this.off = []
  }

  readonly subscribe = (l: () => void): (() => void) => {
    this.listeners.add(l)
    return () => this.listeners.delete(l)
  }
  readonly getState = (): TextState => this.state

  private emit(patch: Partial<TextState>): void {
    this.state = { ...this.state, ...patch }
    this.listeners.forEach((l) => l())
  }

  private setDialog(patch: Partial<TextDialogState>): void {
    if (this.state.dialog === null) return
    this.emit({ dialog: { ...this.state.dialog, ...patch } })
  }

  /** The tool changed, was tapped again, or the sketch closed (or lost the text being edited): the dialog is given up. */
  private onSketch(): void {
    const s = this.deps.sketch.getState()
    const on = s.open && s.tool === 'text'
    const changed = on !== this.state.on || (on && s.toolSeq !== this.lastSeq)
    this.lastSeq = s.toolSeq
    if (!changed) {
      const d = this.state.dialog
      if (on && d !== null && d.entity !== null && s.view?.sketch.entities[d.entity]?.type !== 'text') this.drop(HINT)
      // the pointer clears the preview after each Commit: the corner's mark is put back
      else if (on && d !== null && d.entity === null) this.markCorner()
      return
    }
    const had = this.state.dialog !== null
    this.awaiting = false
    this.state = { on, dialog: null, hint: on ? HINT : null }
    this.deps.sketch.clearSelection()
    this.deps.sketch.setPreview(null)
    this.listeners.forEach((l) => l())
    if (had) this.deps.closeDialog()
  }

  /** The pointer's Commit: a text opens for editing; anywhere else sets the corner of a new one. */
  commit(hit: SketchHit | null, uv: Uv | null, _pointer?: PickPointer, mmPerPx = 0.1): boolean {
    if (!this.state.on) return false
    const view = this.deps.sketch.getState().view
    if (!view || this.state.dialog?.pending) return true
    if (hit?.kind === 'entity') {
      const e = view.sketch.entities[hit.id]
      if (e?.type === 'text') {
        this.editText(hit.id)
        return true
      }
    }
    // a Commit on a point puts the corner on it; a dimension or constraint glyph is not a place
    const at: Uv | null = hit?.kind === 'point' ? (view.sketch.points[hit.id] ?? uv) : hit?.kind === 'dimension' || hit?.kind === 'constraint' ? null : uv
    if (at === null) return true
    this.placeAt(at, mmPerPx)
    return true
  }

  doubleTap(): boolean {
    return false
  }

  /** Esc: the dialog is given up. */
  escape(): boolean {
    if (!this.state.on || this.state.dialog === null) return false
    this.drop(HINT)
    return true
  }

  private open(dialog: Omit<TextDialogState, 'seq'>): void {
    const first = this.state.dialog === null
    this.awaiting = false
    this.emit({ dialog: { ...dialog, seq: ++this.seq }, hint: dialog.entity === null ? 'Type the text, then Accept. Tap elsewhere to move the corner.' : 'Change the text, then Accept.' })
    if (first) this.deps.openDialog(this)
  }

  /** A small cross at the corner of the text being placed, drawn as the copy tools draw their preview. */
  private markCorner(): void {
    const at = this.state.dialog?.at
    if (!at) return
    const arm = CROSS_PX * this.mmPerPx
    this.deps.sketch.setPreview({
      kind: 'copies',
      outlines: [
        [[at[0] - arm, at[1]], [at[0] + arm, at[1]]],
        [[at[0], at[1] - arm], [at[0], at[1] + arm]],
      ],
    })
  }

  private placeAt(at: Uv, mmPerPx: number): void {
    const keep = this.state.dialog
    const form: TextForm = keep !== null && keep.entity === null ? keep.form : { ...this.last, text: '' }
    this.mmPerPx = mmPerPx
    this.deps.sketch.clearSelection()
    // a corner moved while the dialog is open keeps what was typed
    if (keep !== null && keep.entity === null) this.setDialog({ at, error: null })
    else this.open({ entity: null, at, form, pending: false, error: null })
    this.markCorner()
  }

  private editText(id: string): void {
    const e = this.deps.sketch.getState().view?.sketch.entities[id]
    if (!e) return
    const form: TextForm = {
      text: e.text ?? '',
      size: e.size ?? TEXT_DEFAULTS.size,
      font: e.font ?? TEXT_DEFAULTS.font,
      bold: e.bold === true,
      italic: e.italic === true,
      angle: e.angle ?? 0,
    }
    this.deps.sketch.setPreview(null)
    this.deps.sketch.setSelection([{ kind: 'entity', id }])
    this.open({ entity: id, at: null, form, pending: false, error: null })
  }

  /** The dialog's fields change. */
  readonly setForm = (patch: Partial<TextForm>): void => {
    const d = this.state.dialog
    if (d === null) return
    this.setDialog({ form: { ...d.form, ...patch }, error: null })
  }

  /** The dialog's Accept: the text goes to the server. */
  readonly accept = (): void => {
    const d = this.state.dialog
    if (d === null || d.pending) return
    const f = d.form
    if (f.text.trim() === '') return this.setDialog({ error: 'Type the text first.' })
    if (!(f.size > 0)) return this.setDialog({ error: 'Size must be a number above zero.' })
    const body = { text: f.text, size: f.size, font: f.font, bold: f.bold, italic: f.italic, angle: f.angle }
    this.awaiting = true
    this.setDialog({ pending: true, error: null })
    const sent = d.entity === null ? this.deps.transport.send({ type: 'sketch.text', at: d.at, ...body }) : this.deps.transport.send({ type: 'sketch.text.set', entity: d.entity, ...body })
    if (!sent) this.refused('The connection is down.')
  }

  /** The dialog's Cancel: nothing is sent. */
  readonly cancel = (): void => {
    if (this.state.dialog !== null) this.drop(HINT)
  }

  /** The dialog area was closed under the dialog. */
  dialogGone(): void {
    if (this.state.dialog === null) return
    this.awaiting = false
    this.drop(this.state.on ? HINT : null, false)
  }

  /** Let go of the dialog: no corner mark, no selection. */
  private drop(hint: string | null, close = true): void {
    const had = this.state.dialog !== null
    this.awaiting = false
    this.state = { ...this.state, dialog: null, hint }
    this.deps.sketch.clearSelection()
    this.deps.sketch.setPreview(null)
    this.listeners.forEach((l) => l())
    if (had && close) this.deps.closeDialog()
  }

  private refused(message: string): void {
    if (this.state.dialog === null) return
    this.awaiting = false
    // the dialog shows the words; the chip over the view need not say them again
    this.deps.sketch.clearError()
    this.setDialog({ pending: false, error: message })
  }

  private onMessage(m: Record<string, unknown>): void {
    const d = this.state.dialog
    if (!this.awaiting || d === null) return
    if (m['type'] === 'error') {
      if (m['for'] === 'sketch.text' || m['for'] === 'sketch.text.set') this.refused(typeof m['message'] === 'string' ? m['message'] : 'The sketch could not take that text.')
      return
    }
    if (m['type'] !== 'sketch.changed') return
    const made = m['made']
    if (typeof made !== 'object' || made === null || typeof (made as Record<string, unknown>)['used'] !== 'string') return
    const r = made as { used: string; fallback?: unknown }
    this.last = { size: d.form.size, font: d.form.font, bold: d.form.bold, italic: d.form.italic, angle: d.form.angle }
    const note = r.fallback === true ? ` ${d.form.font} is not installed here, so it is drawn in ${r.used}.` : ''
    this.drop(`Text ${d.entity === null ? 'placed' : 'changed'}.${note} Tap to place another, or tap a text to change it.`)
  }
}
