import type { DragTarget } from './select'
import type { SketchStore, SketchTransport } from './store'
import type { Uv } from './wire'
import { aheadOfServer, applyLive, carryOn, eased, gapBetween, isRecord, mmPerPx, parseFollow, predict, radiiOf, shifted, visible } from './predict'
import type { LiveDrag, Offset, Solved } from './predict'

/** A press that moves farther than this many CSS pixels drags the item under it (the pen); less is an Aim. Settled on the browser probe. */
export const DRAG_THRESHOLD = 6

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
  /** It has been drawn on the move: what follows eases from there. */
  drawn: boolean
  /** It ends with the sketch put back as it was. */
  cancelled: boolean
}

/** The page's animation frames (a test hands in its own). */
export interface Frames {
  request(step: () => void): number
  cancel(id: number): void
}
const PAGE_FRAMES: Frames = { request: (step) => requestAnimationFrame(step), cancel: (id) => cancelAnimationFrame(id) }

/**
 * A drag in the open sketch (I7.9): `sketch.drag.begin`, a `sketch.drag.move` for every pointer move, `sketch.drag.end`.
 * The server answers each move with the solved sketch (a move replaced by a later one gets no answer) and with how it
 * goes on from there. What is drawn is always a solved sketch carried on to the pointer that way, never the dragged item
 * alone at the pointer: that pulled a rectangle's corner out of square between answers (FS-78). A dimension's label is
 * the exception: it moves the label alone, with one `sketch.dimension.set` at the end and no solve.
 *
 * An answer, and the sketch that closes the drag, replace what the drawing is aimed at. Where that leaves a gap to what is
 * on screen, the gap is closed over the next frames, at most EASE_STEP_PX in each (I5.1).
 */
export class SketchDrag {
  /** The drags the server has not closed, oldest first: one may begin before the last one's end is answered. */
  private drags: Drag[] = []
  /** What the last draw put on screen, the whole sketch; null when this draws nothing. */
  private shown: LiveDrag | null = null
  /** What is left to ease: the drawing is this far from where it is aimed. */
  private offset: Offset | null = null
  /** The animation frame asked for, while something is easing. */
  private frame: number | null = null
  /** Sketch millimetres under a pixel of the view now, as the last drag measures it. */
  private scale: () => number | null = () => null

  constructor(
    private readonly transport: SketchTransport,
    private readonly store: SketchStore,
    private readonly frames: Frames = PAGE_FRAMES,
  ) {}

  /** Forget every drag: the store has stopped listening. */
  drop(): void {
    this.drags = []
    if (this.shown) this.store.setLive(null)
    this.rest()
  }

  /** Ease nothing: what is on screen is no longer this drag's, or is where it belongs. */
  private rest(): void {
    if (this.frame !== null) this.frames.cancel(this.frame)
    this.frame = null
    this.offset = null
    this.shown = null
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

  /** Start dragging `target` from the sketch point `at`; `labelAt` is a dimension label's centre now; `scale` measures the millimetres under a pixel (without it nothing eases). False when a drag is on or the connection is down. */
  begin(target: DragTarget, at: Uv, labelAt: Uv | null = null, scale: () => number | null = () => null): boolean {
    if (this.active || !this.store.getState().open) return false
    if (target.kind !== 'dimension') {
      const body = target.kind === 'point' ? { point: target.id } : { entity: target.id }
      if (!this.transport.send({ type: 'sketch.drag.begin', ...body, at })) return false
    }
    this.scale = scale
    if (target.kind === 'dimension' && this.offset) {
      // a label drag draws the label alone: what the last drag had left to ease is made whole first
      this.offset = null
      this.draw()
    }
    this.drags.push({ target, start: at, at, origin: labelAt, moved: false, begun: false, ended: false, unsent: false, solved: null, drawn: false, cancelled: false })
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
    d.cancelled = cancel
    d.unsent = !this.transport.send(cancel ? { type: 'sketch.drag.end', cancel: true } : { type: 'sketch.drag.end' })
  }

  /**
   * Where the whole sketch is to be drawn now: the server's, with each open drag laid over it in turn, as far as it is known
   * where they go. A second drag may begin before the first one's end is answered, and it goes on from there.
   */
  private aim(): LiveDrag | null {
    const sketch = this.store.getState().view?.sketch
    if (!sketch) return null
    let to: LiveDrag = { points: sketch.points, radii: radiiOf(sketch), labels: {} }
    for (const d of this.drags) {
      if (!d.moved) break
      const base = applyLive(sketch, to)
      // before the server's first word only what plain ties move with the item can be drawn right; the rest waits for it
      const step = d.solved ? carryOn(d.solved, d.at) : d.target.kind === 'dimension' ? predict(base, d.target, d.start, d.at, d.origin) : aheadOfServer(base, d.target, d.start, d.at)
      if (step === null) break
      d.drawn = true
      to = { points: { ...to.points, ...step.points }, radii: { ...to.radii, ...step.radii }, labels: { ...to.labels, ...step.labels } }
    }
    return to
  }

  /** Draw the open drags, and what is still easing. */
  private draw(): void {
    const to = this.aim()
    if (to === null) return this.rest()
    if (!this.offset && !this.drags.some((d) => d.drawn)) {
      // the sketch itself is right
      if (this.shown) this.store.setLive(null)
      return this.rest()
    }
    this.shown = this.offset ? shifted(to, this.offset) : to
    this.store.setLive(this.shown)
    // asked for after the view has asked for its own frame, so each step is drawn before the next is taken
    if (this.offset && this.frame === null) this.frame = this.frames.request(() => this.ease())
  }

  /** One frame of easing. */
  private ease(): void {
    this.frame = null
    // something else draws over the sketch now
    if (this.store.getState().live !== this.shown) return this.rest()
    if (this.offset) this.offset = eased(this.offset, this.scale())
    this.draw()
  }

  /** The drawing has a new aim: leave it where it is on screen and ease to it from there. */
  private settle(): void {
    const to = this.aim()
    this.offset = this.shown && to ? visible(gapBetween(this.shown, to), this.scale()) : null
    this.draw()
  }

  /** An answer about drag `d`. When nothing of it was on screen yet there is nothing to ease from: it is drawn at once. */
  private answered(d: Drag, solved: Solved): void {
    const seen = d.drawn
    d.begun = true
    d.solved = solved
    if (seen) this.settle()
    else this.draw()
  }

  /** A `sketch.*` answer, after the store has taken it in (SketchStore.attach). */
  onMessage(m: Record<string, unknown>): void {
    const d = this.drags[0]
    switch (m['type']) {
      case 'sketch.drag.begun': {
        const sketch = this.store.getState().view?.sketch
        if (!d || d.begun || d.target.kind === 'dimension' || !sketch) return
        this.answered(d, { points: sketch.points, radii: radiiOf(sketch), at: d.start, follow: parseFollow(m['follow']) })
        return
      }
      case 'sketch.drag.moved': {
        const { points, radii, at } = m
        if (!d || d.target.kind === 'dimension' || !isRecord(points) || !isRecord(radii)) return
        this.answered(d, { points: points as Record<string, Uv>, radii: radii as Record<string, number>, at: Array.isArray(at) ? (at as unknown as Uv) : d.at, follow: parseFollow(m['follow']) })
        return
      }
      case 'sketch.changed':
        if (d?.ended && d.begun) {
          this.drags.shift()
          if (!d.cancelled) return this.settle()
        }
        // the answer to a step sent before the drag began does not end it
        this.redraw()
        return
      case 'sketch.constrained':
        if (m['accepted'] !== false) this.redraw()
        return
      case 'sketch.state':
        // the connection is back. The server kept a drag it had begun: it goes on, or its end is sent now
        if (!d?.begun || (d.ended && !d.unsent)) this.drags = []
        else {
          this.drags = [d]
          if (d.unsent) d.unsent = !this.transport.send({ type: 'sketch.drag.end' })
        }
        this.redraw()
        return
      case 'sketch.opened':
      case 'sketch.cancelled':
      case 'sketch.committed':
        this.drags = []
        this.rest()
        return
      case 'error':
        // a refused begin; the errors of the moves and the end that followed it are not about the next drag
        if (d && (m['for'] === 'sketch.drag.begin' ? !d.begun : d.begun && typeof m['for'] === 'string' && m['for'].startsWith('sketch.drag.'))) this.drags.shift()
        this.redraw()
        return
    }
  }

  /** The sketch was replaced, or the drawing cleared, by something other than a drag's answer: nothing eases, the open drags are drawn again. */
  private redraw(): void {
    this.rest()
    this.draw()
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
      if (at === null || (pr.target.kind === 'dimension' && label === null) || !this.store.drag.begin(pr.target, at, label, () => mmPerPx((u, v) => this.view.uvAt(u, v), this.last.x, this.last.y))) {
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
