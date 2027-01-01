import { SketchDrag } from './drag'
import type { Frames } from './drag'
import type { LiveDrag } from './predict'
import type { SketchHit } from './pick'
import type { PickPointer } from '../viewport/pick'
import { rememberPlane, samePlane, stdPlaneOf } from './plane'
import type { PlaneName } from './plane'
import { constructionPlan, deletionIds } from './select'
import { isDrawTool, POLYGON_DEFAULT, SHAPE_DIMS_DEFAULT } from './tools/shapes'
import type { PolygonSettings, ShapeDims } from './tools/shapes'
import { parseSketchFrame, parseSketchView } from './wire'
import type { SketchFrame, SketchView, Uv } from './wire'

/** 2D keeps the view square to the sketch plane (one finger pans, two pan, zoom and twist); 3D orbits as the Part Studio does. */
export type SketchNav = '2d' | '3d'

/** What the sketch store needs of the live connection (ConnectionStore has it). */
export interface SketchTransport {
  send(msg: Record<string, unknown>): boolean
  /** Every `sketch.*` answer and every error for a sketch message of the Document being watched. */
  onSketch(listener: (m: Record<string, unknown>) => void): () => void
  /** The socket (re)connected: a sketch that was open is asked for again. */
  onHello(listener: () => void): () => void
  /** The connection's clock in ms, to stamp a `sketch.drag.move` (ConnectionStore.stamp); the page's clock when absent. */
  stamp?(): number
}

/** What to open: an existing sketch feature, or a new sketch on a plane reference (as a sketch's `plane` param stores it). */
export type SketchTarget = { document: string; tab: string } & ({ feature: string } | { plane: Record<string, unknown> })

/**
 * Where the pointer is in the view (CSS pixels from its top left), and where the view draws a sketch point lifted `height` mm
 * off the plane along its normal. A tool that works on what is drawn rather than on the plane (Use edge) measures with it.
 */
export interface ViewAim {
  x: number
  y: number
  toView(uv: Uv, height?: number): { x: number; y: number }
}

/** A tool that takes the pointer's Commit before the selection does (the Dimension tool, I7.11). */
export interface SketchPointerTool {
  /** A Commit on `hit` (or on nothing) at sketch point `uv`; true when the tool took it, so nothing is selected. */
  commit(hit: SketchHit | null, uv: Uv | null, pointer: PickPointer, mmPerPx?: number, at?: ViewAim): boolean
  /** The pen or the mouse Aims at `hit` or at `uv` (I7.12): the tool shows what a Commit there would do (`SketchStore.setPreview`). */
  aim?(hit: SketchHit | null, uv: Uv | null, pointer: PickPointer, mmPerPx?: number, at?: ViewAim): void
  /** The mouse's left button went down on `hit` (or on nothing) at `uv`, Desktop mode and Tablet mode alike; its Commit follows on release (F22). */
  press?(hit: SketchHit | null, uv: Uv | null, pointer: PickPointer, mmPerPx?: number, at?: ViewAim): void
  /** A double tap or double click on `hit`; true when the tool took it (the view then does not fit). */
  doubleTap(hit: SketchHit): boolean
  /** Esc (Desktop mode, I9.7): give up what the tool has half done (an open value box, the picks made); true when there was something. */
  escape?(): boolean
}

/** What the Trim, Use edge and copy tools show for the Aim: the piece of a line a Trim would remove, the model edge a Use would bring in, or the copies a Mirror would make (each an outline). All in sketch coordinates. */
export type SketchPreview =
  | { kind: 'trim'; from: Uv; to: Uv }
  | { kind: 'edge'; points: readonly Uv[] }
  /** Extend (I3.7): the stretch of a line next to the end that would move. */
  | { kind: 'extend'; points: readonly Uv[] }
  | { kind: 'copies'; outlines: readonly (readonly Uv[])[] }
  /** Offset (I3.6): the chain a pick would offset (highlighted) and the copies it would make (dashed). */
  | { kind: 'offset'; chain: readonly (readonly Uv[])[]; copies: readonly (readonly Uv[])[] }

/** The Drag handle of the Offset tool (I3.6): the pointer module asks where it is and tells it where it is dragged. */
export interface OffsetHandleSource {
  /** Where the handle sits, in sketch coordinates; null when Offset has nothing picked. */
  mark(): Uv | null
  /** The handle is dragged to this sketch point. */
  dragTo(uv: Uv): void
  /** The handle was let go (or the drag cancelled). */
  dragEnd(): void
}

export interface SketchState {
  /** No sketch is open. */
  open: boolean
  /** An open message is on its way. */
  opening: boolean
  view: SketchView | null
  nav: SketchNav
  selected: readonly SketchHit[]
  aimed: SketchHit | null
  multi: boolean
  /** The server's last refusal, in words; cleared by the next step. */
  error: string | null
  /** Bumps when the view should turn square to the plane again (Normal to). */
  faceSeq: number
  /** Bumps on every new sketch opened, so the view fits it once. */
  openSeq: number
  /** The revision a commit made, until the next open. */
  committed: number | null
  /** The tool that is on (I7.8): a strip id such as 'select', 'line', 'rectangle'; 'center_rectangle' is the Rectangle's other form. */
  tool: string
  /** Bumps when the tool is tapped again, so a shape in progress starts over. */
  toolSeq: number
  /** A Constrain tool is collecting picks: a tap adds to the selection or takes the item off it, as in Multi mode. */
  picking: boolean
  /** How many points of a shape in progress are committed (set by the drawing tools). */
  drawing: number
  /** Items of a drag in progress as they are drawn (moved points, radii, a dimension's label); null when none is dragged (I7.9). */
  live: LiveDrag | null
  /** What the tool on shows for the pen's Aim (I7.12); null when it shows nothing. */
  preview: SketchPreview | null
  /** Construction mode (F20): what the drawing tools make now is construction geometry. Off when a sketch opens and when it closes; it stays on across tools, as the desktop's does. */
  construction: boolean
  /** A short note about a key that did nothing ("Desktop only for now"), shown over the view until the tool or the selection changes (I9.7). */
  notice: string | null
  /**
   * Show constraints (F41, the desktop sketch dialog's checkbox): off, the view draws no constraint glyphs and picks none;
   * dimensions stay. A view option of this client, never part of the Document: it outlives the sketch and is stored on the device.
   */
  showConstraints: boolean
  /** The Polygon tool's sides and mode, set on its panel; kept from one sketch to the next, as a drawing tool's panel is on the desktop. */
  polygon: PolygonSettings
  /** The Slot's width and the Ellipse's minor radius when set on the pad; kept like the polygon's settings. */
  dims: ShapeDims
}

/** What a `sketch.add` made: the ids of the point of each pick and of the entities. */
export interface Made {
  points: string[]
  entities: string[]
}

const CLOSED: SketchState = { open: false, opening: false, view: null, nav: '2d', selected: [], aimed: null, multi: false, error: null, faceSeq: 0, openSeq: 0, committed: null, tool: 'select', toolSeq: 0, picking: false, drawing: 0, live: null, preview: null, construction: false, notice: null, showConstraints: true, polygon: POLYGON_DEFAULT, dims: SHAPE_DIMS_DEFAULT }

/** localStorage key holding Show constraints on this device ('0' is off; anything else, or nothing, is on). */
export const SHOW_CONSTRAINTS_KEY = 'freeshape.sketch.constraints'

function storedShowConstraints(): boolean {
  try {
    return window.localStorage.getItem(SHOW_CONSTRAINTS_KEY) !== '0'
  } catch {
    // storage blocked: constraints show, as they always did
    return true
  }
}

/** Whether the item a hit names is still in the sketch. */
const alive = (view: SketchView, h: SketchHit): boolean =>
  h.kind === 'point' ? h.id in view.sketch.points : h.kind === 'entity' ? h.id in view.sketch.entities : view.sketch.constraints.some((c) => c.id === h.id)

const same = (a: SketchHit | null, b: SketchHit | null): boolean => a === b || (a !== null && b !== null && a.kind === b.kind && a.id === b.id)

/**
 * Whether the Construct button shows pressed: with entities selected, when every one is construction (a press then makes
 * them real); with none, when construction mode is on. So the button always shows what a press will undo.
 */
export function constructionPressed(state: Pick<SketchState, 'open' | 'view' | 'selected' | 'construction'>): boolean {
  if (!state.open || !state.view) return false
  const plan = constructionPlan(state.view.sketch, state.selected)
  return plan ? !plan.value : state.construction
}

/** The words for what is selected: "1 point", "2 points, 1 line", "Nothing selected". */
export function selectionText(items: readonly SketchHit[]): string {
  if (items.length === 0) return 'Nothing selected'
  const names: Record<SketchHit['kind'], [string, string]> = { point: ['point', 'points'], entity: ['item', 'items'], dimension: ['dimension', 'dimensions'], constraint: ['constraint', 'constraints'] }
  const parts: string[] = []
  for (const kind of ['point', 'entity', 'dimension', 'constraint'] as const) {
    const n = items.filter((i) => i.kind === kind).length
    if (n > 0) parts.push(`${n} ${names[kind][n === 1 ? 0 : 1]}`)
  }
  return parts.join(', ')
}

/** How the solve stands, for the status chip: "3 items free", "Fully defined", "2 conflicting". */
export function statusText(view: SketchView): { text: string; tone: 'free' | 'defined' | 'conflicting' } {
  const all = Object.values(view.status.entities)
  const bad = all.filter((s) => s === 'conflicting').length + Object.values(view.status.constraints).filter((s) => s === 'conflicting').length
  if (bad > 0) return { text: `${bad} conflicting`, tone: 'conflicting' }
  const free = all.filter((s) => s === 'free').length
  if (free > 0) return { text: `${free} ${free === 1 ? 'item' : 'items'} free`, tone: 'free' }
  return { text: all.length > 0 ? 'Fully defined' : 'Empty', tone: 'defined' }
}

/**
 * The client side of a sketch session (I7.3): sends sketch.open, takes in the answers, and keeps what the view draws and
 * what is selected in it. The sketch itself lives on the server; every change comes back as a whole sketch plus its
 * solve status. One per page, for the sketch this client has open.
 */
export class SketchStore {
  private state: SketchState = { ...CLOSED, showConstraints: storedShowConstraints() }
  private readonly listeners = new Set<() => void>()
  private off: (() => void)[] = []
  /** The frame, the model edges and their revision as the server last gave them: a `sketch.changed` carries none of the three. */
  private frame: SketchFrame | null = null
  /** The tool that takes Commits first, if one is on (set by the tool itself). */
  pointerTool: SketchPointerTool | null = null
  /** The Offset tool's Drag handle, while the tool is attached (set by the tool itself). */
  offsetHandle: OffsetHandleSource | null = null
  /** More tools that take Commits and Aims first (Trim, Fillet and Use edge, I7.12); each takes them only while it is the tool on. */
  private readonly extraTools = new Set<SketchPointerTool>()
  /** The `sketch.add` messages sent and not yet answered, oldest first. The server answers a client's messages in order. */
  private adds: ((made: Made | null) => void)[] = []
  /** Moving by dragging (I7.9). */
  readonly drag: SketchDrag

  constructor(
    private readonly transport: SketchTransport,
    frames?: Frames,
  ) {
    this.drag = new SketchDrag(transport, this, frames)
    this.attach()
  }

  /** Add a tool to those that take the pointer first; returns the way to remove it. */
  addPointerTool(tool: SketchPointerTool): () => void {
    this.extraTools.add(tool)
    return () => void this.extraTools.delete(tool)
  }
  private get tools(): SketchPointerTool[] {
    return [...(this.pointerTool ? [this.pointerTool] : []), ...this.extraTools]
  }
  /** The pointer's Commit goes to the tools in turn; true when one took it, so nothing is selected. */
  commitTools(hit: SketchHit | null, uv: Uv | null, pointer: PickPointer, mmPerPx?: number, at?: ViewAim): boolean {
    return this.tools.some((t) => t.commit(hit, uv, pointer, mmPerPx, at))
  }
  pressTools(hit: SketchHit | null, uv: Uv | null, pointer: PickPointer, mmPerPx?: number, at?: ViewAim): void {
    for (const t of this.tools) t.press?.(hit, uv, pointer, mmPerPx, at)
  }
  doubleTapTools(hit: SketchHit): boolean {
    return this.tools.some((t) => t.doubleTap(hit))
  }
  aimTools(hit: SketchHit | null, uv: Uv | null, pointer: PickPointer, mmPerPx?: number, at?: ViewAim): void {
    for (const t of this.tools) t.aim?.(hit, uv, pointer, mmPerPx, at)
  }
  setPreview(preview: SketchPreview | null): void {
    const now = this.state.preview
    if (now === preview) return
    if (now !== null && preview !== null && JSON.stringify(now) === JSON.stringify(preview)) return
    this.set({ preview })
  }

  /** Listen to the connection (done by the constructor; call it again after `detach`, as React's strict mode does). */
  attach(): void {
    if (this.off.length > 0) return
    const heard = (m: Record<string, unknown>): void => {
      this.onMessage(m)
      // after the store: a drag that goes on is drawn over the sketch the message brought
      this.drag.onMessage(m)
    }
    this.off = [this.transport.onSketch(heard), this.transport.onHello(() => this.state.open && this.transport.send({ type: 'sketch.state' }))]
  }

  /** Stop listening to the connection. */
  detach(): void {
    this.drag.drop()
    for (const f of this.off) f()
    this.off = []
  }

  readonly subscribe = (listener: () => void): (() => void) => {
    this.listeners.add(listener)
    return () => this.listeners.delete(listener)
  }
  readonly getState = (): SketchState => this.state

  private set(patch: Partial<SketchState>): void {
    // a note stays until the tool or the selection moves
    const moved = this.state.notice !== null && !('notice' in patch) && ('tool' in patch || 'toolSeq' in patch || 'selected' in patch)
    this.state = { ...this.state, ...patch, ...(moved ? { notice: null } : {}) }
    this.listeners.forEach((l) => l())
  }

  /** Open an existing sketch or a new one. The answer is `sketch.opened`. */
  open(target: SketchTarget): void {
    if (this.state.open || this.state.opening) return
    this.set({ opening: true, error: null })
    if (!this.transport.send({ type: 'sketch.open', ...target })) this.set({ opening: false, error: 'The connection is down.' })
  }
  /**
   * The open sketch was taken from this client (`claim.lost`, I4.3): it is closed here without a word to the server, which has
   * handed it over already. A claim for another feature leaves it as it is. Returns whether it closed a sketch.
   */
  lost(tab: string, feature: string): boolean {
    const v = this.state.view
    if (!this.state.open || v === null || v.tab !== tab || v.feature !== feature) return false
    this.drag.drop()
    this.frame = null
    this.settleAdds(null, true)
    this.set({ ...CLOSED, showConstraints: this.state.showConstraints, polygon: this.state.polygon, dims: this.state.dims, openSeq: this.state.openSeq, faceSeq: this.state.faceSeq })
    return true
  }
  commit(): void {
    if (this.state.open) this.transport.send({ type: 'sketch.commit' })
  }
  cancel(): void {
    if (this.state.open) this.transport.send({ type: 'sketch.cancel' })
  }
  /** What the drawing tools offer a spline in progress: stop it where it is, and take back its last point. Set by DrawTools while it is mounted; returns the way to unset them. */
  private shapeHooks: { finish: () => void; undoPoint: () => boolean } | null = null
  setShapeHooks(hooks: { finish: () => void; undoPoint: () => boolean }): () => void {
    this.shapeHooks = hooks
    return () => {
      if (this.shapeHooks === hooks) this.shapeHooks = null
    }
  }
  /** Finish the spline in progress as an open spline (the panel's Finish). */
  finishShape(): void {
    this.shapeHooks?.finish()
  }
  /** Undo: inside a spline in progress it takes back the last point; otherwise it is the sketch's own undo step. */
  undo(): void {
    if (this.state.open && this.state.tool === 'spline' && this.state.drawing > 0 && this.shapeHooks?.undoPoint()) return
    if (this.state.open && this.state.view?.canUndo) this.transport.send({ type: 'sketch.undo' })
  }
  redo(): void {
    if (this.state.open && this.state.view?.canRedo) this.transport.send({ type: 'sketch.redo' })
  }
  /** Change the polygon's sides or mode; the next polygon drawn takes them. */
  setPolygon(patch: Partial<PolygonSettings>): void {
    const polygon = { ...this.state.polygon, ...patch }
    if (polygon.sides !== this.state.polygon.sides || polygon.mode !== this.state.polygon.mode) this.set({ polygon })
  }
  /** Set or clear (null) the Slot's width or the Ellipse's minor radius; the next slot or ellipse takes it. */
  setDims(patch: Partial<ShapeDims>): void {
    const dims = { ...this.state.dims, ...patch }
    if (dims.width !== this.state.dims.width || dims.minor !== this.state.dims.minor) this.set({ dims })
  }
  /**
   * Move the open sketch to a default plane (FS-78). What is drawn keeps its sketch coordinates and so goes with the plane.
   * It is one step of the session: Undo puts the plane back, and Cancel asks before it drops it. The answer is a `sketch.state`
   * with the new plane and its frame; a refusal (the sketch uses a model edge) shows as any other.
   */
  setPlane(name: PlaneName): void {
    if (!this.state.open || !this.state.view || stdPlaneOf(this.state.view.plane) === name) return
    if (!this.transport.send({ type: 'sketch.plane', plane: { kind: 'std', name } })) this.set({ error: 'The connection is down.' })
  }
  /** Drop the refusal on show (a tool that shows it itself, as the Dimension pad does). */
  clearError(): void {
    if (this.state.error !== null) this.set({ error: null })
  }
  /** Ask for the whole sketch again. */
  refresh(): void {
    if (this.state.open) this.transport.send({ type: 'sketch.state' })
  }

  setNav(nav: SketchNav): void {
    if (!this.state.open || nav === this.state.nav) return
    // back to 2D turns the view square to the plane again
    this.set(nav === '2d' ? { nav, faceSeq: this.state.faceSeq + 1 } : { nav })
  }
  /**
   * Show or hide the constraint glyphs (F41). Hiding them drops any constraint from the selection and the Aim, since nothing
   * on screen stands for it any more. The choice is stored for this device; a storage that throws is ignored (it then lasts
   * for the session). Works with no sketch open too.
   */
  setShowConstraints(on: boolean): void {
    if (on === this.state.showConstraints) return
    try {
      window.localStorage.setItem(SHOW_CONSTRAINTS_KEY, on ? '1' : '0')
    } catch {
      // keep the choice in memory only
    }
    const s = this.state
    const drop = !on && s.selected.some((h) => h.kind === 'constraint')
    this.set({ showConstraints: on, ...(drop ? { selected: s.selected.filter((h) => h.kind !== 'constraint') } : {}), ...(!on && s.aimed?.kind === 'constraint' ? { aimed: null } : {}) })
  }
  /** Turn the view square to the plane; the mode stays. */
  normalTo(): void {
    if (this.state.open) this.set({ faceSeq: this.state.faceSeq + 1 })
  }

  aim(hit: SketchHit | null): void {
    if (!same(this.state.aimed, hit)) this.set({ aimed: hit })
  }
  /** Commit on an item (or on nothing): single mode replaces the selection, Multi mode toggles the item. */
  select(hit: SketchHit | null): void {
    const now = this.state.selected
    let next: readonly SketchHit[]
    if (hit === null) next = this.state.multi || this.state.picking ? now : []
    else if (this.state.multi || this.state.picking) next = now.some((i) => same(i, hit)) ? now.filter((i) => !same(i, hit)) : [...now, hit]
    else next = [hit]
    if (next !== now) this.set({ selected: next })
  }
  setSelection(items: readonly SketchHit[]): void {
    this.set({ selected: items })
  }
  clearSelection(): void {
    if (this.state.selected.length > 0) this.set({ selected: [] })
  }
  setPicking(on: boolean): void {
    if (on !== this.state.picking) this.set({ picking: on })
  }
  setMulti(on: boolean): void {
    this.set({ multi: on })
  }

  /** Send a `sketch.add` (the body: shape, picks, constraints ...). Resolves with what it made, or null when it was refused or the sketch is not open. */
  add(body: Record<string, unknown>): Promise<Made | null> {
    if (!this.state.open) return Promise.resolve(null)
    return new Promise((resolve) => {
      if (!this.transport.send({ type: 'sketch.add', ...body })) return resolve(null)
      this.adds.push(resolve)
    })
  }
  /**
   * Choose a tool from the strip, the Desktop toolbar or the quick menu. Delete and Construct act on the selection and change
   * no tool (I7.9). A tool that is already on is put away: the tool goes back to Select and the shape in progress, the
   * dimension's picks or a Constrain tool's picks are dropped (F20). Select chosen with Select on does nothing but tell the
   * tools to start over, so it also ends a Constrain tool's pick mode. Choosing a drawing tool drops the selection, as the
   * desktop's set_tool does, so Construct then has no selection to act on and sets the mode.
   */
  chooseTool(id: string): void {
    if (!this.state.open) return
    if (id === 'delete') return this.deleteSelected()
    if (id === 'construct') return this.toggleConstruction()
    const now = this.state.tool
    if (now === id && id !== 'select') return this.leaveTool()
    if (now !== id) return this.set({ tool: id, toolSeq: this.state.toolSeq + 1, drawing: 0, ...(isDrawTool(id) && this.state.selected.length > 0 ? { selected: [] } : {}) })
    this.set({ toolSeq: this.state.toolSeq + 1, drawing: 0 })
  }
  /**
   * A tool key (I9.7). The desktop's set_tool: the tool chosen drops the selection, and a tool already on starts over (the shape in
   * progress is given up and the tool stays on), where the same BUTTON pressed again goes back to Select (`chooseTool`).
   */
  keyTool(id: string): void {
    if (!this.state.open) return
    if (this.state.tool === id) this.set({ toolSeq: this.state.toolSeq + 1, drawing: 0, selected: [] })
    else {
      this.chooseTool(id)
      this.clearSelection()
    }
  }
  /** Esc's give-up step for the tools that hold picks of their own (the Dimension tool): true when one had something to drop. */
  escapeTools(): boolean {
    return this.tools.some((t) => t.escape?.() === true)
  }
  /** Ctrl+A: every item of the sketch is selected, as the desktop selects its entities. */
  selectAll(): void {
    const view = this.state.view
    if (this.state.open && view) this.set({ selected: Object.keys(view.sketch.entities).map((id): SketchHit => ({ kind: 'entity', id })) })
  }
  /** Say why a key did nothing, over the view. */
  showNotice(text: string): void {
    if (this.state.open) this.set({ notice: text })
  }
  /** Back to Select with whatever the tool had in progress given up. The same step as the second Esc, and the first when nothing is in progress. */
  private leaveTool(): void {
    this.set({ tool: 'select', toolSeq: this.state.toolSeq + 1, drawing: 0 })
  }
  /**
   * End the shape in progress without adding anything: a chained line stops where it is, a rectangle half placed is dropped.
   * The tool stays on. True when there was a shape to end.
   */
  endShape(): boolean {
    if (!this.state.open || this.state.drawing === 0) return false
    this.set({ toolSeq: this.state.toolSeq + 1, drawing: 0 })
    return true
  }
  /**
   * Esc, as the desktop sketcher takes it (freeshape/ui/sketcher.py `escape`): the first press ends the shape in progress, the
   * next leaves the drawing tool for Select, and with Select on it clears the selection. True when it did something.
   */
  stepBack(): boolean {
    const s = this.state
    if (!s.open) return false
    if (this.endShape()) return true
    if (s.tool !== 'select') {
      this.leaveTool()
      return true
    }
    if (s.selected.length > 0) {
      this.clearSelection()
      return true
    }
    return false
  }
  /**
   * Cancel whatever is going on and leave Select on, by Esc's own steps (`stepBack`) repeated until they have nothing left to end
   * (the quick menu's Select, F19). The selection is kept. The tool counter is bumped last: the constraint tools' pick mode
   * watches it and leaves.
   */
  toSelect(): void {
    if (!this.state.open) return
    while ((this.state.drawing !== 0 || this.state.tool !== 'select') && this.stepBack()) continue
    this.set({ toolSeq: this.state.toolSeq + 1 })
  }
  setDrawing(n: number): void {
    if (n !== this.state.drawing) this.set({ drawing: n })
  }

  /** Draw items of a drag where the pointer or the solve has them; null when the drag is over. */
  setLive(live: LiveDrag | null): void {
    if (live !== null || this.state.live !== null) this.set({ live })
  }

  /** Delete what is selected, and what depends on it (the server's rule); the selection is empty at once. */
  deleteSelected(): void {
    if (!this.state.open) return
    const ids = deletionIds(this.state.selected)
    if (ids.length === 0) return
    if (this.transport.send({ type: 'sketch.delete', ids })) this.set({ selected: [] })
  }

  /**
   * Construct, as the desktop's toggle_construction (Q): with entities selected, make them construction, or real again when they
   * all are (the selection stays, so a second press reverses it); with none, turn construction mode on or off. A selection of
   * points or dimensions only has no entity to flag, so it sets the mode too. Also the command the sketch's Q key will call.
   */
  toggleConstruction(): void {
    const view = this.state.view
    if (!this.state.open || !view) return
    const plan = constructionPlan(view.sketch, this.state.selected)
    if (plan) this.transport.send({ type: 'sketch.construction', ids: plan.ids, value: plan.value })
    else this.set({ construction: !this.state.construction })
  }

  private settleAdds(made: Made | null, all = false): void {
    const list = all ? this.adds.splice(0) : this.adds.splice(0, 1)
    for (const r of list) r(made)
  }

  private onMessage(m: Record<string, unknown>): void {
    switch (m['type']) {
      case 'sketch.opened':
      case 'sketch.state': {
        const view = parseSketchView(m, this.frame ?? undefined)
        if (!view) return
        this.frame = { frame: view.frame, edges: view.edges, revision: view.revision }
        const fresh = !this.state.open
        // FS-78: the sketch moved to another plane (`setPlane`, or an undo or redo across one: the plane change is a step of
        // the session, and the server answers each with the whole state). The view faces and fits it as it does a sketch
        // just opened, and a shape in progress starts over; the tool and the mode stay.
        const moved = !fresh && !samePlane(view.plane, this.state.view?.plane ?? null)
        // a new sketch on a default plane is where the next new sketch starts
        const std = view.feature === null ? stdPlaneOf(view.plane) : null
        if (std !== null && (fresh || moved)) rememberPlane(std)
        this.set({
          open: true,
          opening: false,
          view,
          error: null,
          live: null,
          ...(fresh ? { nav: '2d' as const, selected: [], aimed: null, multi: false, openSeq: this.state.openSeq + 1, faceSeq: this.state.faceSeq + 1, committed: null } : {}),
          // an undo may have removed what was selected
          ...(fresh ? {} : { selected: this.state.selected.filter((h) => alive(view, h)) }),
          ...(moved ? { aimed: null, preview: null, openSeq: this.state.openSeq + 1, faceSeq: this.state.faceSeq + 1 } : {}),
        })
        return
      }
      case 'sketch.frame': {
        // FS-78: the model under the sketch was rebuilt. The frame, the edges and their revision are replaced together, so
        // a pick is never made from one list and stamped with another's revision. The edge under the pointer came from the
        // old list and is dropped; the sketch, the selection, the tool and a drag in progress stay as they are.
        const now = this.state.view
        const got = parseSketchFrame(m)
        if (!got || !this.state.open || !now || got.document !== now.document || got.tab !== now.tab) return
        this.frame = { frame: got.frame, edges: got.edges, revision: got.revision }
        this.set({ view: { ...now, ...this.frame }, ...(this.state.preview?.kind === 'edge' ? { preview: null } : {}) })
        return
      }
      case 'sketch.constrained':
      case 'sketch.changed': {
        // a refused constraint changes nothing; an accepted one is a whole sketch like any step's answer
        if (m['type'] === 'sketch.constrained' && m['accepted'] === false) return
        const view = parseSketchView(m, this.frame ?? undefined)
        if (!view || !this.state.open) return
        // an item the step removed is no longer selected
        this.set({ view, error: null, selected: this.state.selected.filter((h) => alive(view, h)), aimed: null, live: null, preview: null })
        const made = m['made']
        if (typeof made === 'object' && made !== null) {
          const o = made as Record<string, unknown>
          const ids = (v: unknown): string[] => (Array.isArray(v) ? v.filter((x): x is string => typeof x === 'string') : [])
          this.settleAdds({ points: ids(o['points']), entities: ids(o['entities']) })
        }
        return
      }
      case 'sketch.committed':
        this.frame = null
        this.settleAdds(null, true)
        this.set({ ...CLOSED, showConstraints: this.state.showConstraints, polygon: this.state.polygon, dims: this.state.dims, openSeq: this.state.openSeq, faceSeq: this.state.faceSeq, committed: typeof m['revision'] === 'number' ? m['revision'] : null })
        return
      case 'sketch.cancelled':
        this.frame = null
        this.settleAdds(null, true)
        this.set({ ...CLOSED, showConstraints: this.state.showConstraints, polygon: this.state.polygon, dims: this.state.dims, openSeq: this.state.openSeq, faceSeq: this.state.faceSeq })
        return
      case 'claimed':
        // another client holds the sketch (I4.1): nothing opened, and the claims view says why, so this is no error
        this.set({ opening: false })
        return
      case 'error':
        if (m['for'] === 'sketch.add') this.settleAdds(null)
        this.set({ opening: false, live: null, error: typeof m['message'] === 'string' ? m['message'] : 'The sketch could not do that.' })
        return
    }
  }
}
