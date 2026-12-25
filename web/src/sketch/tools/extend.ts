import type { SketchHit } from '../pick'
import type { SketchPointerTool, SketchStore, SketchTransport } from '../store'
import type { SketchData, Uv } from '../wire'

export interface ExtendState {
  /** Extend is the sketch's tool. */
  on: boolean
  hint: string | null
}

const OFF: ExtendState = { on: false, hint: null }
const HINT = 'Extend: aim near the end of a line you want longer, then lift. The end nearer the pen moves to the next curve it meets.'
/** The part of the line, from the moving end, that Aim marks. */
const MARK = 0.25

export interface ExtendDeps {
  sketch: SketchStore
  transport: SketchTransport
}

/** The end of line `id` nearer to `uv` and the stretch of the line next to it, or null when `id` is not a line of the sketch. */
export function extendEnd(sk: SketchData, id: string, uv: Uv): { end: 'p1' | 'p2'; from: Uv; to: Uv } | null {
  const e = sk.entities[id]
  if (!e || e.type !== 'line' || e.p1 === undefined || e.p2 === undefined) return null
  const a = sk.points[e.p1]
  const b = sk.points[e.p2]
  if (!a || !b) return null
  const near1 = Math.hypot(uv[0] - a[0], uv[1] - a[1]) <= Math.hypot(uv[0] - b[0], uv[1] - b[1])
  const [tip, other] = near1 ? [a, b] : [b, a]
  return { end: near1 ? 'p1' : 'p2', from: tip, to: [tip[0] + (other[0] - tip[0]) * MARK, tip[1] + (other[1] - tip[1]) * MARK] }
}

/**
 * Extend (card I3.7): a line is lengthened at one end to the nearest curve beyond it. Aim marks the end that would move (the
 * one nearer the pen); the Commit on release sends sketch.extend {line, end}. A line with nothing to reach is refused by the
 * server and the tool says so. The tool stays on for the next line.
 */
export class ExtendTools implements SketchPointerTool {
  private state: ExtendState = OFF
  private readonly listeners = new Set<() => void>()
  private off: (() => void)[] = []
  private lastSeq = -1

  constructor(private readonly deps: ExtendDeps) {}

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
  readonly getState = (): ExtendState => this.state

  private set(patch: Partial<ExtendState>): void {
    this.state = { ...this.state, ...patch }
    this.listeners.forEach((l) => l())
  }

  private onSketch(): void {
    const s = this.deps.sketch.getState()
    const on = s.open && s.tool === 'extend'
    const changed = on !== this.state.on || (on && s.toolSeq !== this.lastSeq)
    this.lastSeq = s.toolSeq
    if (!changed) return
    this.deps.sketch.clearSelection()
    this.deps.sketch.setPreview(null)
    this.set({ on, hint: on ? HINT : null })
  }

  /** Aim: mark the end a Commit here would move. */
  aim(hit: SketchHit | null, uv: Uv | null): void {
    if (!this.state.on) return
    const view = this.deps.sketch.getState().view
    const got = view && uv && hit?.kind === 'entity' ? extendEnd(view.sketch, hit.id, uv) : null
    this.deps.sketch.setPreview(got ? { kind: 'extend', points: [got.from, got.to] } : null)
  }

  /** The pointer's Commit (the lift): the line under it is extended at its nearer end. */
  commit(hit: SketchHit | null, uv: Uv | null): boolean {
    if (!this.state.on) return false
    const view = this.deps.sketch.getState().view
    if (!view) return true
    this.deps.sketch.setPreview(null)
    const got = hit?.kind === 'entity' && uv ? extendEnd(view.sketch, hit.id, uv) : null
    if (!hit || !got) return this.say('Aim at a line, near the end that should reach further.')
    if (!this.deps.transport.send({ type: 'sketch.extend', line: hit.id, end: got.end })) return this.say('The connection is down.')
    this.set({ hint: HINT })
    return true
  }

  doubleTap(): boolean {
    return false
  }

  private say(hint: string): true {
    this.set({ hint })
    return true
  }

  private onMessage(m: Record<string, unknown>): void {
    if (this.state.on && m['type'] === 'error' && m['for'] === 'sketch.extend') {
      // the words are the server's; the chip over the view shows them too
      this.say(typeof m['message'] === 'string' ? m['message'] : 'Nothing lies beyond that end to reach.')
    }
  }
}
