import type { DragTarget } from './select'
import type { SketchStore, SketchTransport } from './store'
import type { SketchConstraint, SketchData, Uv } from './wire'

/** A press that moves farther than this many CSS pixels drags the item under it (the pen); less is an Aim. Settled on the browser probe. */
export const DRAG_THRESHOLD = 6

/** Where the items of a drag are drawn: moved points, circle radii and dimension labels, over the sketch the server holds. */
export interface LiveDrag {
  points: Readonly<Record<string, Uv>>
  radii: Readonly<Record<string, number>>
  /** A dimension's label position (sketch coordinates), while its label is dragged. */
  labels: Readonly<Record<string, Uv>>
  /** Constraints drawn over the sketch's own and held by no one: the Dimension tool's preview of the dimension being placed (F22). */
  extra?: readonly SketchConstraint[]
}

/** The sketch as a drag shows it: `live` laid over `data`. Returns `data` itself when there is nothing to lay over. */
export function applyLive(data: SketchData, live: LiveDrag | null): SketchData {
  if (live === null) return data
  const points = { ...data.points }
  for (const [id, p] of Object.entries(live.points)) if (id in points) points[id] = p
  const entities = { ...data.entities }
  for (const [id, r] of Object.entries(live.radii)) if (entities[id]) entities[id] = { ...entities[id]!, r }
  // a placed label sits where the drag put it: no anchor, so geometry that moves with it does not shift it again
  const constraints = data.constraints.map((c) => {
    const at = live.labels[c.id]
    if (!at) return c
    const placed: typeof c = { ...c, pos: at }
    delete placed.pos_anchor
    return placed
  })
  return { points, entities, constraints: live.extra ? [...constraints, ...live.extra] : constraints }
}

/** The points an entity is moved by, as freeshape/sketch.py entity_points has them. */
function entityPoints(data: SketchData, id: string): string[] {
  const e = data.entities[id]
  if (!e) return []
  return [e.p1, e.p2, e.c, e.p].filter((p): p is string => typeof p === 'string')
}

/** A radius or diameter dimension, or an equal, fixes the radius of circle `id` (sketch_drag.py _radius_held). */
function radiusHeld(data: SketchData, id: string): boolean {
  return data.constraints.some((c) => ['radius', 'diameter', 'equal'].includes(c.type) && c.refs.includes(id))
}

/** Where the dragged items are when the pointer is at `at` and the drag began at `start`: the server's rule (sketch_drag.py _goal) without the solve. */
export function predict(data: SketchData, target: DragTarget, start: Uv, at: Uv, origin: Uv | null = null): LiveDrag {
  const dx = at[0] - start[0]
  const dy = at[1] - start[1]
  const none = { points: {}, radii: {}, labels: {} }
  if (target.kind === 'point') {
    const p = data.points[target.id]
    return p ? { ...none, points: { [target.id]: [p[0] + dx, p[1] + dy] } } : none
  }
  if (target.kind === 'dimension') return origin ? { ...none, labels: { [target.id]: [origin[0] + dx, origin[1] + dy] } } : none
  const e = data.entities[target.id]
  if (!e) return none
  if (e.type === 'circle') {
    const c = data.points[e.c ?? '']
    // a held radius cannot follow the rim: the circle moves whole, as the server solves it
    if (c && radiusHeld(data, target.id)) return { ...none, points: { [e.c ?? '']: [c[0] + dx, c[1] + dy] } }
    // the rim follows the pointer by how far it has gone from the centre since the press (sketch_drag.py _goal)
    const grown = c ? Math.hypot(at[0] - c[0], at[1] - c[1]) - Math.hypot(start[0] - c[0], start[1] - c[1]) : 0
    return c ? { ...none, radii: { [target.id]: Math.max((e.r ?? 0) + grown, 1e-3) } } : none
  }
  const points: Record<string, Uv> = {}
  for (const id of entityPoints(data, target.id)) {
    const p = data.points[id]
    if (p && id !== 'origin') points[id] = [p[0] + dx, p[1] + dy]
  }
  return { ...none, points }
}

/** How the sketch moves with the pointer from an answer on (sketch_session.py drag_move): mm per mm of the pointer's x and y. */
export interface Follow {
  /** [du/dx, dv/dx, du/dy, dv/dy] of each point that moves. */
  points: Readonly<Record<string, readonly number[]>>
  /** [dr/dx, dr/dy] of each circle whose radius changes. */
  radii: Readonly<Record<string, readonly number[]>>
}

/** The last place the server solved: the sketch there, the pointer it was solved for, and how it goes on. */
interface Solved {
  points: Readonly<Record<string, Uv>>
  radii: Readonly<Record<string, number>>
  at: Uv
  follow: Follow
}

const isRecord = (v: unknown): v is Record<string, unknown> => typeof v === 'object' && v !== null

function parseFollow(v: unknown): Follow {
  const part = (x: unknown): Record<string, readonly number[]> => (isRecord(x) ? (x as Record<string, readonly number[]>) : {})
  return isRecord(v) ? { points: part(v['points']), radii: part(v['radii']) } : { points: {}, radii: {} }
}

/** The solved sketch carried on to the pointer at `at`. Everything moves together, so it keeps its constraints on the way. */
export function carryOn(s: Solved, at: Uv): LiveDrag {
  const dx = at[0] - s.at[0]
  const dy = at[1] - s.at[1]
  const points: Record<string, Uv> = { ...s.points }
  const radii: Record<string, number> = { ...s.radii }
  for (const [id, f] of Object.entries(s.follow.points)) {
    const p = points[id]
    if (p) points[id] = [p[0] + f[0]! * dx + f[2]! * dy, p[1] + f[1]! * dx + f[3]! * dy]
  }
  for (const [id, f] of Object.entries(s.follow.radii)) if (radii[id] !== undefined) radii[id] = Math.max(radii[id] + f[0]! * dx + f[1]! * dy, 1e-3)
  return { points, radii, labels: {} }
}

/** Nothing constrains the target or what is drawn from its points, so `predict` is exact without the server. */
function unconstrained(data: SketchData, target: DragTarget): boolean {
  const pts = target.kind === 'point' ? [target.id] : entityPoints(data, target.id)
  const near = new Set([target.id, ...pts])
  for (const id of Object.keys(data.entities)) if (entityPoints(data, id).some((p) => pts.includes(p))) near.add(id)
  // an arc's ends share its radius, which is a constraint of its own
  return ![...near].some((id) => data.entities[id]?.type === 'arc') && !data.constraints.some((c) => c.refs.some((r) => near.has(r)))
}

interface Drag {
  target: DragTarget
  start: Uv
  at: Uv
  /** A dimension's label centre when the drag began. */
  origin: Uv | null
  moved: boolean
  /** The server has taken the drag on (`sketch.drag.begun`). */
  begun: boolean
  /** The pointer has let go: only the server's `sketch.changed` closes the drag. */
  ended: boolean
  /** The end did not go out (the connection was down): it is sent when the sketch is back. */
  unsent: boolean
  solved: Solved | null
}

/**
 * A drag in the open sketch (I7.9): `sketch.drag.begin`, a `sketch.drag.move` for every pointer move, `sketch.drag.end`.
 * The server answers each move with the solved sketch (a move replaced by a later one gets no answer) and with how it
 * goes on from there. What is drawn is always a solved sketch carried on to the pointer that way, never the dragged item
 * alone at the pointer: that pulled a rectangle's corner out of square between answers (FS-78). A dimension's label is
 * the exception: it moves the label alone, with one `sketch.dimension.set` at the end and no solve.
 */
export class SketchDrag {
  /** The drags the server has not closed, oldest first: one may begin before the last one's end is answered. */
  private drags: Drag[] = []

  constructor(
    private readonly transport: SketchTransport,
    private readonly store: SketchStore,
  ) {}

  /** Forget every drag: the store has stopped listening. */
  drop(): void {
    this.drags = []
  }

  /** The drag the pointer holds. */
  private get held(): Drag | null {
    const d = this.drags.at(-1)
    return d && !d.ended ? d : null
  }

  /** A pointer holds a drag. */
  get active(): boolean {
    return this.held !== null
  }

  /** Start dragging `target` from the sketch point `at`; `labelAt` is a dimension label's centre now. False when a drag is on or the connection is down. */
  begin(target: DragTarget, at: Uv, labelAt: Uv | null = null): boolean {
    if (this.active || !this.store.getState().open) return false
    if (target.kind !== 'dimension') {
      const body = target.kind === 'point' ? { point: target.id } : { entity: target.id }
      if (!this.transport.send({ type: 'sketch.drag.begin', ...body, at })) return false
    }
    this.drags.push({ target, start: at, at, origin: labelAt, moved: false, begun: false, ended: false, unsent: false, solved: null })
    this.store.aim(null)
    return true
  }

  move(at: Uv): void {
    const d = this.held
    if (d === null || this.store.getState().view === null) return
    d.at = at
    d.moved = true
    this.draw()
    if (d.target.kind !== 'dimension') this.transport.send({ type: 'sketch.drag.move', at, t: this.transport.stamp?.() ?? performance.now() })
  }

  end(cancel = false): void {
    const d = this.held
    if (d === null) return
    if (d.target.kind === 'dimension') {
      this.drags.pop()
      if (!cancel && d.moved) {
        // the label stays where it was dropped until the server's answer redraws the sketch with it
        this.transport.send({ type: 'sketch.dimension.set', constraint: d.target.id, pos: [d.at[0] - d.start[0] + (d.origin?.[0] ?? 0), d.at[1] - d.start[1] + (d.origin?.[1] ?? 0)] })
      } else this.store.setLive(null)
      return
    }
    d.ended = true
    d.unsent = !this.transport.send(cancel ? { type: 'sketch.drag.end', cancel: true } : { type: 'sketch.drag.end' })
  }

  /** Draw the oldest open drag. */
  private draw(): void {
    const d = this.drags[0]
    const sketch = this.store.getState().view?.sketch
    if (!d?.moved || !sketch) return
    if (d.solved) this.store.setLive(carryOn(d.solved, d.at))
    // before the server's first word only what is free can be drawn right; the rest waits for it
    else if (d.target.kind === 'dimension' || unconstrained(sketch, d.target)) this.store.setLive(predict(sketch, d.target, d.start, d.at, d.origin))
  }

  /** The oldest drag is over. */
  private close(): void {
    this.drags.shift()
    this.draw()
  }

  /** A `sketch.*` answer, after the store has taken it in (SketchStore.attach). */
  onMessage(m: Record<string, unknown>): void {
    const d = this.drags[0]
    if (!d) return
    switch (m['type']) {
      case 'sketch.drag.begun': {
        const sketch = this.store.getState().view?.sketch
        if (d.begun || d.target.kind === 'dimension' || !sketch) return
        d.begun = true
        const radii = Object.fromEntries(Object.entries(sketch.entities).flatMap(([id, e]) => (typeof e.r === 'number' ? [[id, e.r]] : [])))
        d.solved = { points: sketch.points, radii, at: d.start, follow: parseFollow(m['follow']) }
        this.draw()
        return
      }
      case 'sketch.drag.moved': {
        const { points, radii, at } = m
        if (d.target.kind === 'dimension' || !isRecord(points) || !isRecord(radii)) return
        d.begun = true
        d.solved = { points: points as Record<string, Uv>, radii: radii as Record<string, number>, at: Array.isArray(at) ? (at as unknown as Uv) : d.at, follow: parseFollow(m['follow']) }
        this.draw()
        return
      }
      case 'sketch.changed':
        // the answer to a step sent before the drag began does not end it
        if (d.ended && d.begun) this.close()
        else this.draw()
        return
      case 'sketch.state':
        // the connection is back. The server kept a drag it had begun: it goes on, or its end is sent now
        if (!d.begun || (d.ended && !d.unsent)) {
          this.drags = []
          return
        }
        this.drags = [d]
        if (d.unsent) d.unsent = !this.transport.send({ type: 'sketch.drag.end' })
        this.draw()
        return
      case 'sketch.opened':
      case 'sketch.cancelled':
      case 'sketch.committed':
        this.drags = []
        return
      case 'error':
        // a refused begin; the errors of the moves and the end that followed it are not about the next drag
        if (m['for'] === 'sketch.drag.begin' ? !d.begun : d.begun && typeof m['for'] === 'string' && m['for'].startsWith('sketch.drag.')) {
          this.store.setLive(null)
          this.close()
        }
        return
    }
  }
}

/** What a pointer's drag needs of the view it happens in. */
export interface DragView {
  /** The sketch point under a view position (CSS pixels), or null when the view looks along the plane. */
  uvAt(x: number, y: number): Uv | null
  /** The centre of a dimension's label in sketch coordinates now, or null. */
  labelUv(id: string): Uv | null
}

/**
 * One pointer's press on a movable item, from the press to the lift. It waits until the pointer has moved more than
 * `threshold` pixels from the press and only then begins the drag (at the sketch point of the press, so the item does not
 * jump); a press that stays inside is no drag, and the owner treats it as an Aim or a tap. Used by the pen's direct drag
 * and by the Drag handle.
 */
export class PointerDrag {
  private press: { target: DragTarget; x: number; y: number; threshold: number } | null = null
  private dragging = false
  private last = { x: NaN, y: NaN }

  constructor(
    private readonly store: SketchStore,
    private readonly view: DragView,
  ) {}

  /** A press on `target`; a drag is already on (or none can start): false. */
  arm(target: DragTarget, x: number, y: number, threshold = DRAG_THRESHOLD): boolean {
    if (this.press !== null || this.store.drag.active) return false
    this.press = { target, x, y, threshold }
    this.dragging = false
    return true
  }

  /** Armed and not lifted yet. */
  get armed(): boolean {
    return this.press !== null
  }
  /** The pointer has gone far enough: the item follows it. */
  get active(): boolean {
    return this.dragging
  }

  move(x: number, y: number): void {
    const pr = this.press
    if (pr === null) return
    if (!this.dragging) {
      if (Math.hypot(x - pr.x, y - pr.y) <= pr.threshold) return
      const at = this.view.uvAt(pr.x, pr.y)
      const label = pr.target.kind === 'dimension' ? this.view.labelUv(pr.target.id) : null
      if (at === null || (pr.target.kind === 'dimension' && label === null) || !this.store.drag.begin(pr.target, at, label)) {
        this.press = null
        return
      }
      this.dragging = true
    }
    this.last = { x, y }
    const uv = this.view.uvAt(x, y)
    if (uv !== null) this.store.drag.move(uv)
  }

  /** The pointer lifted: true when a drag was on (and is ended). */
  release(x: number, y: number): boolean {
    // the lift usually lands where the last move did
    if (this.dragging && (x !== this.last.x || y !== this.last.y)) this.move(x, y)
    return this.finish()
  }

  /** The pointer was taken away (a palm, a system gesture): the item stays where it had got to, and Undo takes it back. */
  cancel(): void {
    this.finish()
  }

  private finish(): boolean {
    const was = this.dragging
    if (was) this.store.drag.end()
    this.press = null
    this.dragging = false
    return was
  }
}
