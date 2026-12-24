import type { PickPointer } from '../../viewport/pick'
import { checkExpression, evaluateNumber, formatNumber } from '../../pad/editor'
import type { SketchHit } from '../pick'
import type { SketchPointerTool, SketchStore, SketchTransport } from '../store'
import type { Uv } from '../wire'

export type CopyId = 'sk_mirror' | 'sk_lpattern' | 'sk_cpattern'
export type PatternId = 'sk_lpattern' | 'sk_cpattern'

/** The copy tools the client has (I14.2 Mirror, I14.3 the two patterns). The sketch's tool on is one of these ids. */
export const COPY_TOOLS: ReadonlySet<string> = new Set<CopyId>(['sk_mirror', 'sk_lpattern', 'sk_cpattern'])

const isCopy = (t: string): t is CopyId => COPY_TOOLS.has(t)

/** One number row of the pattern panel: the text as typed (or as the server gave it), and why it cannot be sent, if it cannot. */
export interface PatternRow {
  text: string
  error: string | null
}

/** The two rows: the number of instances, and the spacing (linear) or the total angle (circular). */
export type PatternRowKey = 'count' | 'second'

/** The pattern panel's two selection boxes (FS-78): the entities to pattern, and the centre point or the direction line. */
export type PatternBox = 'ids' | 'target'

/** What the second box holds: the direction line and the side tapped (linear), or the centre (circular: a sketch point, or the tapped position). */
export type PatternTarget = { kind: 'line'; line: string; at: Uv; floor: number } | { kind: 'centre'; at: Uv; point: string | null }

/** The pattern's picks and numbers, in one small panel in the dialog area (I14.3, FS-78). */
export interface PatternPanel {
  tool: PatternId
  /** The entities to pattern, in the order picked. */
  ids: string[]
  /** The centre (circular) or the direction (linear); null until it is picked. */
  target: PatternTarget | null
  /** The box the next taps in the sketch go into; null when neither is picking. */
  active: PatternBox | null
  /** Why the last tap was not taken, under the box it was for. */
  note: { box: PatternBox; text: string } | null
  count: PatternRow
  /** Spacing in mm (linear, empty until the first preview's made.spacing fills it) or Total angle in degrees (circular). */
  second: PatternRow
  /** The server's refusal of the last preview or of Accept, in its words; shown under the rows. */
  refusal: string | null
  /** Accept is sent and not yet answered. */
  pending: boolean
  /** Bumps each time the panel opens, so the panel's own state (the row on the pad) starts again. */
  seq: number
}

export interface CopyState {
  /** The tool on, when it is one of the copy tools. */
  tool: CopyId | null
  /** What the tool wants next, in words, or the server's last refusal; null when no copy tool is on or the panel is open. */
  hint: string | null
  /** The pattern panel, while it is open. */
  panel: PatternPanel | null
  /** Mirror: the line picked first, which every later pick is mirrored about (FS-78); null until it is picked. */
  mirrorLine: string | null
}

const OFF: CopyState = { tool: null, hint: null, panel: null, mirrorLine: null }

/**
 * Mirror's words, after the desktop's (freeshape/ui/sketcher.py TOOL_HINTS and STEP_HINTS since 723e353): the line first, then
 * each entity. How to finish is added by the hint's view (Esc or Enter in Desktop mode, Select in Tablet mode).
 */
export const MIRROR_LINE_HINT = 'Mirror: tap the line to mirror about.'
export const MIRROR_EACH_HINT = 'Mirror: tap each entity to mirror.'
export const MIRROR_NOT_LINE = 'Mirror: that is not a line. Tap the line to mirror about.'

/** The server message of each tool. */
const MESSAGE: Record<CopyId, string> = { sk_mirror: 'sketch.mirror', sk_lpattern: 'sketch.linear_pattern', sk_cpattern: 'sketch.circular_pattern' }

/** The panel's title, its second selection box and its second number row, per pattern. */
export const PATTERN_PANEL: Record<PatternId, { title: string; target: string; second: string; unit: string; count: string; opening: string }> = {
  sk_lpattern: { title: 'Linear pattern', target: 'Direction', second: 'Spacing', unit: 'mm', count: '3', opening: '' },
  sk_cpattern: { title: 'Circular pattern', target: 'Centre point', second: 'Total angle', unit: 'deg', count: '6', opening: '360' },
}

export const PATTERN_IDS_LABEL = 'Entities to pattern'
export const DIRECTION_NOT_LINE = 'Tap a line that is not one of the entities to pattern.'
export const ENTITY_IS_DIRECTION = 'That line is the direction. Pick another direction first.'

/** What the panel still needs before it can preview, in one line; null when it has both picks. */
export function patternNeed(p: PatternPanel): string | null {
  const target = PATTERN_PANEL[p.tool].target
  const what = p.tool === 'sk_cpattern' ? 'the centre point' : 'a line for the direction'
  if (p.ids.length === 0) return p.active === 'ids' ? `Tap the entities to pattern in the sketch.` : `Tap ${PATTERN_IDS_LABEL}, then pick them in the sketch.`
  if (p.target === null) return p.active === 'target' ? `Tap ${what} in the sketch.` : `Still needed: ${what}. Tap ${target}, then pick it in the sketch.`
  return null
}

/**
 * The linear pattern's least opening spacing, the desktop's `Sketcher._nice(vp, 40)`: `px` screen pixels in mm, rounded up
 * to 1, 2, 5 or 10 times a power of ten.
 */
export function patternFloor(mmPerPx: number, px = 40): number {
  const raw = mmPerPx * px
  const mag = 10 ** Math.floor(Math.log10(Math.max(raw, 1e-9)))
  for (const m of [1, 2, 5, 10]) if (m * mag >= raw) return m * mag
  return 10 * mag
}

/** A row's text as the server takes it: the number it stands for, or the text itself when it names a variable (the server evaluates it). */
function wireValue(text: string): number | string {
  const t = text.trim()
  const r = evaluateNumber(t)
  return r.ok ? r.value : t
}

export interface CopyDeps {
  sketch: SketchStore
  transport: SketchTransport
  /** Open the pattern panel in the dialog area (it renders <CopyPanel>); and close it. */
  openPanel?: (tool: CopyTools) => void
  closePanel?: () => void
  /** The variable names in scope (without "#"), to judge a row's text. */
  variables?: () => readonly string[]
}

/**
 * Mirror (I14.2) and the linear and circular patterns (I14.3), the sketch's tools that copy what is selected. The flow is the
 * desktop's (Sketcher._ops_click): the tool keeps the selection it is chosen with; a Commit on an entity adds it to the
 * selection or takes it out. Mirror (FS-78, the desktop's `_mirror_click` since 723e353, as Onshape): the first Commit takes a
 * line as the mirror line (anything else is refused in the hint) and keeps it selected; entities selected before the tool are
 * mirrored about it at once; then each entity picked is mirrored straight away, one sketch.mirror {ids, line} (one undo step)
 * each, and the tool stays on until Esc, Enter or another tool. Aim shows the copies as a ghost: before the line, of the
 * selection about the line under the pen; after it, of the entity under the pen about the line.
 * A pattern (FS-78, as a feature dialog and as Onshape) opens its panel as soon as it is chosen, with two selection boxes:
 * "Entities to pattern" (any number; the entities selected before the tool fill it) and "Centre point" (circular) or
 * "Direction" (linear), which holds one. One box is active at a time, the first empty one when the panel opens, and after
 * that only the one the person taps (no jump from one to the other, as the feature dialogs). A Commit goes into the active
 * box: in the entities box it adds the entity or, when it is there already, takes it out; in the centre box a point is the
 * centre ({at, point}), a circle or an arc gives its centre point, and anything else the tapped position ([u, v],
 * unsnapped, the desktop's rule); in the direction box a line that is not patterned is the direction and the tapped
 * point the side (`at`). The sketch's selection is kept the same as the boxes, so the picks are highlighted. Under them
 * Instances and Spacing (or Total angle); with both boxes filled every valid change asks for a preview (one in flight, the
 * latest waiting). Accept sends the message; Cancel, Esc or the panel closed send nothing and go back to Select with the
 * entities still selected. The answer clears the selection and returns the tool to Select; a refusal stays in the hint
 * (Mirror) or under the rows (a pattern). Points and dimensions in the selection are never sent. Construction mode is
 * not sent: each copy keeps its source's flag, as on the desktop.
 */
export class CopyTools implements SketchPointerTool {
  private state: CopyState = OFF
  private readonly listeners = new Set<() => void>()
  private off: (() => void)[] = []
  private lastSeq = -1
  /** The selection the ghost and the hint were made for: a change of it drops the ghost. */
  private lastIds = ''
  private lastView: unknown = null
  private requests = 0
  private panels = 0
  /** The line the ghost is for (or being asked for), and the id of that request: an answer with another id is dropped. */
  private aimedLine: string | null = null
  private previewId: string | null = null
  /** The pattern's ghost is drawn. */
  private ghost = false
  /** A pattern preview's change came while one was in flight: it is sent when that one is answered. */
  private waiting = false
  /** The id of the commit sent and not yet answered. */
  private pendingId: string | null = null
  /** Mirror: the entities sent in the message awaiting its answer. */
  private pendingMirror: string[] = []
  /** Mirror: the entities mirrored this use of the tool, and their copies: picked again they are not mirrored twice. */
  private mirrored = new Set<string>()

  constructor(private readonly deps: CopyDeps) {}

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
  readonly getState = (): CopyState => this.state

  private set(patch: Partial<CopyState>): void {
    this.state = { ...this.state, ...patch }
    this.listeners.forEach((l) => l())
  }

  /** The entities of the selection that exist in the sketch, in selection order: points, dimensions and constraints are left out. */
  private selectedIds(): string[] {
    const s = this.deps.sketch.getState()
    const entities = s.view?.sketch.entities ?? {}
    return s.selected.filter((h) => h.kind === 'entity' && h.id in entities).map((h) => h.id)
  }

  /** The hint over the view: Mirror's. A pattern says what it needs in its panel. */
  private baseHint(tool: CopyId): string | null {
    if (tool !== 'sk_mirror') return null
    return this.state.mirrorLine !== null ? MIRROR_EACH_HINT : MIRROR_LINE_HINT
  }

  /** The ghost is dropped, and an answer still on its way is no longer wanted. */
  private clearGhost(): void {
    const had = this.aimedLine !== null || this.ghost
    this.aimedLine = null
    this.previewId = null
    this.ghost = false
    this.waiting = false
    if (had) this.deps.sketch.setPreview(null)
  }

  /** The panel is put away (nothing sent); the ghost goes with it. */
  private dropPanel(): void {
    if (this.state.panel === null) return
    this.clearGhost()
    this.set({ panel: null })
    this.deps.closePanel?.()
  }

  /** The sketch's tool changed, was tapped again, the selection moved, or the sketch closed. The selection is the store's to clear, not ours. */
  private onSketch(): void {
    const s = this.deps.sketch.getState()
    const tool = s.open && isCopy(s.tool) ? s.tool : null
    const changed = tool !== this.state.tool || (tool !== null && s.toolSeq !== this.lastSeq)
    this.lastSeq = s.toolSeq
    const ids = this.selectedIds().join(',')
    // the sketch changed under the ghost (an undo, a drag): the ghost is no longer true
    const viewMoved = s.view !== this.lastView
    const moved = ids !== this.lastIds || viewMoved
    this.lastIds = ids
    this.lastView = s.view
    if (changed) {
      this.dropPanel()
      this.clearGhost()
      this.pendingId = null
      this.mirrored.clear()
      const line = this.state.mirrorLine
      this.state = { ...this.state, mirrorLine: null }
      // Mirror ends (Esc, Enter, another tool): the line it held selected is let go, as the desktop's set_tool drops the selection
      if (line !== null && s.selected.length === 1 && s.selected[0]!.kind === 'entity' && s.selected[0]!.id === line) this.deps.sketch.clearSelection()
      this.set({ tool, hint: tool ? this.baseHint(tool) : null })
      if (tool === 'sk_lpattern' || tool === 'sk_cpattern') this.openPanel(tool)
    } else if (tool === 'sk_mirror' && this.state.mirrorLine !== null && s.view !== null && !(this.state.mirrorLine in s.view.sketch.entities)) {
      // the mirror line was deleted or undone: it is picked again
      this.clearGhost()
      this.set({ mirrorLine: null, hint: MIRROR_LINE_HINT })
    } else if (this.state.panel !== null) {
      // the panel holds its own picks; a sketch that changed under it (an undo) loses the picks that are gone and is previewed again
      if (viewMoved && !this.state.panel.pending) this.sketchMovedUnderPanel()
    } else if (moved && tool !== null) {
      this.clearGhost()
      this.set({ hint: this.baseHint(tool) })
    }
  }

  /** What a Commit on `hit` would make the mirror or direction line: an entity that is a line, is not selected, with something selected. */
  private lineAt(hit: SketchHit | null): string | null {
    const view = this.deps.sketch.getState().view
    if (hit?.kind !== 'entity' || !view || view.sketch.entities[hit.id]?.type !== 'line') return null
    const ids = this.selectedIds()
    return ids.length > 0 && !ids.includes(hit.id) ? hit.id : null
  }

  /**
   * The entity a Mirror pick is on (the desktop's `_mirror_pick`): an entity, or the point entity standing on a picked point. A
   * bare end of a line is not geometry of its own: null.
   */
  private mirrorPick(hit: SketchHit | null): string | null {
    const entities = this.deps.sketch.getState().view?.sketch.entities ?? {}
    if (hit?.kind === 'entity') return hit.id in entities ? hit.id : null
    if (hit?.kind !== 'point') return null
    return Object.entries(entities).find(([, e]) => e.type === 'point' && (e as { p?: string }).p === hit.id)?.[0] ?? null
  }

  /** Mirror, the line picked: the entity a Commit on `hit` would mirror, or null (the line itself, one already mirrored, nothing). */
  private mirrorTarget(hit: SketchHit | null): string | null {
    const id = this.mirrorPick(hit)
    return id === null || id === this.state.mirrorLine || this.mirrored.has(id) ? null : id
  }

  /** Aim (Mirror): show what a Commit here would do, the copies as a ghost. One request per aimed line (or, once the line is picked, per aimed entity). */
  aim(hit: SketchHit | null): void {
    const tool = this.state.tool
    if (tool !== 'sk_mirror' || this.pendingId !== null) return
    const axis = this.state.mirrorLine
    const target = axis === null ? this.lineAt(hit) : this.mirrorTarget(hit)
    if (target === null) return this.clearGhost()
    if (target === this.aimedLine) return
    this.deps.sketch.setPreview(null)
    this.aimedLine = target
    this.previewId = `copy-preview-${++this.requests}`
    const body = axis === null ? { ids: this.selectedIds(), line: target } : { ids: [target], line: axis }
    if (!this.deps.transport.send({ type: MESSAGE[tool], id: this.previewId, ...body, preview: true })) this.clearGhost()
  }

  /** A Commit with Mirror on: the first picks the line (and mirrors what was selected), each one after mirrors what it is on. */
  private mirrorCommit(hit: SketchHit | null): true {
    const axis = this.state.mirrorLine
    if (axis === null) {
      const id = this.mirrorPick(hit)
      if (id === null) return true
      if (this.deps.sketch.getState().view?.sketch.entities[id]?.type !== 'line') {
        this.set({ hint: MIRROR_NOT_LINE })
        return true
      }
      const before = this.selectedIds().filter((i) => i !== id)
      this.set({ mirrorLine: id, hint: MIRROR_EACH_HINT })
      // the mirror line stays highlighted while the tool is on
      this.deps.sketch.setSelection([{ kind: 'entity', id }])
      if (before.length > 0) this.sendMirror(before, id)
      return true
    }
    const id = this.mirrorTarget(hit)
    if (id !== null) this.sendMirror([id], axis)
    return true
  }

  private sendMirror(ids: string[], line: string): void {
    this.pendingId = `copy-${++this.requests}`
    this.pendingMirror = ids
    if (!this.deps.transport.send({ type: MESSAGE.sk_mirror, id: this.pendingId, ids, line })) {
      this.pendingId = null
      this.set({ hint: 'The connection is down.' })
    }
  }

  /** The pointer's Commit: true when a copy tool is on and took it. */
  commit(hit: SketchHit | null, uv?: Uv | null, _pointer?: PickPointer, mmPerPx?: number): boolean {
    const tool = this.state.tool
    if (tool === null) return false
    // an answer is awaited: the view takes no picks
    if (this.pendingId !== null) return true
    if (tool === 'sk_mirror') {
      this.clearGhost()
      return this.mirrorCommit(hit)
    }
    return this.patternCommit(hit, uv ?? null, mmPerPx)
  }

  /** A Commit with a pattern's panel open: it goes into the active box (FS-78); with no box active it does nothing. */
  private patternCommit(hit: SketchHit | null, uv: Uv | null, mmPerPx?: number): true {
    const p = this.state.panel
    if (p === null || p.pending || p.active === null) return true
    const entities = this.deps.sketch.getState().view?.sketch.entities ?? {}
    if (p.active === 'ids') {
      // an entity, or the point entity standing on a picked point; a bare end of a line and empty space are nothing
      const id = this.mirrorPick(hit)
      if (id === null) return true
      if (p.target?.kind === 'line' && p.target.line === id) return this.setPicks({ note: { box: 'ids', text: ENTITY_IS_DIRECTION } })
      return this.setPicks({ ids: p.ids.includes(id) ? p.ids.filter((i) => i !== id) : [...p.ids, id], note: null })
    }
    if (uv === null) return true
    const at: Uv = [uv[0], uv[1]]
    if (p.tool === 'sk_cpattern') {
      // a point is the centre; a circle or an arc gives its own centre point; anything else the tapped position (the desktop's rule)
      const e = hit?.kind === 'entity' ? (entities[hit.id] as { type: string; c?: unknown } | undefined) : undefined
      const round = e !== undefined && (e.type === 'circle' || e.type === 'arc') && typeof e.c === 'string' ? e.c : null
      return this.setPicks({ target: { kind: 'centre', at, point: hit?.kind === 'point' ? hit.id : round }, note: null })
    }
    if (hit?.kind !== 'entity' || entities[hit.id]?.type !== 'line' || p.ids.includes(hit.id)) return this.setPicks({ note: { box: 'target', text: DIRECTION_NOT_LINE } })
    return this.setPicks({ target: { kind: 'line', line: hit.id, at, floor: patternFloor(mmPerPx ?? 0) }, note: null })
  }

  /** The panel's picks changed: the sketch's selection follows them (so they are highlighted), and the ghost is asked for again or dropped. */
  private setPicks(patch: Partial<Pick<PatternPanel, 'ids' | 'target' | 'active' | 'note'>>): true {
    const p = this.state.panel
    if (p === null) return true
    const next: PatternPanel = { ...p, ...patch }
    const picksMoved = next.ids !== p.ids || next.target !== p.target
    if (picksMoved) next.refusal = null
    this.set({ panel: next })
    if (!picksMoved) return true
    this.showPicks(next)
    if (next.ids.length === 0 || next.target === null) this.clearGhost()
    else this.askPreview()
    return true
  }

  /** The sketch's selection is the panel's picks: the entities, and the centre point or the direction line. */
  private showPicks(p: PatternPanel): void {
    const hits: SketchHit[] = p.ids.map((id) => ({ kind: 'entity', id }))
    if (p.target?.kind === 'line') hits.push({ kind: 'entity', id: p.target.line })
    else if (p.target?.kind === 'centre' && p.target.point !== null) hits.push({ kind: 'point', id: p.target.point })
    this.deps.sketch.setSelection(hits)
    this.lastIds = this.selectedIds().join(',')
  }

  /** The sketch changed under the open panel: picks that are no longer in it are let go, and the ghost is asked for again. */
  private sketchMovedUnderPanel(): void {
    const p = this.state.panel
    const data = this.deps.sketch.getState().view?.sketch
    if (p === null || !data) return
    const ids = p.ids.filter((id) => id in data.entities)
    const t = p.target
    const gone = t !== null && (t.kind === 'line' ? !(t.line in data.entities) : t.point !== null && !(t.point in data.points))
    if (ids.length !== p.ids.length || gone) this.setPicks({ ids: ids.length !== p.ids.length ? ids : p.ids, target: gone ? null : t })
    else this.askPreview()
  }

  /** A box of the panel tapped: it becomes the active one; the active one tapped again stops picking, as a feature dialog's field does. */
  readonly activate = (box: PatternBox): void => {
    const p = this.state.panel
    if (p === null || p.pending) return
    this.set({ panel: { ...p, active: p.active === box ? null : box, note: null } })
  }

  /** The cross of an entity's chip. */
  readonly removeId = (id: string): void => {
    const p = this.state.panel
    if (p === null || p.pending || !p.ids.includes(id)) return
    this.setPicks({ ids: p.ids.filter((i) => i !== id), note: null })
  }

  /** The cross of the centre's or the direction's chip. */
  readonly clearTarget = (): void => {
    const p = this.state.panel
    if (p === null || p.pending || p.target === null) return
    this.setPicks({ target: null, note: null })
  }

  /** What each entity's chip says: its kind and its number among the sketch's entities of that kind ("Line 2"). */
  idLabels(): string[] {
    const entities = this.deps.sketch.getState().view?.sketch.entities ?? {}
    const nth = new Map<string, string>()
    const seen: Record<string, number> = {}
    for (const [id, e] of Object.entries(entities)) {
      seen[e.type] = (seen[e.type] ?? 0) + 1
      nth.set(id, `${e.type.charAt(0).toUpperCase()}${e.type.slice(1).replace(/_/g, ' ')} ${seen[e.type]}`)
    }
    return (this.state.panel?.ids ?? []).map((id) => nth.get(id) ?? id)
  }

  /** What the second box's chip says: the direction line, or the centre and where it is. */
  targetLabel(): string | null {
    const t = this.state.panel?.target ?? null
    if (t === null) return null
    const data = this.deps.sketch.getState().view?.sketch
    if (t.kind === 'line') {
      const lines = Object.entries(data?.entities ?? {}).filter(([, e]) => e.type === 'line').map(([id]) => id)
      return `Line ${lines.indexOf(t.line) + 1}`
    }
    const at = (t.point !== null ? data?.points[t.point] : undefined) ?? t.at
    return `${t.point !== null ? 'Point' : 'Position'} (${formatNumber(at[0])}, ${formatNumber(at[1])})`
  }

  doubleTap(): boolean {
    return false
  }

  /** Esc with no field in focus (Desktop mode): an open panel is cancelled; true when there was one. */
  escape(): boolean {
    if (this.state.panel === null) return false
    if (!this.state.panel.pending) this.cancel()
    return true
  }

  // ------------------------------------------------------------------ the pattern panel (I14.3)

  /** A pattern chosen: its panel opens with the entities that were selected; the first empty box is the active one. */
  private openPanel(tool: PatternId): void {
    const look = PATTERN_PANEL[tool]
    const ids = this.selectedIds()
    const panel: PatternPanel = {
      tool,
      ids,
      target: null,
      active: ids.length === 0 ? 'ids' : 'target',
      note: null,
      count: { text: look.count, error: null },
      second: { text: look.opening, error: null },
      refusal: null,
      pending: false,
      seq: ++this.panels,
    }
    this.set({ hint: null, panel })
    // points and dimensions that were selected are not the pattern's: the selection is now the boxes'
    this.showPicks(panel)
    this.deps.openPanel?.(this)
  }

  /** Why a row's text cannot be sent, or null. Instances is a whole number, at least 2, when it names no variable. */
  private check(key: PatternRowKey, text: string): string | null {
    const t = text.trim()
    if (t === '') return 'Enter a value.'
    const form = checkExpression(t, this.deps.variables?.() ?? [])
    if (!form.ok) return form.error
    if (key === 'count') {
      const r = evaluateNumber(t)
      if (r.ok && (!Number.isInteger(r.value) || r.value < 2)) return 'A whole number, 2 or more.'
    }
    return null
  }

  /** A row's text changed (each key on the pad, a typed field's Enter, Tab or leaving it): marked, and previewed when both rows can be sent. */
  readonly edit = (key: PatternRowKey, text: string): void => {
    const p = this.state.panel
    if (p === null || p.pending) return
    if (p[key].text === text && p[key].error === null) return
    const row: PatternRow = { text, error: this.check(key, text) }
    this.set({ panel: { ...p, [key]: row } })
    if (row.error === null) this.askPreview()
  }

  /** Both boxes are filled and both rows can be sent: neither is marked, and the linear spacing may still be the server's to give. */
  private sendable(p: PatternPanel): boolean {
    return p.ids.length > 0 && p.target !== null && p.count.error === null && p.second.error === null
  }

  /** Accept is on: both rows hold a value the server can take, and nothing is in flight. */
  canAccept(): boolean {
    const p = this.state.panel
    return p !== null && !p.pending && this.sendable(p) && p.second.text.trim() !== ''
  }

  /** The message of the pattern with the panel's numbers; the spacing left out (and the floor sent) until the server has given one. */
  private body(p: PatternPanel, target: PatternTarget): Record<string, unknown> {
    const count = wireValue(p.count.text)
    if (target.kind === 'line') {
      const spacing = p.second.text.trim() === '' ? { floor: target.floor } : { spacing: wireValue(p.second.text) }
      return { type: MESSAGE[p.tool], ids: p.ids, line: target.line, at: target.at, count, ...spacing }
    }
    const centre = target.point !== null ? { at: target.at, point: target.point } : target.at
    return { type: MESSAGE[p.tool], ids: p.ids, centre, count, angle: wireValue(p.second.text) }
  }

  /** One preview in flight; a change while it is out waits, and only the latest is sent when the answer comes. */
  private askPreview(): void {
    const p = this.state.panel
    if (p === null || p.target === null || !this.sendable(p)) return
    if (this.previewId !== null) {
      this.waiting = true
      return
    }
    this.waiting = false
    this.previewId = `copy-preview-${++this.requests}`
    if (!this.deps.transport.send({ ...this.body(p, p.target), id: this.previewId, preview: true })) {
      this.previewId = null
      this.set({ panel: { ...p, refusal: 'The connection is down.' } })
    }
  }

  /** The panel's Accept (its button, or Enter in the last row in Desktop mode). False when it cannot be sent now. */
  readonly accept = (): boolean => {
    const p = this.state.panel
    if (p === null || p.target === null || !this.canAccept()) return false
    this.pendingId = `copy-${++this.requests}`
    this.set({ panel: { ...p, pending: true, refusal: null } })
    if (!this.deps.transport.send({ ...this.body(p, p.target), id: this.pendingId })) {
      this.pendingId = null
      this.set({ panel: { ...p, pending: false, refusal: 'The connection is down.' } })
      return false
    }
    return true
  }

  /** The pattern is given up: the selection is the entities alone (the centre or the direction is let go) and the tool is Select. */
  private leavePattern(p: PatternPanel): void {
    const s = this.deps.sketch.getState()
    if (!s.open || (s.tool !== 'sk_lpattern' && s.tool !== 'sk_cpattern')) return
    this.deps.sketch.setSelection(p.ids.map((id): SketchHit => ({ kind: 'entity', id })))
    this.deps.sketch.chooseTool('select')
  }

  /** The panel's Cancel or Esc: nothing is sent, the panel closes and the tool goes back to Select with the entities still selected. */
  readonly cancel = (): void => {
    const p = this.state.panel
    if (p === null || p.pending) return
    this.dropPanel()
    this.leavePattern(p)
  }

  /** The dialog area was closed under the panel (by the shell): as Cancel, unless Accept is out and its answer is still to come. */
  panelGone(): void {
    const p = this.state.panel
    if (p === null) return
    this.clearGhost()
    this.set({ panel: null, hint: null })
    if (!p.pending) this.leavePattern(p)
  }

  private onMessage(m: Record<string, unknown>): void {
    const id = m['id']
    if (typeof id !== 'string') return
    if (id === this.previewId) {
      const p = this.state.panel
      if (p === null) {
        // Mirror's Aim
        if (m['type'] === 'sketch.previewed') {
          this.deps.sketch.setPreview({ kind: 'copies', outlines: outlinesOf(m['outlines']) })
        } else if (m['type'] === 'error') {
          // a preview that is refused is no refusal of the user's: the ghost is simply not drawn
          this.deps.sketch.clearError()
          this.clearGhost()
        }
        return
      }
      this.previewId = null
      if (m['type'] === 'sketch.previewed') {
        this.ghost = true
        this.deps.sketch.setPreview({ kind: 'copies', outlines: outlinesOf(m['outlines']) })
        const made = m['made'] as Record<string, unknown> | undefined
        const spacing = made?.['spacing']
        // the server's opening spacing fills the row the first time
        const second = p.tool === 'sk_lpattern' && p.second.text.trim() === '' && typeof spacing === 'number' ? { text: formatNumber(spacing), error: null } : p.second
        this.set({ panel: { ...p, second, refusal: null } })
      } else if (m['type'] === 'error') {
        // the desktop shows the reason and puts the sketch back: the words under the rows, no ghost, no chip
        this.deps.sketch.clearError()
        if (this.ghost) this.deps.sketch.setPreview(null)
        this.ghost = false
        this.set({ panel: { ...p, refusal: typeof m['message'] === 'string' ? m['message'] : 'The sketch could not make that pattern.' } })
      }
      if (this.waiting) this.askPreview()
      return
    }
    if (id !== this.pendingId) return
    this.pendingId = null
    if (this.state.tool === null) return
    const p = this.state.panel
    if (m['type'] === 'error') {
      this.deps.sketch.clearError()
      const words = typeof m['message'] === 'string' ? m['message'] : 'The sketch could not copy that.'
      if (p !== null) {
        if (this.ghost) this.deps.sketch.setPreview(null)
        this.ghost = false
        this.set({ panel: { ...p, pending: false, refusal: words } })
      } else this.set({ hint: words })
    } else if (m['type'] === 'sketch.changed' && this.state.tool === 'sk_mirror' && this.state.mirrorLine !== null) {
      // Mirror stays on: the sources and their copies are not mirrored again, and the line stays the one selected
      const made = (m['made'] as { entities?: unknown } | undefined)?.entities
      for (const id of [...this.pendingMirror, ...(Array.isArray(made) ? made.filter((x): x is string => typeof x === 'string') : [])]) this.mirrored.add(id)
      this.deps.sketch.setSelection([{ kind: 'entity', id: this.state.mirrorLine }])
      this.set({ hint: MIRROR_EACH_HINT })
    } else if (m['type'] === 'sketch.changed') {
      this.dropPanel()
      this.deps.sketch.clearSelection()
      this.deps.sketch.chooseTool('select')
    }
  }
}

/** The polylines of a `sketch.previewed` answer: the ones made of well-formed points. */
export function outlinesOf(v: unknown): Uv[][] {
  if (!Array.isArray(v)) return []
  const out: Uv[][] = []
  for (const line of v) {
    if (!Array.isArray(line)) continue
    const pts = line.filter((p): p is Uv => Array.isArray(p) && p.length === 2 && Number.isFinite(p[0]) && Number.isFinite(p[1]))
    if (pts.length > 1) out.push(pts)
  }
  return out
}
