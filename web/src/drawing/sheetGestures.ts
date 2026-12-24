/**
 * Touch, pen and mouse on the sheet viewer (card I4.2). One finger (or a mouse drag) pans, two fingers pinch-zoom
 * and pan by their middle, the wheel zooms at the pointer; a short press that did not move is a tap, and a second
 * tap close in time and place is a double tap. The pen taps but never pans, as in the 3D view. While a tool takes the pen
 * (`pen.active()`), the pen and the mouse go to it whole (press, move, lift) and never tap or pan; fingers still do both.
 */
export interface SheetGestureHandler {
  pan(dx: number, dy: number): void
  /** Zoom by `factor` about the view point (`x`, `y`). */
  zoom(factor: number, x: number, y: number): void
  tap(x: number, y: number): void
  doubleTap(x: number, y: number): void
  /** The drawing tool that takes the pen and the mouse while it is on (card I4.5). Positions are view pixels. */
  pen?: {
    active(): boolean
    down(x: number, y: number): void
    move(x: number, y: number): void
    /** The pen lifted at (`x`, `y`) in the view. */
    up(x: number, y: number): void
    cancel(): void
  }
}

/** A pen that lifts further than this outside the view (CSS px) cancels what it was aiming, as in the sketch. */
export const OUTSIDE_MARGIN = 40

/** A press moves this far (pixels) before it pans: less is still a tap. */
export const TAP_SLOP = { touch: 10, pen: 6, mouse: 4 } as const
/** A tap is shorter than this, ms. */
export const TAP_MS = 600
/** Two taps this close in time (ms) and place (pixels) are a double tap. */
export const DOUBLE_TAP_MS = 400
export const DOUBLE_TAP_PX = 30

interface Contact {
  kind: string
  x0: number
  y0: number
  x: number
  y: number
  t0: number
}

export class SheetGestures {
  private readonly contacts = new Map<number, Contact>()
  private panning = false
  /** The pointer a tool has, while one is down. */
  private penId: number | null = null
  private multi = false
  private lastTap: { x: number; y: number; t: number } | null = null
  private readonly off: (() => void)[] = []

  constructor(
    private readonly el: HTMLElement,
    private readonly handler: SheetGestureHandler,
    private readonly now: () => number = () => performance.now(),
  ) {
    const on = <K extends keyof HTMLElementEventMap>(type: K, fn: (e: HTMLElementEventMap[K]) => void, opts?: AddEventListenerOptions) => {
      el.addEventListener(type, fn, opts)
      this.off.push(() => el.removeEventListener(type, fn, opts))
    }
    on('pointerdown', (e) => this.down(e))
    on('pointermove', (e) => this.move(e))
    on('pointerup', (e) => this.up(e, false))
    on('pointercancel', (e) => this.up(e, true))
    on('wheel', (e) => this.wheel(e), { passive: false })
  }

  dispose(): void {
    for (const f of this.off) f()
    this.off.length = 0
    this.contacts.clear()
  }

  private local(e: { clientX: number; clientY: number }): [number, number] {
    const r = this.el.getBoundingClientRect()
    return [e.clientX - r.left, e.clientY - r.top]
  }

  private down(e: PointerEvent): void {
    if (e.pointerType === 'mouse' && e.button !== 0) return
    e.preventDefault()
    try {
      this.el.setPointerCapture(e.pointerId)
    } catch {
      // a pointer the browser does not know (a test's synthetic one) cannot be captured; its events still come here
    }
    const [x, y] = this.local(e)
    if (e.pointerType !== 'touch' && this.penId === null && this.handler.pen?.active()) {
      this.penId = e.pointerId
      this.handler.pen.down(x, y)
      return
    }
    this.contacts.set(e.pointerId, { kind: e.pointerType, x0: x, y0: y, x, y, t0: this.now() })
    if (this.contacts.size > 1) this.multi = true
  }

  private move(e: PointerEvent): void {
    if (e.pointerId === this.penId) {
      const [x, y] = this.local(e)
      this.handler.pen?.move(x, y)
      return
    }
    const c = this.contacts.get(e.pointerId)
    if (!c) return
    const [x, y] = this.local(e)
    if (this.contacts.size === 1) {
      if (c.kind !== 'pen' && !this.panning && Math.hypot(x - c.x0, y - c.y0) > slopOf(c.kind)) {
        // the pan starts from the press, so the paper stays under the finger
        this.panning = true
        c.x = c.x0
        c.y = c.y0
      }
      if (this.panning) this.handler.pan(x - c.x, y - c.y)
      c.x = x
      c.y = y
      return
    }
    const [a, b] = [...this.contacts.values()]
    const other = a === c ? b! : a!
    if (c.kind !== 'touch' || other.kind !== 'touch') {
      c.x = x
      c.y = y
      return
    }
    const d0 = Math.hypot(c.x - other.x, c.y - other.y)
    const m0 = [(c.x + other.x) / 2, (c.y + other.y) / 2]
    c.x = x
    c.y = y
    const d1 = Math.hypot(c.x - other.x, c.y - other.y)
    const m1 = [(c.x + other.x) / 2, (c.y + other.y) / 2]
    this.handler.pan(m1[0]! - m0[0]!, m1[1]! - m0[1]!)
    if (d0 > 1 && d1 > 1) this.handler.zoom(d1 / d0, m1[0]!, m1[1]!)
  }

  private up(e: PointerEvent, cancelled: boolean): void {
    if (e.pointerId === this.penId) {
      this.penId = null
      const [x, y] = this.local(e)
      const r = this.el.getBoundingClientRect()
      const outside = x < -OUTSIDE_MARGIN || y < -OUTSIDE_MARGIN || x > r.width + OUTSIDE_MARGIN || y > r.height + OUTSIDE_MARGIN
      if (cancelled || outside) this.handler.pen?.cancel()
      else this.handler.pen?.up(x, y)
      return
    }
    const c = this.contacts.get(e.pointerId)
    if (!c) return
    this.contacts.delete(e.pointerId)
    const [x, y] = this.local(e)
    const t = this.now()
    const tapped = !cancelled && !this.multi && !this.panning && Math.hypot(x - c.x0, y - c.y0) <= slopOf(c.kind) && t - c.t0 < TAP_MS
    if (this.contacts.size === 0) {
      this.multi = false
      this.panning = false
    }
    if (!tapped) return
    this.handler.tap(c.x0, c.y0)
    const last = this.lastTap
    if (last !== null && t - last.t < DOUBLE_TAP_MS && Math.hypot(c.x0 - last.x, c.y0 - last.y) < DOUBLE_TAP_PX) {
      this.lastTap = null
      this.handler.doubleTap(c.x0, c.y0)
    } else {
      this.lastTap = { x: c.x0, y: c.y0, t }
    }
  }

  private wheel(e: WheelEvent): void {
    e.preventDefault()
    const [x, y] = this.local(e)
    const dy = e.deltaMode === 1 ? e.deltaY * 16 : e.deltaY
    this.handler.zoom(Math.exp(-dy * 0.0015), x, y)
  }
}

function slopOf(kind: string): number {
  return kind === 'touch' ? TAP_SLOP.touch : kind === 'pen' ? TAP_SLOP.pen : TAP_SLOP.mouse
}
