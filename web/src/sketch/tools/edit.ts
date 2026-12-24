import type { PickPointer } from '../../viewport/pick'
import { formatValue } from '../draw'
import type { SketchHit } from '../pick'
import { segmentDistance, SKETCH_TOLERANCE } from '../pick'
import type { SketchPointerTool, SketchStore, SketchTransport, ViewAim } from '../store'
import type { FrameEdge, Uv } from '../wire'
import { padText, valueOf } from '../dimension'
import { outlinesOf } from './copy'
import { cornerOf, trimPiece } from './trim'

/** The pad session of the corner Fillet or of Offset: the radius or the distance being taken. */
export interface FilletPadState {
  /** The field's label. */
  label: string
  /** What the field holds when it opens (after a refusal: what was tried). */
  value: string
  /** What it opened with; Enter on it unedited sends the number. */
  initial: string
  pending: boolean
  /** The server's refusal of the last Enter, in words. */
  error: string | null
  /** Bumps on a refusal so the pad field starts again on the text that was tried. */
  seq: number
  /** Offset only: the copy goes to both sides at once (the desktop's Both sides toggle). */
  both?: boolean
}

export type EditId = 'trim' | 'corner_fillet' | 'use_edge' | 'offset'

export interface EditState {
  /** The tool on, when it is one of Trim, Fillet, Use edge and Offset. */
  tool: EditId | null
  pad: FilletPadState | null
  /** What the tool wants next, in words; null when none of the four is on or the pad is open. */
  hint: string | null
}

const OFF: EditState = { tool: null, pad: null, hint: null }

const HINTS = {
  trim: 'Trim: tap the piece of a line to remove. A circle or an arc goes whole.',
  corner_fillet: 'Corner fillet: tap a corner where two lines meet, then give the radius.',
  use_edge: 'Use edge: tap a model edge to bring it into the sketch.',
  offset: 'Offset: tap a line, arc or circle, then give the distance. Lines and arcs joined to it are offset with it.',
} as const

const isEdit = (t: string): t is EditId => t === 'trim' || t === 'corner_fillet' || t === 'use_edge' || t === 'offset'

/** What Offset takes (sketch_ops.offset): a line or an arc, with the chain it is in, or a circle. */
const OFFSETTABLE: ReadonlySet<string> = new Set(['line', 'arc', 'circle'])

/** The distance Offset opens on: the round number (1, 2 or 5 times a power of ten) at or above `mm`, as the desktop's `_nice`. */
export function niceDistance(mm: number): number {
  const raw = Math.max(mm, 1e-9)
  const mag = 10 ** Math.floor(Math.log10(raw))
  for (const m of [1, 2, 5, 10]) if (m * mag >= raw) return Number(formatValue(m * mag))
  return Number(formatValue(10 * mag))
}

/** Distance from `uv` to the polyline of an edge, in mm. */
function edgeDistance(edge: FrameEdge, uv: Uv): number {
  const pts = edge.points
  let best = Infinity
  if (pts.length === 1) return Math.hypot(pts[0]![0] - uv[0], pts[0]![1] - uv[1])
  for (let i = 1; i < pts.length; i++) {
    const a = pts[i - 1]!
    const b = pts[i]!
    const dx = b[0] - a[0]
    const dy = b[1] - a[1]
    const l2 = dx * dx + dy * dy
    const t = l2 === 0 ? 0 : Math.max(0, Math.min(1, ((uv[0] - a[0]) * dx + (uv[1] - a[1]) * dy) / l2))
    best = Math.min(best, Math.hypot(uv[0] - (a[0] + t * dx), uv[1] - (a[1] + t * dy)))
  }
  return best
}

/** The model edge whose outline on the plane is nearest to `uv` within the reach of the pointer, or null. `mmPerPx` turns the screen reach into mm. */
export function edgeAt(edges: readonly FrameEdge[], uv: Uv, pointer: PickPointer, mmPerPx: number): FrameEdge | null {
  const reach = SKETCH_TOLERANCE[pointer].entity * mmPerPx
  let best: FrameEdge | null = null
  let bestD = reach
  for (const e of edges) {
    const d = edgeDistance(e, uv)
    if (d <= bestD) {
      bestD = d
      best = e
    }
  }
  return best
}

/**
 * The model edge nearest to the pointer where the view draws it, within the reach of the pointer in CSS pixels, or null (FS-78).
 * An edge off the sketch plane is drawn at its height, so in a tipped view it is not where it lands on the plane: measured
 * on the plane (`edgeAt`), a tap on the round end of a boss seen at an angle found no edge. An edge without `heights` is
 * taken to lie in the plane.
 */
export function modelEdgeAt(edges: readonly FrameEdge[], at: ViewAim, pointer: PickPointer): FrameEdge | null {
  // the view is a parallel projection: a point lands at o + u * du + v * dv + height * dn
  const o = at.toView([0, 0])
  const step = (uv: Uv, height: number) => {
    const p = at.toView(uv, height)
    return { x: p.x - o.x, y: p.y - o.y }
  }
  const du = step([1, 0], 0)
  const dv = step([0, 1], 0)
  const dn = step([0, 0], 1)
  const drawn = (e: FrameEdge, i: number) => {
    const [u, v] = e.points[i]!
    const h = e.heights?.[i] ?? 0
    return { x: o.x + u * du.x + v * dv.x + h * dn.x, y: o.y + u * du.y + v * dv.y + h * dn.y }
  }
  let best: FrameEdge | null = null
  let bestD: number = SKETCH_TOLERANCE[pointer].entity
  for (const e of edges) {
    if (e.points.length === 0) continue
    let a = drawn(e, 0)
    let d = Math.hypot(a.x - at.x, a.y - at.y)
    for (let i = 1; i < e.points.length; i++) {
      const b = drawn(e, i)
      d = Math.min(d, segmentDistance(at.x, at.y, a, b))
      a = b
    }
    if (d <= bestD) {
      bestD = d
      best = e
    }
  }
  return best
}

/** Use edge's edge: where the view draws it when the view position is known, else by its outline on the plane. */
function useEdgeAt(edges: readonly FrameEdge[], uv: Uv | null, pointer: PickPointer, mmPerPx: number, at: ViewAim | undefined): FrameEdge | null {
  if (at) return modelEdgeAt(edges, at, pointer)
  return uv ? edgeAt(edges, uv, pointer, mmPerPx) : null
}

export interface EditDeps {
  sketch: SketchStore
  transport: SketchTransport
  /** Open the radius or distance pad in the dialog area (it renders <FilletPad>); and close it. */
  openPad: (tool: EditTools) => void
  closePad: () => void
}

/**
 * Trim, corner Fillet and Use edge (I7.12), the sketch tools that change geometry that is already there. Aim shows what a
 * Commit would do: Trim marks the piece of the line it would remove, Use edge the model edge, seen through the see-through
 * solid. Commit sends it: sketch.trim {entity, at}, sketch.use_edge {pick, revision}; a Commit on a corner point opens the radius on
 * the pad and Enter sends sketch.fillet {point, radius}. The tool is on while it is the sketch's tool. A refused radius
 * stays on the pad in the server's words.
 *
 * Offset (FS-78), the desktop's Offset tool: a Commit on a line, arc or circle opens the distance on the same pad, with a
 * One side / Both sides choice. While the pad is open the view shows where the copy would go (sketch.offset with preview,
 * asked again on every change); a negative distance is the other side. Enter sends sketch.offset {entity, distance, both?}.
 */
export class EditTools implements SketchPointerTool {
  private state: EditState = OFF
  private readonly listeners = new Set<() => void>()
  private off: (() => void)[] = []
  private corner: string | null = null
  private awaiting = false
  private lastSeq = -1
  /** Offset: the entity tapped, the Both sides choice (kept while the client runs, as the desktop keeps it for the sketch), and the text on the pad. */
  private target: string | null = null
  private both = false
  private typed = ''
  /** Offset: the id of the newest preview asked for and of the Enter that is awaited; an answer with another id is stale. */
  private previewId: string | null = null
  private pendingId: string | null = null
  private requests = 0

  constructor(private readonly deps: EditDeps) {}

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
  readonly getState = (): EditState => this.state

  private set(patch: Partial<EditState>): void {
    this.state = { ...this.state, ...patch }
    this.listeners.forEach((l) => l())
  }

  /** The sketch's tool changed, was tapped again, or the sketch closed: a pad open for a corner is given up. */
  private onSketch(): void {
    const s = this.deps.sketch.getState()
    const tool = s.open && isEdit(s.tool) ? s.tool : null
    // another tool's change is no business of ours (a Constrain tool taps Select again and keeps its selection)
    const changed = tool !== this.state.tool || (tool !== null && s.toolSeq !== this.lastSeq)
    this.lastSeq = s.toolSeq
    if (!changed) return
    if (this.state.pad !== null) this.closePad()
    this.corner = null
    this.deps.sketch.clearSelection()
    this.deps.sketch.setPreview(null)
    this.set({ tool, hint: tool ? HINTS[tool] : null })
  }

  private get active(): EditId | null {
    return this.state.tool
  }

  /** Aim: show what a Commit here would do. */
  aim(hit: SketchHit | null, uv: Uv | null, pointer: PickPointer, mmPerPx = 1, at?: ViewAim): void {
    const tool = this.active
    const view = this.deps.sketch.getState().view
    if (tool === null || !view) return
    // an open pad shows Offset's copy: a pointer passing over the view does not take it away
    if (this.state.pad !== null) return
    if (tool === 'trim' && hit?.kind === 'entity' && uv) {
      const piece = trimPiece(view.sketch, hit.id, uv)
      if (piece && !piece.whole) return this.deps.sketch.setPreview({ kind: 'trim', from: piece.from, to: piece.to })
    } else if (tool === 'use_edge') {
      const edge = useEdgeAt(view.edges, uv, pointer, mmPerPx, at)
      if (edge) return this.deps.sketch.setPreview({ kind: 'edge', points: edge.points })
    }
    this.deps.sketch.setPreview(null)
  }

  /** The pointer's Commit: true when a tool of this class is on and took it. */
  commit(hit: SketchHit | null, uv: Uv | null, pointer: PickPointer, mmPerPx = 1, at?: ViewAim): boolean {
    const tool = this.active
    if (tool === null) return false
    const view = this.deps.sketch.getState().view
    if (!view || this.state.pad !== null) return true
    this.deps.sketch.setPreview(null)
    if (tool === 'trim') {
      if (hit?.kind !== 'entity' || !uv) return this.say('Tap on the line, circle or arc itself to trim it.')
      this.deps.transport.send({ type: 'sketch.trim', entity: hit.id, at: [uv[0], uv[1]] })
      return true
    }
    if (tool === 'use_edge') {
      const edge = useEdgeAt(view.edges, uv, pointer, mmPerPx, at)
      if (!edge) return this.say('No model edge there. Tap on one of the model\'s edges.')
      // the revision of the list the pick is from: the server refuses the pick if the model has moved on since (FS-78)
      this.deps.transport.send({ type: 'sketch.use_edge', pick: edge.pick, ...(view.revision !== null ? { revision: view.revision } : {}) })
      return true
    }
    if (tool === 'offset') {
      const type = hit?.kind === 'entity' ? view.sketch.entities[hit.id]?.type : undefined
      if (!hit || type === undefined || !OFFSETTABLE.has(type)) return this.say('Tap a line, arc or circle to offset it.')
      this.target = hit.id
      // opens on a round distance about 30 px on screen, as the desktop does
      const text = padText('distance', niceDistance(30 * mmPerPx))
      this.typed = text
      this.deps.sketch.setSelection([hit])
      this.set({ pad: { label: 'Distance', value: text, initial: text, pending: false, error: null, seq: 0, both: this.both }, hint: null })
      this.deps.openPad(this)
      this.askPreview()
      return true
    }
    const shorter = hit?.kind === 'point' ? cornerOf(view.sketch, hit.id) : null
    if (hit === null || shorter === null) return this.say('That is not a corner. Tap a point where exactly two lines meet.')
    this.corner = hit.id
    // opens on a small radius that fits the lines: a quarter of the shorter one, at most 5 mm
    const text = padText('radius', Number(formatValue(Math.min(5, shorter / 4))))
    this.deps.sketch.setSelection([hit])
    this.set({ pad: { label: 'Radius', value: text, initial: text, pending: false, error: null, seq: 0 }, hint: null })
    this.deps.openPad(this)
    return true
  }

  doubleTap(): boolean {
    return false
  }

  private say(hint: string): true {
    this.set({ hint })
    return true
  }

  /** The pad's Enter. */
  padCommit = (text: string): void => {
    const pad = this.state.pad
    if (pad === null || pad.pending) return
    if (this.target !== null) return this.offsetCommit(pad, text.trim())
    if (this.corner === null) return
    const typed = text.trim()
    this.awaiting = true
    this.set({ pad: { ...pad, pending: true, error: null, value: typed } })
    // opened and left as is, the radius goes as the number shown
    const radius = typed === pad.initial ? Number(formatValue(parseFloat(pad.initial))) : valueOf(typed)
    if (!this.deps.transport.send({ type: 'sketch.fillet', point: this.corner, radius })) this.refused('The connection is down.')
  }

  /** What Offset sends for the pad's text: opened and left as is, the number shown; else the number or the expression typed. */
  private distanceOf(pad: FilletPadState, typed: string): number | string {
    return typed === pad.initial ? Number(formatValue(parseFloat(pad.initial))) : valueOf(typed)
  }

  private offsetCommit(pad: FilletPadState, typed: string): void {
    this.previewId = null
    this.pendingId = `offset-${++this.requests}`
    this.set({ pad: { ...pad, pending: true, error: null, value: typed } })
    const sent = this.deps.transport.send({ type: 'sketch.offset', id: this.pendingId, entity: this.target, distance: this.distanceOf(pad, typed), ...(pad.both ? { both: true } : {}) })
    if (!sent) this.refused('The connection is down.')
  }

  /** Offset: ask where the copy would go for what the pad holds now. Only the newest answer is drawn. */
  private askPreview(): void {
    const pad = this.state.pad
    if (pad === null || pad.pending || this.target === null) return
    const typed = this.typed.trim()
    this.previewId = typed === '' ? null : `offset-preview-${++this.requests}`
    if (this.previewId === null || !this.deps.transport.send({ type: 'sketch.offset', id: this.previewId, entity: this.target, distance: this.distanceOf(pad, typed), ...(pad.both ? { both: true } : {}), preview: true })) {
      this.previewId = null
      this.deps.sketch.setPreview(null)
    }
  }

  /** The pad's text changed (each key): Offset shows the copy for it. */
  padChange = (text: string): void => {
    if (this.target === null || text === this.typed) return
    this.typed = text
    this.askPreview()
  }

  /** Offset's One side / Both sides choice on the pad. */
  setBoth = (both: boolean): void => {
    const pad = this.state.pad
    if (pad === null || pad.pending || this.target === null || pad.both === both) return
    this.both = both
    this.set({ pad: { ...pad, both } })
    this.askPreview()
  }

  /** The pad is going: Offset's pick, its copy on the view and the answers it waits for go with it. */
  private dropOffset(): void {
    if (this.target !== null) this.deps.sketch.setPreview(null)
    this.target = null
    this.previewId = null
    this.pendingId = null
  }

  /** The pad's Cancel: nothing is sent. */
  padCancel = (): void => {
    if (this.state.pad === null) return
    this.closePad()
    this.deps.sketch.clearSelection()
    this.set({ hint: this.active ? HINTS[this.active] : null })
  }

  /** The dialog area was closed under the pad. */
  padGone(): void {
    if (this.state.pad === null) return
    this.awaiting = false
    this.corner = null
    this.dropOffset()
    this.deps.sketch.clearSelection()
    this.set({ pad: null, hint: this.active ? HINTS[this.active] : null })
  }

  private closePad(): void {
    if (this.state.pad === null) return
    this.awaiting = false
    this.corner = null
    this.dropOffset()
    this.set({ pad: null })
    this.deps.closePad()
  }

  private refused(message: string): void {
    const pad = this.state.pad
    if (pad === null) return
    this.awaiting = false
    this.pendingId = null
    // a refused Offset has no copy to show
    if (this.target !== null) this.deps.sketch.setPreview(null)
    // the pad shows the words; the chip over the view need not say them again
    this.deps.sketch.clearError()
    this.set({ pad: { ...pad, pending: false, error: message, seq: pad.seq + 1 } })
  }

  private onMessage(m: Record<string, unknown>): void {
    const id = m['id']
    if (typeof id === 'string' && this.state.pad !== null && id === this.previewId) {
      this.previewId = null
      if (m['type'] === 'sketch.previewed') this.deps.sketch.setPreview({ kind: 'copies', outlines: outlinesOf(m['outlines']) })
      else if (m['type'] === 'error') {
        // a preview that is refused is no refusal of the user's (half an expression, a distance too large): no copy is drawn
        this.deps.sketch.clearError()
        this.deps.sketch.setPreview(null)
      }
      return
    }
    if (typeof id === 'string' && this.state.pad !== null && id === this.pendingId) {
      if (m['type'] === 'error') this.refused(typeof m['message'] === 'string' ? m['message'] : 'The sketch could not offset that.')
      else if (m['type'] === 'sketch.changed') {
        this.closePad()
        this.deps.sketch.clearSelection()
        this.set({ hint: this.active ? HINTS[this.active] : null })
      }
      return
    }
    if (!this.awaiting || this.state.pad === null) return
    if (m['type'] === 'error') {
      if (m['for'] === 'sketch.fillet') this.refused(typeof m['message'] === 'string' ? m['message'] : 'The sketch could not round that corner.')
      return
    }
    if (m['type'] !== 'sketch.changed') return
    const made = m['made']
    if (typeof made !== 'object' || made === null || typeof (made as Record<string, unknown>)['arc'] !== 'string') return
    this.closePad()
    this.deps.sketch.clearSelection()
    this.set({ hint: this.active ? HINTS[this.active] : null })
  }
}
