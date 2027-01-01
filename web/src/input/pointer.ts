import type { Vector3 } from 'three'
import type { ViewCamera } from '../viewport/camera'
import { HOVER_ANY_PEN_ID, HOVER_IDLE_MS, HOVER_WITH_FINGERS, isPenHoverEnd, isPenHoverMove } from './penHover'

/** What the pointer module needs from the viewport it steers. */
export interface NavHost {
  readonly view: ViewCamera
  /** The model point under a view position (CSS pixels from the canvas top left), or null when nothing is there. */
  pickPoint(x: number, y: number): Vector3 | null
  /** Middle of the model: the orbit pivot when a touch misses it. */
  modelCentre(): Vector3
  /** Fit the model to the view. */
  fit(): void
  requestRender(): void
}

/** A pen sample in view coordinates (CSS pixels from the canvas top left). */
export interface PenPoint {
  x: number
  y: number
  pressure: number
  pointerId: number
  /** Shift was held (read from the pointer event; Desktop mode: a click or box adds, a manipulator drag does not snap). */
  shift?: boolean
  /** Ctrl (or Cmd) was held. */
  ctrl?: boolean
}

/** A selection box being dragged with the mouse (Desktop mode): from the press (`x0`, `y0`) to the pointer now, CSS pixels from the view's top left. */
export interface BoxDrag {
  x0: number
  y0: number
  x1: number
  y1: number
}

/** A left drag in Desktop mode turns into a selection box once it has moved more than this (|dx| + |dy|, pixels; the desktop's `_moved`). */
export const BOX_SLOP = 3
/**
 * A pen press turns into a selection box once it is this far from where it went down (pixels, straight line). More than
 * HOLD_SLOP, so a press still being timed for a hold never becomes a box, and more than the 6 px that starts a sketch
 * drag: a pen that only settles onto its target after touching down stays an Aim.
 */
export const PEN_BOX_SLOP = 12
/**
 * A pen's box whose diagonal is under this (pixels) is small: while it is, the item under the pen keeps its Aim highlight,
 * and a lift over an item Commits on that item as a plain Aim does, with no box selection. It keeps hold and steer: the
 * pen lands beside a target, steers onto it and lifts. The diagonal is how far the pen is from where it went down, the
 * same measure as the slop. The value is a first guess and has not been tried with a real Pencil.
 */
export const PEN_BOX_SMALL = 40

/** Whether a pen's box is small (see PEN_BOX_SMALL). */
export const isSmallBox = (b: BoxDrag): boolean => Math.hypot(b.x1 - b.x0, b.y1 - b.y0) < PEN_BOX_SMALL

/**
 * What a later card does with the pen: it Aims while the pen is down and Commits on release. The pointer module
 * hands these over and never lets the pen navigate. Set with `PointerModule.setPenHandler`.
 */
export interface PenHandler {
  /** The mouse's left button went down (before its first `aim`, which a hover also sends). */
  press?(p: PenPoint): void
  aim(p: PenPoint): void
  commit(p: PenPoint): void
  cancel(): void
  /** The mouse's right button was pressed and released without moving (a right click, not an orbit); only the mouse handler is asked. */
  secondary?(p: PenPoint): void
  /**
   * The mouse's left button (Desktop mode only) went down and has moved past BOX_SLOP, or the pen (both modes) went down
   * and has moved past PEN_BOX_SLOP; `origin` is where it went down. Return true to draw a selection box (the module
   * then sends `boxMove` for every move and `boxEnd` or `boxCancel`, and no more `aim` or `commit` for this press);
   * false, or no method, keeps the press an Aim that Commits on release, as before. The pen's handler refuses a press
   * that began on an item, so an Aim that starts on geometry is never a box. While the pen's box is small (`isSmallBox`)
   * its handler keeps the Aim on the item under the pen (`x1`, `y1`), and a lift there Commits on that item instead.
   */
  boxStart?(p: PenPoint, origin: { x: number; y: number }): boolean
  boxMove?(box: BoxDrag): void
  /**
   * The button was released or the pen lifted: select what the box holds. `additive` when Shift or Ctrl was held at a
   * mouse release; the pen always sends false, and its handler adds by Multi mode instead.
   */
  boxEnd?(box: BoxDrag, additive: boolean): void
  boxCancel?(): void
  /**
   * Desktop mode, the mouse only (I9.14, the desktop's `mouseDoubleClickEvent`): the left button went down a second time close
   * to the first click. The second press then neither Aims, Commits nor starts a box. Only a handler with this method gets it.
   */
  doubleClick?(p: PenPoint): void
  /**
   * The pen is held above the view with nothing down (card I1.2; what counts is in `src/input/penHover.ts`). Sent at most
   * once per animation frame, with the latest sample. Never sent while the pen is down, while a Drag handle or the hold menu
   * has a pointer, or while a finger is down. Only a handler with this method gets it, and only the pen's handler is asked.
   */
  hover?(p: PenPoint): void
  /**
   * The hover is over: sent once after the last `hover`, when the pen goes down, leaves the view or is cancelled, when a
   * finger lands, when HOVER_IDLE_MS pass with no hover move, or when this handler leaves the pen's slot. Never sent
   * without a `hover` before it.
   */
  hoverEnd?(): void
}

/**
 * What the pointer module tells the selection about a finger tap. `tap` is a Commit on the item under the tap, at
 * once. `undoTap` takes the last tap back: it is called when the next tap turns out to be the second of a double tap
 * (which fits the view and selects nothing).
 */
export interface TapHandler {
  tap(x: number, y: number): void
  undoTap(): void
  /** Called after `undoTap` for a double tap; return true when the handler used it, and the view does not fit. */
  doubleTap?(x: number, y: number): boolean
}

/**
 * A Drag handle drawn over the view (a drag arrow, an Assembly gizmo). It gets the press before selection and
 * navigation: `press` returns true when the press lands on a handle, and the pointer is then the handle's until it
 * lifts (`move`, then `release`, or `cancel`). Set with `PointerModule.setHandleHandler`.
 */
export interface HandleHandler {
  /** `pointer` is the kind of pointer that pressed; a handler may size its hit area by it. */
  press(p: PenPoint, pointer?: 'pen' | 'mouse' | 'touch'): boolean
  move(p: PenPoint): void
  release(p: PenPoint): void
  cancel(): void
  /**
   * A pen or left mouse press that landed on no handle (`from`) has moved past the slop and is at `now`: for the pen the
   * slop of a tap (TAP_SLOP, in a straight line, as for a finger's tap and a handle's drag), for the mouse BOX_SLOP, where
   * its selection box would start. Return true to take the pointer (an Assembly drags the part under the press, FS-78):
   * the press's Aim is cancelled, no selection box starts, and the pointer is the handle's until it lifts (`move`, then
   * `release`, or `cancel`). Asked once for a press, before a selection box is; never for a finger, which navigates.
   */
  takeDrag?(from: PenPoint, now: PenPoint, pointer: 'pen' | 'mouse'): boolean
}


/**
 * A press that stays within HOLD_SLOP pixels for HOLD_TIME ms is a hold (the sketch quick menu, I7.8). `open` is asked when
 * the time is up and returns true when the handler takes the press: the pointer is then the handler's until it lifts
 * (`move`, then `release`, or `cancel`), and its release places and selects nothing. While `isOpen` is true a press anywhere
 * on the view is for `dismiss` alone. Pen and finger hold; the mouse does not. Set with `PointerModule.setHoldHandler`.
 */
export interface HoldHandler {
  open(x: number, y: number, pointer: 'pen' | 'touch'): boolean
  move(p: PenPoint): void
  release(p: PenPoint): void
  cancel(): void
  isOpen(): boolean
  dismiss(): void
}

/**
 * Ruler mode (card I12.6): the handlers that stand in for selection while a Canvas is being calibrated. The pen's Aim and
 * Commit on release, the mouse's hover, press and click, a finger tap and a Drag handle (an end of the line) go to the ruler
 * instead of the selection; navigation is unchanged (a finger orbits, two fingers pan, zoom and roll, the mouse's right
 * and middle buttons orbit and pan). The `mouse` handler has no `doubleClick`, so two clicks close together are two clicks
 * here (a double click exists only for a handler that has the method), and the `tap` handler takes the second of two quick taps
 * as a tap (its `doubleTap` returns true, its `undoTap` does nothing), so no double tap fits the view.
 */
export interface RulerHandlers {
  pen: PenHandler
  mouse: PenHandler
  tap: TapHandler
  handle: HandleHandler
}

export const HOLD_TIME = 400
export const HOLD_SLOP = 10

/** A two-finger twist smaller than this (radians, 4.5 degrees) rolls nothing, so a pinch does not turn the view. */
export const TWIST_DEAD_ZONE = (4.5 * Math.PI) / 180
/** A tap is a touch that lasts less than this (ms) and moves no more than TAP_SLOP pixels: the one finger gesture that selects. */
const TAP_TIME = 250
export const TAP_SLOP = 10
/** Two taps within this time (ms) and distance (px) make a double tap. */
const DOUBLE_TAP_TIME = 400
const DOUBLE_TAP_DISTANCE = 40
/** A mouse double click: the second press within this many ms and pixels of the first click's release (Qt's 400 ms; its distance is a few pixels). */
const DOUBLE_CLICK_TIME = 400
const DOUBLE_CLICK_DISTANCE = 6
/** Wheel zoom: factor per pixel of wheel travel. */
const WHEEL_RATE = 0.0015
const LINE_PIXELS = 16

interface Touch {
  x: number
  y: number
}

type Mode =
  | { kind: 'idle' }
  | { kind: 'orbit'; id: number; pivot: Vector3 }
  | { kind: 'pan'; id: number }
  | { kind: 'two'; ids: [number, number]; mid: Touch; spacing: number; angle: number; twist: number; rolled: number }
  /** After a two-finger gesture, the finger left down does nothing until every finger is up. */
  | { kind: 'settling' }

const twistRoll = (twist: number, dead: number): number => Math.sign(twist) * Math.max(0, Math.abs(twist) - dead)
const wrap = (a: number): number => (a > Math.PI ? a - 2 * Math.PI : a < -Math.PI ? a + 2 * Math.PI : a)

/**
 * The one place that listens to Pointer Events on the view. It tells pen, finger and mouse apart by pointerType.
 * Fingers navigate (one orbits, two pan, zoom and roll, a double tap fits); the mouse navigates Onshape style
 * (right drag orbits, middle drag pans, the wheel zooms at the cursor); the pen never navigates and goes to the
 * pen handler: it Aims and Commits on release, and a drag that began on empty space draws a selection box (FS-78). Every pointer down is captured, because WebKit captures a finger implicitly but not the pen.
 * Nothing else adds pointer, touch or mouse listeners to the canvas. The browser's own long-press (selection, callout,
 * context menu) is kept off by `src/input/surface.ts` and the touch-action rules in shell.css.
 */
export class PointerModule {
  private readonly touches = new Map<number, Touch>()
  private mode: Mode = { kind: 'idle' }
  private pen: PenHandler | null = null
  private mousePick: PenHandler | null = null
  private tapHandler: TapHandler | null = null
  private handle: HandleHandler | null = null
  /** The pen or left mouse press a Drag handle may still take once it moves (`HandleHandler.takeDrag`). */
  private grabFrom: { id: number; p: PenPoint; asked: boolean } | null = null
  /** The pointer that holds a Drag handle. */
  private handleId: number | null = null
  private penId: number | null = null
  private mouseId: number | null = null
  /** The mouse's left button, held: it Aims and Commits as the pen does. */
  private mouseSelectId: number | null = null
  /** Where the right button went down: a release this close to it is a right click. */
  private rightDown: { x: number; y: number } | null = null
  private last: Touch = { x: 0, y: 0 }
  /** The single touch being watched for a tap, and the last completed tap. */
  private tapping: { id: number; x: number; y: number; t: number } | null = null
  private lastTap: { x: number; y: number; t: number } | null = null
  private cancelled = false
  /** A planar view (a sketch in 2D): one finger and the right mouse button pan instead of orbit, and a twist turns the view at once. */
  private planar = false
  private hold: HoldHandler | null = null
  /** The press being timed for a hold, and the pointer a hold took (a ring is open under it). */
  private holding: { id: number; x: number; y: number; kind: 'pen' | 'touch'; timer: ReturnType<typeof setTimeout> } | null = null
  private held: number | null = null
  /** Presses that closed an open hold: they do nothing else. */
  private readonly swallowed = new Set<number>()
  /** Desktop mode (I9.9): a left drag of the mouse may draw a selection box. Pen, finger and Tablet mode are unchanged by it. */
  private desktopMode = false
  /** The mouse's left press in Desktop mode: where it went down, whether it became a box, or was refused one. */
  private leftPress: { x: number; y: number; box: boolean; refused: boolean; double?: boolean } | null = null
  /** The pen's press: where it went down, whether it became a box, was refused one, or had its box cancelled by Escape (`dead`: it does nothing more). */
  private penPress: { x: number; y: number; box: boolean; refused: boolean; dead: boolean } | null = null
  /** The last plain left click of the mouse in Desktop mode (where and when it was released), for a double click. */
  private lastClick: { x: number; y: number; t: number } | null = null
  private cursorAt: ((p: { x: number; y: number } | null) => void) | null = null
  /** Ruler mode (I12.6): what it installed and the handlers it took the place of. */
  private ruled: { on: RulerHandlers; saved: { pen: PenHandler | null; mouse: PenHandler | null; tap: TapHandler | null; handle: HandleHandler | null } } | null = null
  /** Pen hover (I1.2): whether a `hover` was sent since the last `hoverEnd`, and from which pen id. */
  private hovering: number | null = null
  /** The latest hover sample, waiting for the animation frame that sends it (one `hover` per frame, the latest wins). */
  private hoverNext: PenPoint | null = null
  private hoverFrame: number | null = null
  /** Ends the hover when no hover move has come for HOVER_IDLE_MS (no `pointerleave` when the pen lifts out of range). */
  private hoverIdle: ReturnType<typeof setTimeout> | null = null

  constructor(
    private readonly el: HTMLElement,
    private readonly host: NavHost,
  ) {
    el.addEventListener('pointerdown', this.onDown)
    el.addEventListener('pointermove', this.onMove)
    el.addEventListener('pointerup', this.onUp)
    el.addEventListener('pointercancel', this.onCancel)
    el.addEventListener('pointerleave', this.onLeave)
    el.addEventListener('wheel', this.onWheel, { passive: false })
  }

  setPenHandler(handler: PenHandler | null): void {
    this.cancelPenBox()
    // a hover belongs to the handler that was sent it: it ends there, and the new handler starts with none
    this.endHover()
    this.pen = handler
  }

  /**
   * Ends a box the pen is drawing, with the handler that started it, and makes the rest of that press do nothing. Call it
   * before anything puts another handler in the pen's slot: the box is the old handler's to take away, and its lift
   * must not reach the new one.
   */
  private cancelPenBox(): void {
    const press = this.penPress
    if (!press?.box) return
    press.box = false
    press.dead = true
    window.removeEventListener('keydown', this.onBoxKey, true)
    this.pen?.boxCancel?.()
  }

  /**
   * The pen draws a box. A finger that lands meanwhile does nothing while it stays down (no navigation, no tap, no hold
   * menu, no Drag handle), and a finger that was already navigating stops (`quietTouches`). A finger that already held
   * a Drag handle or the hold menu when the box opened keeps it: `handleId` and `held` are left alone.
   */
  private get penBoxOpen(): boolean {
    return this.penPress?.box === true
  }

  /** A box has just opened: a finger already down stops navigating, is no longer a tap, and is no longer timed for a hold. */
  private quietTouches(): void {
    this.tapping = null
    if (this.holding?.kind === 'touch') this.clearHold()
    if (this.touches.size > 0) this.mode = { kind: 'settling' }
  }

  /** The mouse Aims by hovering (and while the left button is down), and Commits when the left button is released. */
  setMouseHandler(handler: PenHandler | null): void {
    this.mousePick = handler
    this.lastClick = null
  }

  /** A Drag handle takes a press (pen, finger or mouse left button) before selection and navigation. */
  setHandleHandler(handler: HandleHandler | null): void {
    this.handle = handler
  }

  /** Desktop mode: a mouse left drag can draw a selection box, and the mouse handler reads `desktop` to toggle on a click. */
  setDesktop(on: boolean): void {
    if (on === this.desktopMode) return
    this.desktopMode = on
    if (!on && this.leftPress?.box) this.mousePick?.boxCancel?.()
    this.leftPress = null
  }

  get desktop(): boolean {
    return this.desktopMode
  }

  /** Told where the mouse is over the view (CSS pixels from its top left) on every move, and null when it leaves: the count badge follows it. */
  setCursorHandler(handler: ((p: { x: number; y: number } | null) => void) | null): void {
    this.cursorAt = handler
  }

  /**
   * Planar navigation, for a view that must stay square to a plane (a sketch in its 2D mode): one finger (or the right
   * mouse button) pans instead of orbiting, and a two-finger twist turns the view from the first degree, with no dead zone.
   */
  setPlanar(on: boolean): void {
    this.planar = on
  }

  /** A press held still opens something (the sketch quick menu). */
  setHoldHandler(handler: HoldHandler | null): void {
    this.clearHold()
    this.hold = handler
  }

  private clearHold(): void {
    if (this.holding) clearTimeout(this.holding.timer)
    this.holding = null
  }

  private startHold(e: PointerEvent, kind: 'pen' | 'touch', p: Touch): void {
    this.clearHold()
    if (!this.hold) return
    const id = e.pointerId
    this.holding = { id, x: p.x, y: p.y, kind, timer: setTimeout(() => this.holdElapsed(id), HOLD_TIME) }
  }

  private holdElapsed(id: number): void {
    const h = this.holding
    if (!h || h.id !== id) return
    this.holding = null
    if (!this.hold?.open(h.x, h.y, h.kind)) return
    this.held = id
    if (h.kind === 'pen') this.pen?.cancel()
    else {
      this.tapping = null
      this.mode = { kind: 'settling' }
    }
  }

  /**
   * Ruler mode (card I12.6): takes the pen, mouse, tap and Drag handle slots, and puts back what they held when it is turned
   * off with null. A slot that something else took meanwhile is left as that one has it.
   */
  setRulerMode(handlers: RulerHandlers | null): void {
    // the pen's slot changes hands either way: a box open in it goes first, with the handler that drew it, and so does a hover
    this.cancelPenBox()
    this.endHover()
    const was = this.ruled
    this.ruled = null
    if (was) {
      if (this.pen === was.on.pen) this.pen = was.saved.pen
      if (this.mousePick === was.on.mouse) this.mousePick = was.saved.mouse
      if (this.tapHandler === was.on.tap) this.tapHandler = was.saved.tap
      if (this.handle === was.on.handle) this.handle = was.saved.handle
    }
    if (handlers === null) return
    this.ruled = { on: handlers, saved: { pen: this.pen, mouse: this.mousePick, tap: this.tapHandler, handle: this.handle } }
    this.pen = handlers.pen
    this.mousePick = handlers.mouse
    this.tapHandler = handlers.tap
    this.handle = handlers.handle
    this.lastClick = null
  }

  /** A finger tap Commits through this handler. */
  setTapHandler(handler: TapHandler | null): void {
    this.tapHandler = handler
  }

  dispose(): void {
    this.clearHold()
    this.endHover()
    const el = this.el
    el.removeEventListener('pointerdown', this.onDown)
    el.removeEventListener('pointermove', this.onMove)
    el.removeEventListener('pointerup', this.onUp)
    el.removeEventListener('pointercancel', this.onCancel)
    el.removeEventListener('pointerleave', this.onLeave)
    el.removeEventListener('wheel', this.onWheel)
    window.removeEventListener('keydown', this.onBoxKey, true)
  }

  private local(e: PointerEvent | WheelEvent): Touch {
    const r = this.el.getBoundingClientRect()
    return { x: e.clientX - r.left, y: e.clientY - r.top }
  }

  private penPoint(e: PointerEvent): PenPoint {
    const p = this.local(e)
    const pt: PenPoint = { x: p.x, y: p.y, pressure: e.pressure, pointerId: e.pointerId }
    // the mouse carries the keys held with it (Desktop mode); pen and finger points are as they always were
    if (e.pointerType === 'mouse') {
      pt.shift = e.shiftKey
      pt.ctrl = e.ctrlKey || e.metaKey
    }
    return pt
  }

  private capture(id: number): void {
    // A synthetic event with an unknown id makes this throw; navigation must not depend on it.
    try {
      this.el.setPointerCapture(id)
    } catch {
      /* not an active pointer */
    }
  }

  private readonly onDown = (e: PointerEvent): void => {
    e.preventDefault()
    this.capture(e.pointerId)
    // the pen touching down ends its hover, whatever the press then does; so does a finger landing, which navigates
    if (e.pointerType === 'pen' || (e.pointerType === 'touch' && !HOVER_WITH_FINGERS)) this.endHover()
    const p = this.local(e)
    // a press on the view while a hold's ring is open closes it and does nothing else
    if (this.hold?.isOpen() && this.held === null && (e.pointerType !== 'mouse' || e.button === 0)) {
      this.hold.dismiss()
      this.swallowed.add(e.pointerId)
      return
    }
    // a finger (or the palm) that lands while a handle or a part is being dragged, or while the pen draws a box, does
    // nothing for as long as it stays down (FS-78): the drag is measured against the view, which must not turn or zoom
    // under it, and the box's hit test at the lift reads the camera (a tap's selection would be overwritten by it)
    if (e.pointerType === 'touch' && (this.handleId !== null || this.penBoxOpen)) {
      this.swallowed.add(e.pointerId)
      return
    }
    // a Drag handle comes first; a second finger is a pinch, never a handle
    const free = e.pointerType === 'touch' ? this.touches.size === 0 : e.pointerType === 'mouse' ? e.button === 0 && this.mouseId === null && this.mouseSelectId === null : this.penId === null
    if (free && this.handleId === null && this.handle?.press(this.penPoint(e), e.pointerType === 'pen' ? 'pen' : e.pointerType === 'mouse' ? 'mouse' : 'touch')) {
      this.handleId = e.pointerId
      this.tapping = null // (a finger that went down just before is no tap now: see `grabbed`)
      return
    }
    if (e.pointerType === 'pen') {
      if (this.penId !== null) return
      this.penId = e.pointerId
      this.grabFrom = { id: e.pointerId, p: this.penPoint(e), asked: false }
      this.penPress = { x: p.x, y: p.y, box: false, refused: false, dead: false }
      this.pen?.aim(this.penPoint(e))
      this.startHold(e, 'pen', p)
      return
    }
    if (e.pointerType === 'mouse') {
      if (this.mouseId !== null || this.mouseSelectId !== null) return
      if (e.button === 0) {
        this.mouseSelectId = e.pointerId
        const was = this.lastClick
        this.lastClick = null
        if (this.desktopMode && this.mousePick?.doubleClick && was && e.timeStamp - was.t < DOUBLE_CLICK_TIME && Math.hypot(p.x - was.x, p.y - was.y) <= DOUBLE_CLICK_DISTANCE) {
          this.leftPress = { x: p.x, y: p.y, box: false, refused: true, double: true }
          this.mousePick.doubleClick(this.penPoint(e))
          return
        }
        this.leftPress = this.desktopMode ? { x: p.x, y: p.y, box: false, refused: false } : null
        this.grabFrom = { id: e.pointerId, p: this.penPoint(e), asked: false }
        this.mousePick?.press?.(this.penPoint(e))
        this.mousePick?.aim(this.penPoint(e))
        return
      }
      this.rightDown = e.button === 2 ? { x: p.x, y: p.y } : null
      if (e.button === 2) this.mode = { kind: 'orbit', id: e.pointerId, pivot: this.pivotAt(p) }
      else if (e.button === 1) this.mode = { kind: 'pan', id: e.pointerId }
      else return
      this.mouseId = e.pointerId
      this.last = p
      return
    }
    this.touches.set(e.pointerId, p)
    if (this.touches.size === 1) {
      this.cancelled = false
      this.mode = { kind: 'orbit', id: e.pointerId, pivot: this.pivotAt(p) }
      this.last = p
      this.tapping = { id: e.pointerId, x: p.x, y: p.y, t: e.timeStamp }
      this.startHold(e, 'touch', p)
    } else if (this.touches.size === 2 && this.mode.kind === 'orbit') {
      this.tapping = null
      this.clearHold()
      this.startTwo()
    } else {
      this.tapping = null
    }
  }

  private pivotAt(p: Touch): Vector3 {
    return this.host.pickPoint(p.x, p.y) ?? this.host.modelCentre()
  }

  private startTwo(): void {
    const ids = [...this.touches.keys()].slice(0, 2) as [number, number]
    const [a, b] = ids.map((id) => this.touches.get(id)!) as [Touch, Touch]
    this.mode = {
      kind: 'two',
      ids,
      mid: { x: (a.x + b.x) / 2, y: (a.y + b.y) / 2 },
      spacing: Math.max(Math.hypot(b.x - a.x, b.y - a.y), 1),
      angle: Math.atan2(b.y - a.y, b.x - a.x),
      twist: 0,
      rolled: 0,
    }
  }

  private readonly onMove = (e: PointerEvent): void => {
    if (this.swallowed.has(e.pointerId)) return
    if (this.holding && this.holding.id === e.pointerId) {
      const q = this.local(e)
      if (Math.hypot(q.x - this.holding.x, q.y - this.holding.y) > HOLD_SLOP) this.clearHold()
    }
    if (this.held === e.pointerId) {
      this.hold?.move(this.penPoint(e))
      return
    }
    if (this.handleId === e.pointerId) {
      this.handle?.move(this.penPoint(e))
      return
    }
    if (this.grabbed(e)) return
    if (e.pointerType === 'pen') {
      if (this.penId === e.pointerId) this.penDrag(this.penPoint(e))
      else if (isPenHoverMove(e)) this.hoverMove(e)
      return
    }
    const p = this.local(e)
    const m = this.mode
    if (e.pointerType === 'mouse') {
      this.cursorAt?.(p)
      if (this.mouseSelectId === e.pointerId && this.leftPress) this.leftDrag(this.leftPress, this.penPoint(e))
      else if (this.mouseSelectId === e.pointerId) this.mousePick?.aim(this.penPoint(e))
      else if (this.mouseId === null && this.mouseSelectId === null) this.mousePick?.aim(this.penPoint(e)) // hover
      else if (this.mouseId === e.pointerId) this.drag(m, p)
      return
    }
    if (!this.touches.has(e.pointerId)) return
    this.touches.set(e.pointerId, p)
    if (this.tapping && this.tapping.id === e.pointerId && Math.hypot(p.x - this.tapping.x, p.y - this.tapping.y) > TAP_SLOP)
      this.tapping = null
    if (this.handleId !== null) {
      // fingers that were down before the drag began stop navigating until it ends, and go on from where they are then
      if (m.kind === 'orbit') this.last = p
      else if (m.kind === 'two') this.rebaseTwo(m)
      return
    }
    if (m.kind === 'orbit') this.drag(m, p)
    else if (m.kind === 'two') this.twoFingers(m)
  }

  /**
   * A pen or left mouse press that has just moved past its slop: the Drag handle handler is asked once whether it takes
   * the press (`HandleHandler.takeDrag`). True when it did: the selection's Aim is cancelled and the pointer is the handle's.
   */
  private grabbed(e: PointerEvent): boolean {
    const g = this.grabFrom
    if (!g || g.id !== e.pointerId || g.asked || this.handleId !== null) return false
    const mouse = e.pointerType === 'mouse'
    if (mouse ? this.mouseSelectId !== e.pointerId || this.leftPress?.double : this.penId !== e.pointerId) return false
    const now = this.penPoint(e)
    // the pen's tap may slip as far as a finger's; the mouse does not slip, and takes the part where it would take a box
    if (mouse ? Math.abs(now.x - g.p.x) + Math.abs(now.y - g.p.y) <= BOX_SLOP : Math.hypot(now.x - g.p.x, now.y - g.p.y) <= TAP_SLOP) return false
    g.asked = true
    if (!this.handle?.takeDrag?.(g.p, now, mouse ? 'mouse' : 'pen')) return false
    this.grabFrom = null
    this.clearHold()
    if (mouse) {
      this.mouseSelectId = null
      this.leftPress = null
      this.lastClick = null
      this.mousePick?.cancel()
    } else {
      // (asked at TAP_SLOP, short of PEN_BOX_SLOP: no selection box is open yet, and now none will be for this press)
      this.penId = null
      this.endPenPress()
      this.pen?.cancel()
    }
    this.handleId = e.pointerId
    // a finger that went down just before the drag began and lifts during it is no tap: it selects nothing under the drag
    this.tapping = null
    return true
  }

  /** Hover must wait while the pen is down, a Drag handle or the hold menu has a pointer, or (by default) a finger is down. */
  private get hoverBlocked(): boolean {
    return this.penId !== null || this.handleId !== null || this.held !== null || (!HOVER_WITH_FINGERS && this.touches.size > 0)
  }

  /**
   * A pen move with nothing down: kept as the latest sample and sent to `hover` on the next animation frame, so a pen that
   * reports at 240 Hz costs one hit test per frame. A handler without `hover` is left as it was: no frame, no timer.
   */
  private hoverMove(e: PointerEvent): void {
    if (!this.pen?.hover || this.hoverBlocked) return
    if (!HOVER_ANY_PEN_ID && this.hovering !== null && this.hovering !== e.pointerId) return
    this.hoverNext = this.penPoint(e)
    this.hoverFrame ??= requestAnimationFrame(this.flushHover)
    if (this.hoverIdle !== null) clearTimeout(this.hoverIdle)
    this.hoverIdle = setTimeout(this.hoverTimedOut, HOVER_IDLE_MS)
  }

  private readonly flushHover = (): void => {
    this.hoverFrame = null
    const p = this.hoverNext
    this.hoverNext = null
    // (asked again: something may have taken a pointer since the sample came)
    if (!p || !this.pen?.hover || this.hoverBlocked) return
    this.hovering = p.pointerId
    this.pen.hover(p)
  }

  private readonly hoverTimedOut = (): void => {
    this.hoverIdle = null
    this.endHover()
  }

  /** Ends the hover: the waiting frame and the idle timer go, and the handler hears `hoverEnd` only if it was sent a `hover`. */
  private endHover(): void {
    if (this.hoverFrame !== null) cancelAnimationFrame(this.hoverFrame)
    this.hoverFrame = null
    this.hoverNext = null
    if (this.hoverIdle !== null) clearTimeout(this.hoverIdle)
    this.hoverIdle = null
    if (this.hovering === null) return
    this.hovering = null
    this.pen?.hoverEnd?.()
  }

  /** Desktop mode, the left button held: an Aim until it has moved past BOX_SLOP, then a box if the handler takes one. */
  private leftDrag(press: NonNullable<PointerModule['leftPress']>, p: PenPoint): void {
    if (press.double) return
    if (!press.box && !press.refused && Math.abs(p.x - press.x) + Math.abs(p.y - press.y) > BOX_SLOP) {
      if (this.mousePick?.boxStart?.(p, { x: press.x, y: press.y })) press.box = true
      else press.refused = true
    }
    if (press.box) this.mousePick?.boxMove?.({ x0: press.x, y0: press.y, x1: p.x, y1: p.y })
    else this.mousePick?.aim(p)
  }

  /** The pen, down and moving: an Aim until it is PEN_BOX_SLOP from its press, then a box if the handler takes one. */
  private penDrag(p: PenPoint): void {
    const press = this.penPress
    if (press?.dead) return
    if (press && !press.box && !press.refused && Math.hypot(p.x - press.x, p.y - press.y) > PEN_BOX_SLOP) {
      if (this.pen?.boxStart?.(p, { x: press.x, y: press.y })) {
        press.box = true
        this.quietTouches()
        window.addEventListener('keydown', this.onBoxKey, true)
      } else press.refused = true
    }
    if (press?.box) this.pen?.boxMove?.({ x0: press.x, y0: press.y, x1: p.x, y1: p.y })
    else this.pen?.aim(p)
  }

  /** The pen's press is over: what it was, with the box's Escape listener gone. */
  private endPenPress(): PointerModule['penPress'] {
    const press = this.penPress
    this.penPress = null
    window.removeEventListener('keydown', this.onBoxKey, true)
    return press
  }

  /** Escape while the pen draws a box: the box goes, nothing is selected, and the rest of this press does nothing. The key goes no further. */
  private readonly onBoxKey = (e: KeyboardEvent): void => {
    const press = this.penPress
    if (e.key !== 'Escape' || !press?.box) return
    e.preventDefault()
    e.stopImmediatePropagation()
    this.cancelPenBox()
  }

  private drag(m: Mode, p: Touch): void {
    const dx = p.x - this.last.x
    const dy = p.y - this.last.y
    this.last = p
    if (dx === 0 && dy === 0) return
    if (m.kind === 'orbit') {
      if (this.planar) this.host.view.pan(dx, dy)
      else this.host.view.orbit(dx, dy, m.pivot)
    }
    else if (m.kind === 'pan') this.host.view.pan(dx, dy)
    else return
    this.host.requestRender()
  }

  /** Two fingers moved while they may not navigate: the gesture goes on from here, not from where it was. */
  private rebaseTwo(m: Extract<Mode, { kind: 'two' }>): void {
    const a = this.touches.get(m.ids[0])
    const b = this.touches.get(m.ids[1])
    if (!a || !b) return
    m.mid = { x: (a.x + b.x) / 2, y: (a.y + b.y) / 2 }
    m.spacing = Math.max(Math.hypot(b.x - a.x, b.y - a.y), 1)
    m.angle = Math.atan2(b.y - a.y, b.x - a.x)
  }

  private twoFingers(m: Extract<Mode, { kind: 'two' }>): void {
    const a = this.touches.get(m.ids[0])
    const b = this.touches.get(m.ids[1])
    if (!a || !b) return
    const mid = { x: (a.x + b.x) / 2, y: (a.y + b.y) / 2 }
    const spacing = Math.max(Math.hypot(b.x - a.x, b.y - a.y), 1)
    const angle = Math.atan2(b.y - a.y, b.x - a.x)
    m.twist += wrap(angle - m.angle)
    const rolled = twistRoll(m.twist, this.planar ? 0 : TWIST_DEAD_ZONE)
    this.host.view.gesture(m.mid.x, m.mid.y, mid.x, mid.y, spacing / m.spacing, rolled - m.rolled)
    m.mid = mid
    m.spacing = spacing
    m.angle = angle
    m.rolled = rolled
    this.host.requestRender()
  }

  private readonly onUp = (e: PointerEvent): void => {
    if (this.grabFrom?.id === e.pointerId) this.grabFrom = null
    if (this.swallowed.delete(e.pointerId)) return
    if (this.holding?.id === e.pointerId) this.clearHold()
    if (this.held === e.pointerId) {
      this.held = null
      if (e.pointerType === 'pen') {
        this.penId = null
        this.endPenPress()
      } else this.touches.delete(e.pointerId)
      this.hold?.release(this.penPoint(e))
      if (e.pointerType !== 'pen') this.afterTouchLeft()
      return
    }
    if (this.handleId === e.pointerId) {
      this.handleId = null
      this.handle?.release(this.penPoint(e))
      return
    }
    if (e.pointerType === 'pen') {
      if (this.penId !== e.pointerId) return
      this.penId = null
      const press = this.endPenPress()
      const pt = this.penPoint(e)
      if (press?.dead) this.pen?.cancel()
      else if (press?.box) this.pen?.boxEnd?.({ x0: press.x, y0: press.y, x1: pt.x, y1: pt.y }, false)
      else this.pen?.commit(pt)
      return
    }
    if (e.pointerType === 'mouse') {
      if (this.mouseSelectId === e.pointerId) {
        this.mouseSelectId = null
        const press = this.leftPress
        this.leftPress = null
        const pt = this.penPoint(e)
        if (press?.double) return
        if (!press?.box && this.desktopMode) this.lastClick = { x: pt.x, y: pt.y, t: e.timeStamp }
        if (press?.box) this.mousePick?.boxEnd?.({ x0: press.x, y0: press.y, x1: pt.x, y1: pt.y }, pt.shift === true || pt.ctrl === true)
        else this.mousePick?.commit(pt)
        return
      }
      if (this.mouseId !== e.pointerId) return
      this.mouseId = null
      this.mode = { kind: 'idle' }
      const down = this.rightDown
      this.rightDown = null
      if (down && e.button === 2) {
        const q = this.local(e)
        if (Math.hypot(q.x - down.x, q.y - down.y) <= TAP_SLOP) this.mousePick?.secondary?.(this.penPoint(e))
      }
      return
    }
    if (!this.touches.delete(e.pointerId)) return
    const tap = this.tapping
    this.tapping = null
    if (tap && tap.id === e.pointerId && !this.cancelled && e.timeStamp - tap.t < TAP_TIME) this.tapped(tap.x, tap.y, e.timeStamp)
    this.afterTouchLeft()
  }

  private tapped(x: number, y: number, t: number): void {
    const prev = this.lastTap
    if (prev && t - prev.t < DOUBLE_TAP_TIME && Math.hypot(x - prev.x, y - prev.y) < DOUBLE_TAP_DISTANCE) {
      // The first tap already selected (a tap acts at once, never after a wait). A double tap is a view gesture: take that back.
      this.lastTap = null
      this.tapHandler?.undoTap()
      if (!this.tapHandler?.doubleTap?.(x, y)) this.host.fit()
    } else {
      this.lastTap = { x, y, t }
      this.tapHandler?.tap(x, y)
    }
  }

  private afterTouchLeft(): void {
    if (this.touches.size === 0) this.mode = { kind: 'idle' }
    else if (this.mode.kind === 'two' || this.mode.kind === 'orbit') this.mode = { kind: 'settling' }
  }

  private readonly onCancel = (e: PointerEvent): void => {
    if (isPenHoverEnd(e)) this.endHover()
    if (this.grabFrom?.id === e.pointerId) this.grabFrom = null
    if (this.swallowed.delete(e.pointerId)) return
    if (this.holding?.id === e.pointerId) this.clearHold()
    if (this.held === e.pointerId) {
      this.held = null
      if (e.pointerType === 'pen') {
        this.penId = null
        this.endPenPress()
      } else {
        this.touches.delete(e.pointerId)
        this.afterTouchLeft()
      }
      this.hold?.cancel()
      return
    }
    if (this.handleId === e.pointerId) {
      this.handleId = null
      this.handle?.cancel()
      return
    }
    if (e.pointerType === 'pen') {
      if (this.penId !== e.pointerId) return
      this.penId = null
      if (this.endPenPress()?.box) this.pen?.boxCancel?.()
      this.pen?.cancel()
      return
    }
    if (e.pointerType === 'mouse') {
      if (this.mouseSelectId === e.pointerId) {
        this.mouseSelectId = null
        const press = this.leftPress
        this.leftPress = null
        if (press?.box) this.mousePick?.boxCancel?.()
        this.mousePick?.cancel()
      }
      if (this.mouseId === e.pointerId) {
        this.mouseId = null
        this.mode = { kind: 'idle' }
      }
      return
    }
    if (!this.touches.delete(e.pointerId)) return
    this.cancelled = true
    this.tapping = null
    this.afterTouchLeft()
  }

  /** The mouse leaves the view: nothing is under it any more. The pen leaving (out of range, or off the view) ends its hover. */
  private readonly onLeave = (e: PointerEvent): void => {
    if (isPenHoverEnd(e)) this.endHover()
    if (e.pointerType !== 'mouse') return
    this.cursorAt?.(null)
    if (this.mouseSelectId === null && this.mouseId === null) this.mousePick?.cancel()
  }

  private readonly onWheel = (e: WheelEvent): void => {
    e.preventDefault()
    if (this.handleId !== null) return // no zoom under a drag (FS-78)
    const unit = e.deltaMode === 1 ? LINE_PIXELS : e.deltaMode === 2 ? this.el.clientHeight : 1
    const p = this.local(e)
    this.host.view.zoomAt(Math.exp(-e.deltaY * unit * WHEEL_RATE), p.x, p.y)
    this.host.requestRender()
  }
}
