import { formatValue } from '../draw'
import { padText, valueOf } from '../dimension'
import type { SketchHit } from '../pick'
import type { OffsetHandleSource, SketchPointerTool, SketchStore, SketchTransport } from '../store'
import type { Uv } from '../wire'
import { chainOutlines, distanceTo, offsetable, offsetShape } from './offsetShape'

/** The pad session of Offset: the distance being set, and which sides. */
export interface OffsetPadState {
  /** The pad field's text when it opens (and again after a refusal or a drag: what the distance is now). */
  value: string
  /** Both sides at once (the desktop's "Both sides" toggle). */
  both: boolean
  pending: boolean
  /** The server's refusal of the last Enter, in words. */
  error: string | null
  /** Bumps when the pad's text is replaced from outside (a pick, a drag, a refusal) so the pad field starts again on it. */
  seq: number
}

export interface OffsetState {
  /** Offset is the sketch's tool. */
  on: boolean
  /** The curve that was picked; its chain is what is offset. */
  entity: string | null
  /** The distance the preview and the handle use, in mm; the server's sign. */
  distance: number
  pad: OffsetPadState | null
  hint: string | null
  /** The Drag handle is held. */
  dragging: boolean
}

const OFF: OffsetState = { on: false, entity: null, distance: 0, pad: null, hint: null, dragging: false }

const HINT = 'Offset: tap a line, arc or circle. Its whole chain is copied at the distance you give.'
const PICKED = 'Drag the handle or type the distance, then press Enter.'
/** What the distance starts at after a pick; halved until the shape takes it. */
const START = 5
/** A drag sets the distance to this step of mm. */
const STEP = 0.1

export interface OffsetDeps {
  sketch: SketchStore
  transport: SketchTransport
  /** Open the distance pad in the dialog area (it renders <OffsetPad>); and close it. */
  openPad: (tool: OffsetTools) => void
  closePad: () => void
}

/**
 * Offset (card I3.6): pick a curve and its whole chain is copied at a distance, held by one offset dimension. Aim highlights
 * the chain a Commit would pick. After a pick the copy is drawn as a preview, the distance can be dragged with the pen or a
 * finger on the Drag handle (the handle sits on the copy; the view's pointer module asks `mark`, `dragTo` and `dragEnd`),
 * or typed on the pad, and Enter sends sketch.offset {entity, distance, both}. Both sides copies to either side at once.
 * A distance may be negative: it goes to the other side. The tool stays on after an offset for the next pick.
 */
export class OffsetTools implements SketchPointerTool, OffsetHandleSource {
  private state: OffsetState = OFF
  private readonly listeners = new Set<() => void>()
  private off: (() => void)[] = []
  private awaiting = false
  private lastSeq = -1

  constructor(private readonly deps: OffsetDeps) {}

  attach(): void {
    if (this.off.length > 0) return
    this.off = [this.deps.sketch.addPointerTool(this), this.deps.transport.onSketch((m) => this.onMessage(m)), this.deps.sketch.subscribe(() => this.onSketch())]
    this.deps.sketch.offsetHandle = this
    this.onSketch()
  }
  detach(): void {
    for (const f of this.off) f()
    this.off = []
    if (this.deps.sketch.offsetHandle === this) this.deps.sketch.offsetHandle = null
  }

  readonly subscribe = (l: () => void): (() => void) => {
    this.listeners.add(l)
    return () => this.listeners.delete(l)
  }
  readonly getState = (): OffsetState => this.state

  private set(patch: Partial<OffsetState>): void {
    this.state = { ...this.state, ...patch }
    this.listeners.forEach((l) => l())
  }

  /** The sketch's tool changed, was tapped again, or the sketch closed (or changed under the pick): the pick is given up. */
  private onSketch(): void {
    const s = this.deps.sketch.getState()
    const on = s.open && s.tool === 'offset'
    const changed = on !== this.state.on || (on && s.toolSeq !== this.lastSeq)
    this.lastSeq = s.toolSeq
    if (!changed) {
      // the sketch moved on (undo, a drag elsewhere): a picked curve that is gone ends the pick, one that moved redraws its copy
      if (on && this.state.entity !== null) {
        if (!s.view || !offsetable(s.view.sketch.entities[this.state.entity])) this.drop(HINT)
        else this.show()
      }
      return
    }
    if (this.state.pad !== null) this.closePad()
    this.deps.sketch.clearSelection()
    this.deps.sketch.setPreview(null)
    this.state = { ...OFF, on, hint: on ? HINT : null }
    this.listeners.forEach((l) => l())
  }

  private get both(): boolean {
    return this.state.pad?.both ?? false
  }

  /** Draw what is picked: its chain, and the copy at the distance when the shape takes it. */
  private show(): void {
    const view = this.deps.sketch.getState().view
    const { entity, distance } = this.state
    if (!view || entity === null) return this.deps.sketch.setPreview(null)
    const copy = offsetShape(view.sketch, entity, distance, this.both)
    this.deps.sketch.setPreview({ kind: 'offset', chain: chainOutlines(view.sketch, entity), copies: copy?.outlines ?? [] })
  }

  /** Aim: the chain a Commit on this curve would offset. */
  aim(hit: SketchHit | null): void {
    if (!this.state.on || this.state.entity !== null) return
    const view = this.deps.sketch.getState().view
    if (view && hit?.kind === 'entity' && offsetable(view.sketch.entities[hit.id])) this.deps.sketch.setPreview({ kind: 'offset', chain: chainOutlines(view.sketch, hit.id), copies: [] })
    else this.deps.sketch.setPreview(null)
  }

  /** The pointer's Commit: a curve is picked; anything else leaves a pick as it is. */
  commit(hit: SketchHit | null): boolean {
    if (!this.state.on) return false
    const view = this.deps.sketch.getState().view
    if (!view || this.state.dragging) return true
    if (hit === null || hit.kind !== 'entity') {
      if (this.state.entity === null) this.say('Tap on a line, arc or circle to offset it.')
      return true
    }
    const e = view.sketch.entities[hit.id]
    if (!offsetable(e)) return this.say('Offset takes lines, arcs and circles. A spline, an ellipse or a text cannot be offset.')
    this.pick(hit.id)
    return true
  }

  doubleTap(): boolean {
    return false
  }

  /** Esc: a picked curve is let go. */
  escape(): boolean {
    if (!this.state.on || this.state.entity === null) return false
    this.drop(HINT)
    return true
  }

  private say(hint: string): true {
    this.set({ hint })
    return true
  }

  private pick(entity: string): void {
    const view = this.deps.sketch.getState().view!
    // the distance starts where the shape takes it; a circle or a chain too small for 5 mm gets a smaller one
    let d = START
    while (d > 0.05 && offsetShape(view.sketch, entity, d, this.both) === null) d /= 2
    const first = this.state.pad === null
    const text = padText('offset', d)
    this.deps.sketch.setSelection([{ kind: 'entity', id: entity }])
    this.state = { ...this.state, entity, distance: d, hint: PICKED, pad: { value: text, both: this.both, pending: false, error: null, seq: (this.state.pad?.seq ?? 0) + 1 } }
    this.listeners.forEach((l) => l())
    this.show()
    if (first) this.deps.openPad(this)
  }

  /** Let go of the pick: no pad, no preview. */
  private drop(hint: string | null): void {
    const hadPad = this.state.pad !== null
    this.awaiting = false
    // the pick goes first: clearing the selection and the preview wakes `onSketch`, which would draw a picked curve again
    this.state = { ...this.state, entity: null, distance: 0, pad: null, hint, dragging: false }
    this.deps.sketch.clearSelection()
    this.deps.sketch.setPreview(null)
    this.listeners.forEach((l) => l())
    if (hadPad) this.deps.closePad()
  }

  // ---- the Drag handle (the pointer module's side: see sketch/handle.ts) --------------------------------------------------

  /** Where the Drag handle sits: on the copy of the picked curve. Null with nothing picked. */
  mark(): Uv | null {
    const view = this.deps.sketch.getState().view
    const { entity, distance } = this.state
    if (!view || entity === null || this.state.pad?.pending) return null
    return offsetShape(view.sketch, entity, distance, this.both)?.mark ?? null
  }

  /** The handle is dragged to the sketch point `uv`: the copy follows the pointer. */
  dragTo(uv: Uv): void {
    const view = this.deps.sketch.getState().view
    const { entity, pad } = this.state
    if (!view || entity === null || pad === null) return
    const raw = distanceTo(view.sketch, entity, uv)
    if (raw === null) return
    const d = Math.round(raw / STEP) * STEP
    // a distance of zero is not an offset, and one the shape cannot take leaves the copy where it was
    if (Math.abs(d) < STEP / 2 || offsetShape(view.sketch, entity, d, this.both) === null) return
    this.state = { ...this.state, distance: d, dragging: true, hint: `Offset ${formatValue(d)} mm. Lift to keep it, or type another.` }
    this.listeners.forEach((l) => l())
    this.show()
  }

  /** The handle was let go: the pad shows the distance the drag reached. */
  dragEnd(): void {
    const pad = this.state.pad
    if (!this.state.dragging || pad === null) return
    this.state = { ...this.state, dragging: false, hint: PICKED, pad: { ...pad, value: padText('offset', this.state.distance), seq: pad.seq + 1, error: null } }
    this.listeners.forEach((l) => l())
  }

  // ---- the pad ----------------------------------------------------------------------------------------------------------

  /** The pad's text changed: a plain number moves the preview with it. */
  padChange = (text: string): void => {
    const t = text.trim().replace(/\s*mm$/, '')
    if (!/^[+-]?(\d+\.?\d*|\.\d+)$/.test(t) || this.state.entity === null) return
    const d = Number(t)
    const view = this.deps.sketch.getState().view
    if (!view || Math.abs(d) < 1e-6 || offsetShape(view.sketch, this.state.entity, d, this.both) === null) return
    this.state = { ...this.state, distance: d }
    this.listeners.forEach((l) => l())
    this.show()
  }

  /** The Both sides toggle. */
  setBoth = (both: boolean): void => {
    const pad = this.state.pad
    if (pad === null) return
    this.state = { ...this.state, pad: { ...pad, both } }
    this.listeners.forEach((l) => l())
    this.show()
  }

  /** The pad's Enter. */
  padCommit = (text: string): void => {
    const { pad, entity } = this.state
    if (pad === null || pad.pending || entity === null) return
    const typed = text.trim()
    this.awaiting = true
    this.set({ pad: { ...pad, pending: true, error: null } })
    // opened and left as is, the distance goes as the number the preview shows
    const distance = typed === pad.value ? Number(formatValue(this.state.distance)) : valueOf(typed.replace(/\s*mm$/, ''))
    if (!this.deps.transport.send({ type: 'sketch.offset', entity, distance, both: pad.both })) this.refused('The connection is down.')
  }

  /** The pad's Cancel: nothing is sent and the pick is let go. */
  padCancel = (): void => {
    if (this.state.pad === null) return
    this.drop(HINT)
  }

  /** The dialog area was closed under the pad. */
  padGone(): void {
    if (this.state.pad === null) return
    this.awaiting = false
    this.drop(this.state.on ? HINT : null)
  }

  private closePad(): void {
    this.awaiting = false
    this.set({ pad: null })
    this.deps.closePad()
  }

  private refused(message: string): void {
    const pad = this.state.pad
    if (pad === null) return
    this.awaiting = false
    // the pad shows the words; the chip over the view need not say them again
    this.deps.sketch.clearError()
    this.state = { ...this.state, pad: { ...pad, pending: false, error: message, seq: pad.seq + 1 } }
    this.listeners.forEach((l) => l())
  }

  private onMessage(m: Record<string, unknown>): void {
    if (!this.awaiting || this.state.pad === null) return
    if (m['type'] === 'error') {
      if (m['for'] === 'sketch.offset') this.refused(typeof m['message'] === 'string' ? m['message'] : 'The sketch could not offset that.')
      return
    }
    if (m['type'] !== 'sketch.changed') return
    const made = m['made']
    if (typeof made !== 'object' || made === null || typeof (made as Record<string, unknown>)['constraint'] !== 'string') return
    this.drop('Offset made. Tap another curve to offset it.')
  }
}
