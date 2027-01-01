import { Vector3 } from 'three'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { ViewCamera } from '../viewport/camera'
import { PointerModule, TWIST_DEAD_ZONE } from './pointer'
import { HOVER_IDLE_MS } from './penHover'
import { installSurfaceGuards } from './surface'
import type { HandleHandler, HoldHandler, NavHost, PenHandler } from './pointer'

const deg = (r: number) => (r * 180) / Math.PI
const rad = (d: number) => (d * Math.PI) / 180

interface Rig {
  canvas: HTMLCanvasElement
  host: NavHost & { fit: ReturnType<typeof vi.fn> }
  view: ViewCamera
  module: PointerModule
  capture: ReturnType<typeof vi.fn>
  fire: (type: string, init: PointerEventInit & { t?: number }) => void
}

const PIVOT = new Vector3(10, 5, 3)

function rig(pick: Vector3 | null = PIVOT): Rig {
  const view = new ViewCamera()
  view.resize(800, 600)
  view.scale = 0.25
  const host = {
    view,
    pickPoint: () => pick,
    modelCentre: () => new Vector3(),
    fit: vi.fn(),
    requestRender: vi.fn(),
  }
  const canvas = document.createElement('canvas')
  const capture = vi.fn()
  canvas.setPointerCapture = capture as unknown as typeof canvas.setPointerCapture
  document.body.append(canvas)
  const module = new PointerModule(canvas, host)
  const fire = (type: string, init: PointerEventInit & { t?: number }) => {
    const e = new PointerEvent(type, { bubbles: true, cancelable: true, ...init })
    if (init.t !== undefined) Object.defineProperty(e, 'timeStamp', { value: init.t })
    canvas.dispatchEvent(e)
  }
  return { canvas, host, view, module, capture, fire }
}

const state = (v: ViewCamera) => ({ ...v.state() })
const touch = (id: number, x: number, y: number, t?: number): PointerEventInit & { t?: number } => ({
  pointerId: id,
  pointerType: 'touch',
  clientX: x,
  clientY: y,
  t,
})

let r: Rig
beforeEach(() => {
  r = rig()
})
afterEach(() => {
  r.module.dispose()
  r.canvas.remove()
})

describe('one finger', () => {
  it('orbits and keeps the pivot where it was on screen', () => {
    const before = r.view.project([PIVOT.x, PIVOT.y, PIVOT.z])
    const back = state(r.view).back
    r.fire('pointerdown', touch(1, 400, 300))
    for (let i = 1; i <= 12; i++) r.fire('pointermove', touch(1, 400 + i * 10, 300 + i * 4))
    r.fire('pointerup', touch(1, 520, 348))
    const after = r.view.project([PIVOT.x, PIVOT.y, PIVOT.z])
    expect(Math.hypot(after.x - before.x, after.y - before.y)).toBeLessThan(1)
    const now = state(r.view).back
    const dot = back[0] * now[0] + back[1] * now[1] + back[2] * now[2]
    expect(deg(Math.acos(dot))).toBeGreaterThan(10)
    expect(r.view.scale).toBe(0.25)
  })

  it('orbits about the model centre when the touch misses the model', () => {
    r.module.dispose()
    r.canvas.remove()
    r = rig(null)
    const before = r.view.project([0, 0, 0])
    r.fire('pointerdown', touch(1, 100, 100))
    r.fire('pointermove', touch(1, 180, 140))
    const after = r.view.project([0, 0, 0])
    expect(Math.hypot(after.x - before.x, after.y - before.y)).toBeLessThan(1)
  })

  it('carries on over the top when the drag keeps going down, the pivot still where it was', () => {
    const before = r.view.project([PIVOT.x, PIVOT.y, PIVOT.z])
    r.fire('pointerdown', touch(1, 400, 300))
    // 200 px is 1.6 rad: from the isometric view (0.62 rad up) that is past straight above
    for (let i = 1; i <= 20; i++) r.fire('pointermove', touch(1, 400, 300 + i * 10))
    expect(r.view.axes().up.z).toBeLessThan(0)
    expect(r.view.back.y).toBeGreaterThan(0)
    const after = r.view.project([PIVOT.x, PIVOT.y, PIVOT.z])
    expect(Math.hypot(after.x - before.x, after.y - before.y)).toBeLessThan(1)
  })

  it('fits on a double tap, and not on two slow or distant taps', () => {
    r.fire('pointerdown', touch(1, 400, 300, 1000))
    r.fire('pointerup', touch(1, 400, 300, 1060))
    r.fire('pointerdown', touch(2, 405, 302, 1200))
    r.fire('pointerup', touch(2, 405, 302, 1250))
    expect(r.host.fit).toHaveBeenCalledTimes(1)
    r.fire('pointerdown', touch(3, 100, 100, 5000))
    r.fire('pointerup', touch(3, 100, 100, 5050))
    r.fire('pointerdown', touch(4, 100, 100, 5900))
    r.fire('pointerup', touch(4, 100, 100, 5950))
    r.fire('pointerdown', touch(5, 700, 500, 9000))
    r.fire('pointerup', touch(5, 700, 500, 9050))
    r.fire('pointerdown', touch(6, 100, 100, 9150))
    r.fire('pointerup', touch(6, 100, 100, 9200))
    expect(r.host.fit).toHaveBeenCalledTimes(1)
  })

  it('does not count a drag as a tap', () => {
    r.fire('pointerdown', touch(1, 400, 300, 1000))
    r.fire('pointermove', touch(1, 460, 300, 1020))
    r.fire('pointerup', touch(1, 460, 300, 1050))
    r.fire('pointerdown', touch(2, 460, 300, 1100))
    r.fire('pointerup', touch(2, 460, 300, 1150))
    expect(r.host.fit).not.toHaveBeenCalled()
  })
})

/** Two fingers around (cx, cy), `radius` from it each, at `angle` radians (screen angle of finger 2 from finger 1). */
function twoFingers(angle: number, radius: number, cx: number, cy: number): [PointerEventInit, PointerEventInit] {
  return [
    touch(1, cx - Math.cos(angle) * radius, cy - Math.sin(angle) * radius),
    touch(2, cx + Math.cos(angle) * radius, cy + Math.sin(angle) * radius),
  ]
}

function pointUnder(v: ViewCamera, x: number, y: number): [number, number, number] {
  const p = v.unproject(x, y)
  return [p.x, p.y, p.z]
}

describe('two fingers', () => {
  it('pan without changing the zoom when the spacing is constant', () => {
    const [a, b] = twoFingers(0, 100, 400, 300)
    const p = pointUnder(r.view, 400, 300)
    r.fire('pointerdown', a)
    r.fire('pointerdown', b)
    const scale = r.view.scale
    for (let i = 1; i <= 10; i++) {
      const [a2, b2] = twoFingers(0, 100, 400 + i * 8, 300 - i * 5)
      r.fire('pointermove', a2)
      r.fire('pointermove', b2)
    }
    expect(r.view.scale).toBeCloseTo(scale, 9)
    const at = r.view.project(p)
    expect(at.x).toBeCloseTo(480, 3)
    expect(at.y).toBeCloseTo(250, 3)
    expect(state(r.view).back).toEqual(r.view.state().back)
    expect(r.view.roll).toBe(0)
  })

  it('zoom about the midpoint when the spacing changes', () => {
    const p = pointUnder(r.view, 350, 280)
    r.fire('pointerdown', touch(1, 250, 280))
    r.fire('pointerdown', touch(2, 450, 280))
    const scale = r.view.scale
    for (let i = 1; i <= 10; i++) {
      r.fire('pointermove', touch(1, 250 - i * 10, 280))
      r.fire('pointermove', touch(2, 450 + i * 10, 280))
    }
    // The spacing went from 200 to 400 px: twice as large.
    expect(r.view.scale).toBeCloseTo(scale / 2, 6)
    const at = r.view.project(p)
    expect(at.x).toBeCloseTo(350, 3)
    expect(at.y).toBeCloseTo(280, 3)
  })

  function twist(degrees: number): { roll: number; backMoved: number; mid: { x: number; y: number }; scale: number } {
    const p = pointUnder(r.view, 400, 300)
    const back = r.view.state().back
    const [a, b] = twoFingers(0, 100, 400, 300)
    r.fire('pointerdown', a)
    r.fire('pointerdown', b)
    const steps = Math.max(1, Math.round(degrees / 2))
    for (let i = 1; i <= steps; i++) {
      const [a2, b2] = twoFingers(rad((degrees * i) / steps), 100, 400, 300)
      r.fire('pointermove', a2)
      r.fire('pointermove', b2)
    }
    const now = r.view.state().back
    return {
      roll: deg(r.view.roll),
      backMoved: Math.hypot(now[0] - back[0], now[1] - back[1], now[2] - back[2]),
      mid: r.view.project(p),
      scale: r.view.scale,
    }
  }

  it('turned 30 degrees roll the view by 25 to 30 degrees about the screen normal, keeping the midpoint and zoom', () => {
    const t = twist(30)
    expect(t.roll).toBeGreaterThanOrEqual(25)
    expect(t.roll).toBeLessThanOrEqual(30)
    expect(t.backMoved).toBeLessThan(1e-9)
    expect(t.scale).toBeCloseTo(0.25, 9)
    expect(t.mid.x).toBeCloseTo(400, 3)
    expect(t.mid.y).toBeCloseTo(300, 3)
    // The view's up axis turned by the same angle as the roll.
    const up0 = new ViewCamera().axes().up
    const turned = r.view.axes().up
    expect(deg(up0.angleTo(turned))).toBeCloseTo(t.roll, 6)
  })

  it('turned 3 degrees roll nothing, and the dead zone is under 5 degrees', () => {
    expect(deg(TWIST_DEAD_ZONE)).toBeGreaterThan(3)
    expect(deg(TWIST_DEAD_ZONE)).toBeLessThan(5)
    expect(twist(3).roll).toBe(0)
  })

  it('turned the other way roll the other way', () => {
    expect(twist(-30).roll).toBeLessThanOrEqual(-25)
  })

  it('leave the remaining finger idle until every finger is up', () => {
    r.fire('pointerdown', touch(1, 300, 300))
    r.fire('pointerdown', touch(2, 500, 300))
    r.fire('pointerup', touch(2, 500, 300))
    const before = state(r.view)
    r.fire('pointermove', touch(1, 360, 340))
    expect(state(r.view)).toEqual(before)
    r.fire('pointerup', touch(1, 360, 340))
    r.fire('pointerdown', touch(3, 360, 340))
    r.fire('pointermove', touch(3, 420, 340))
    expect(state(r.view).back).not.toEqual(before.back)
  })
})

describe('pen', () => {
  const pen = (type: string, x: number, y: number, extra: PointerEventInit = {}): [string, PointerEventInit] => [
    type,
    { pointerId: 7, pointerType: 'pen', clientX: x, clientY: y, pressure: 0.5, ...extra },
  ]

  it('changes neither orientation, position nor zoom', () => {
    const before = state(r.view)
    r.fire(...pen('pointerdown', 400, 300))
    for (let i = 1; i <= 20; i++) r.fire(...pen('pointermove', 400 + i * 9, 300 + i * 3))
    r.fire(...pen('pointerup', 580, 360))
    expect(state(r.view)).toEqual(before)
    expect(r.host.fit).not.toHaveBeenCalled()
  })

  it('goes to the pen handler: aim while down, commit on release', () => {
    const h: PenHandler = { aim: vi.fn(), commit: vi.fn(), cancel: vi.fn() }
    r.module.setPenHandler(h)
    const before = state(r.view)
    r.fire(...pen('pointermove', 50, 50))
    expect(h.aim).not.toHaveBeenCalled()
    r.fire(...pen('pointerdown', 100, 120))
    r.fire(...pen('pointermove', 110, 130))
    expect(h.aim).toHaveBeenCalledTimes(2)
    expect(h.commit).not.toHaveBeenCalled()
    r.fire(...pen('pointerup', 111, 131))
    expect(h.commit).toHaveBeenCalledWith({ x: 111, y: 131, pressure: 0.5, pointerId: 7 })
    r.fire(...pen('pointerdown', 100, 120))
    r.fire(...pen('pointercancel', 100, 120))
    expect(h.cancel).toHaveBeenCalledTimes(1)
    expect(state(r.view)).toEqual(before)
  })

  it('does not navigate while a finger is also down', () => {
    r.fire(...pen('pointerdown', 100, 100))
    r.fire('pointerdown', touch(1, 400, 300))
    r.fire(...pen('pointermove', 200, 260))
    const back = state(r.view).back
    r.fire(...pen('pointermove', 260, 300))
    expect(state(r.view).back).toEqual(back)
  })
})

describe('mouse', () => {
  const mouse = (id: number, x: number, y: number, button = 0): PointerEventInit => ({
    pointerId: id,
    pointerType: 'mouse',
    clientX: x,
    clientY: y,
    button,
  })

  it('orbits on a right drag about the point under the pointer', () => {
    const before = r.view.project([PIVOT.x, PIVOT.y, PIVOT.z])
    const back = state(r.view).back
    r.fire('pointerdown', mouse(1, 400, 300, 2))
    r.fire('pointermove', mouse(1, 480, 340))
    r.fire('pointerup', mouse(1, 480, 340, 2))
    const after = r.view.project([PIVOT.x, PIVOT.y, PIVOT.z])
    expect(Math.hypot(after.x - before.x, after.y - before.y)).toBeLessThan(1)
    expect(state(r.view).back).not.toEqual(back)
  })

  it('pans on a middle drag', () => {
    const p = pointUnder(r.view, 400, 300)
    r.fire('pointerdown', mouse(1, 400, 300, 1))
    r.fire('pointermove', mouse(1, 440, 330))
    const at = r.view.project(p)
    expect(at.x).toBeCloseTo(440, 6)
    expect(at.y).toBeCloseTo(330, 6)
    expect(r.view.scale).toBe(0.25)
  })

  it('does nothing on a left drag', () => {
    const before = state(r.view)
    r.fire('pointerdown', mouse(1, 400, 300, 0))
    r.fire('pointermove', mouse(1, 480, 340))
    expect(state(r.view)).toEqual(before)
  })

  it('zooms at the cursor with the wheel', () => {
    const p = pointUnder(r.view, 600, 200)
    const e = new WheelEvent('wheel', { clientX: 600, clientY: 200, deltaY: -100, cancelable: true, bubbles: true })
    r.canvas.dispatchEvent(e)
    expect(e.defaultPrevented).toBe(true)
    expect(r.view.scale).toBeLessThan(0.25)
    const at = r.view.project(p)
    expect(at.x).toBeCloseTo(600, 6)
    expect(at.y).toBeCloseTo(200, 6)
  })

  it('keeps the browser menu off the canvas (the surface guards, src/input/surface.ts, own contextmenu)', () => {
    const off = installSurfaceGuards()
    const e = new Event('contextmenu', { cancelable: true, bubbles: true })
    r.canvas.dispatchEvent(e)
    off()
    expect(e.defaultPrevented).toBe(true)
  })
})

describe('capture', () => {
  it('captures every pointer down by id, pen included', () => {
    r.fire('pointerdown', touch(11, 10, 10))
    r.fire('pointerdown', touch(12, 20, 20))
    r.fire('pointerdown', { pointerId: 13, pointerType: 'pen', clientX: 5, clientY: 5 })
    r.fire('pointerdown', { pointerId: 14, pointerType: 'mouse', button: 2, clientX: 5, clientY: 5 })
    expect(r.capture.mock.calls.map((c) => c[0])).toEqual([11, 12, 13, 14])
  })

  it('still navigates when the browser refuses the capture', () => {
    r.capture.mockImplementation(() => {
      throw new DOMException('no such pointer', 'NotFoundError')
    })
    const back = state(r.view).back
    r.fire('pointerdown', touch(1, 400, 300))
    r.fire('pointermove', touch(1, 460, 300))
    expect(state(r.view).back).not.toEqual(back)
  })
})

describe('a drag that starts on something a Drag handle handler can take (FS-78)', () => {
  const pen = (x: number, y: number): PointerEventInit => ({ pointerId: 9, pointerType: 'pen', clientX: x, clientY: y, pressure: 0.5 })
  const mouse = (x: number, y: number): PointerEventInit => ({ pointerId: 1, pointerType: 'mouse', clientX: x, clientY: y, button: 0, buttons: 1 })
  function wired(takes: boolean, boxes = true) {
    const calls: string[] = []
    const picks: PenHandler = { aim: () => void calls.push('aim'), commit: () => void calls.push('commit'), cancel: () => void calls.push('cancel'), boxStart: () => (calls.push('boxStart'), boxes), boxMove: () => void calls.push('boxMove'), boxEnd: () => void calls.push('boxEnd') }
    r.module.setPenHandler(picks)
    r.module.setMouseHandler(picks)
    r.module.setHandleHandler({
      press: () => false,
      move: (p) => void calls.push(`move ${p.x},${p.y}`),
      release: () => void calls.push('release'),
      cancel: () => void calls.push('handle cancel'),
      takeDrag: (from, now, pointer) => (calls.push(`take ${pointer} ${from.x},${from.y} -> ${now.x},${now.y}`), takes),
    })
    return calls
  }

  it('a pen press that moves past the slop is offered once; taken, the Aim is cancelled and the pen is the handler\'s', () => {
    const calls = wired(true)
    r.fire('pointerdown', pen(100, 100))
    r.fire('pointermove', pen(102, 101)) // within the slop: still an Aim
    r.fire('pointermove', pen(112, 100))
    r.fire('pointermove', pen(130, 100))
    r.fire('pointerup', pen(130, 100))
    expect(calls).toEqual(['aim', 'aim', 'take pen 100,100 -> 112,100', 'cancel', 'move 130,100', 'release'])
  })

  it('a pen tap is never offered: it Commits as before', () => {
    const calls = wired(true)
    r.fire('pointerdown', pen(100, 100))
    r.fire('pointermove', pen(101, 101))
    r.fire('pointerup', pen(101, 101))
    expect(calls).toEqual(['aim', 'aim', 'commit'])
  })

  it('a pen tap that slips is still a tap: the slop is a finger tap\'s, 10 px in a straight line', () => {
    const calls = wired(true)
    r.fire('pointerdown', pen(100, 100))
    r.fire('pointermove', pen(104, 103)) // 7 px by |dx| + |dy|, 5 in a straight line
    r.fire('pointermove', pen(108, 105)) // 13 and 9.4
    r.fire('pointermove', pen(100, 110)) // 10 exactly: not past it
    r.fire('pointerup', pen(104, 103))
    expect(calls).toEqual(['aim', 'aim', 'aim', 'aim', 'commit'])
    // one pixel further it is a drag
    calls.length = 0
    r.fire('pointerdown', pen(100, 100))
    r.fire('pointermove', pen(108, 107))
    expect(calls).toEqual(['aim', 'take pen 100,100 -> 108,107', 'cancel'])
    r.fire('pointerup', pen(108, 107))
  })

  it('while the drag is open no finger and no wheel moves the view under it', () => {
    const calls = wired(true)
    // one finger is orbiting when the pen takes a part
    r.fire('pointerdown', touch(1, 400, 300))
    r.fire('pointermove', touch(1, 430, 300))
    r.fire('pointerdown', pen(100, 100))
    r.fire('pointermove', pen(130, 100))
    expect(calls).toContain('take pen 100,100 -> 130,100')
    const held = state(r.view)
    r.fire('pointermove', touch(1, 500, 340)) // the finger already down
    r.fire('pointerdown', touch(2, 600, 300)) // one that lands (a palm): no pinch
    r.fire('pointermove', touch(2, 650, 380))
    r.canvas.dispatchEvent(new WheelEvent('wheel', { deltaY: -240, clientX: 400, clientY: 300, bubbles: true, cancelable: true }))
    r.fire('pointermove', pen(150, 100))
    expect(state(r.view)).toEqual(held)
    r.fire('pointerup', touch(2, 650, 380))
    r.fire('pointerup', pen(150, 100))
    expect(calls.slice(-2)).toEqual(['move 150,100', 'release'])
    // the drag over, the finger still down goes on from where it is: no jump for what it did meanwhile
    expect(state(r.view)).toEqual(held)
    r.fire('pointermove', touch(1, 501, 340))
    const after = state(r.view)
    expect(after).not.toEqual(held)
    r.fire('pointerup', touch(1, 501, 340))
  })

  it('a finger that went down just before the drag began and lifts during it is no tap', () => {
    const calls = wired(true)
    const taps: string[] = []
    r.module.setTapHandler({ tap: (x, y) => void taps.push(`tap ${x},${y}`), undoTap: () => void taps.push('undo') })
    r.fire('pointerdown', touch(1, 400, 300, 1000))
    r.fire('pointerdown', { ...pen(100, 100), t: 1050 } as PointerEventInit)
    r.fire('pointermove', { ...pen(130, 100), t: 1100 } as PointerEventInit)
    expect(calls).toContain('take pen 100,100 -> 130,100')
    r.fire('pointerup', touch(1, 400, 300, 1150)) // 150 ms after it went down, where it went down
    r.fire('pointerup', { ...pen(130, 100), t: 1200 } as PointerEventInit)
    expect(taps).toEqual([])
    // and with no drag the same finger is a tap
    r.fire('pointerdown', touch(1, 400, 300, 3000))
    r.fire('pointerup', touch(1, 400, 300, 3150))
    expect(taps).toEqual(['tap 400,300'])
  })

  it('a pointer taken away mid-drag tells the handler to cancel, not to release', () => {
    const calls = wired(true)
    r.fire('pointerdown', pen(100, 100))
    r.fire('pointermove', pen(130, 100))
    r.fire('pointercancel', pen(130, 100))
    expect(calls.slice(-2)).toEqual(['cancel', 'handle cancel'])
  })

  it('refused, the pen is not asked again and goes on as it would have: an Aim where no box may start, else its box', () => {
    // a press on a part that cannot be dragged (a fixed one): the selection's handler starts no box on an item
    let calls = wired(false, false)
    r.fire('pointerdown', pen(100, 100))
    r.fire('pointermove', pen(112, 100))
    r.fire('pointermove', pen(140, 100))
    r.fire('pointerup', pen(140, 100))
    expect(calls).toEqual(['aim', 'take pen 100,100 -> 112,100', 'aim', 'boxStart', 'aim', 'commit'])
    // a press on empty space (nothing to drag there): the pen's selection box
    calls = wired(false, true)
    r.fire('pointerdown', pen(100, 100))
    r.fire('pointermove', pen(112, 100))
    r.fire('pointermove', pen(140, 100))
    r.fire('pointerup', pen(140, 100))
    expect(calls).toEqual(['aim', 'take pen 100,100 -> 112,100', 'aim', 'boxStart', 'boxMove', 'boxEnd'])
  })

  it('the mouse in Desktop mode is offered before a selection box starts; refused, the box starts as before', () => {
    r.module.setDesktop(true)
    let calls = wired(true)
    r.fire('pointerdown', mouse(100, 100))
    r.fire('pointermove', mouse(110, 100))
    r.fire('pointermove', mouse(120, 100))
    r.fire('pointerup', { ...mouse(120, 100), buttons: 0 })
    expect(calls.filter((c) => c !== 'aim')).toEqual(['take mouse 100,100 -> 110,100', 'cancel', 'move 120,100', 'release'])
    calls = wired(false)
    r.fire('pointerdown', mouse(100, 100))
    r.fire('pointermove', mouse(110, 100))
    r.fire('pointerup', { ...mouse(110, 100), buttons: 0 })
    expect(calls.filter((c) => c !== 'aim')).toEqual(['take mouse 100,100 -> 110,100', 'boxStart', 'boxMove', 'boxEnd'])
  })

  it('a finger is never offered: it orbits', () => {
    const calls = wired(true)
    const before = state(r.view)
    r.fire('pointerdown', touch(1, 100, 100))
    r.fire('pointermove', touch(1, 160, 120))
    r.fire('pointerup', touch(1, 160, 120))
    expect(calls).toEqual([])
    expect(state(r.view).back).not.toEqual(before.back)
  })
})

describe('pen hover (I1.2)', () => {
  // a pen in the air: pointerId 7, no buttons, no pressure; `down` is the same pen touching (tip button, pressure)
  const air = (x: number, y: number, extra: PointerEventInit = {}): PointerEventInit => ({ pointerId: 7, pointerType: 'pen', clientX: x, clientY: y, buttons: 0, pressure: 0, ...extra })
  const down = (x: number, y: number): PointerEventInit => ({ pointerId: 7, pointerType: 'pen', clientX: x, clientY: y, buttons: 1, pressure: 0.5 })
  const up = (x: number, y: number): PointerEventInit => ({ ...down(x, y), buttons: 0, pressure: 0 })

  function hovered(): { calls: string[]; h: PenHandler } {
    const calls: string[] = []
    const h: PenHandler = {
      aim: (p) => void calls.push(`aim ${p.x},${p.y}`),
      commit: (p) => void calls.push(`commit ${p.x},${p.y}`),
      cancel: () => void calls.push('cancel'),
      boxStart: () => (calls.push('boxStart'), true),
      boxMove: (b) => void calls.push(`boxMove ${b.x1},${b.y1}`),
      boxEnd: () => void calls.push('boxEnd'),
      hover: (p) => void calls.push(`hover ${p.x},${p.y}`),
      hoverEnd: () => void calls.push('hoverEnd'),
    }
    r.module.setPenHandler(h)
    return { calls, h }
  }
  const frame = () => vi.advanceTimersToNextFrame()
  const ends = (calls: string[]) => calls.filter((c) => c === 'hoverEnd').length

  beforeEach(() => {
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout', 'requestAnimationFrame', 'cancelAnimationFrame'] })
  })
  afterEach(() => {
    vi.useRealTimers()
  })

  it('sends at most one hover per animation frame, with the latest sample', () => {
    const { calls } = hovered()
    r.fire('pointermove', air(10, 10))
    r.fire('pointermove', air(20, 20))
    r.fire('pointermove', air(30, 30))
    expect(calls).toEqual([]) // nothing before the frame
    frame()
    expect(calls).toEqual(['hover 30,30'])
    frame() // no new sample: no new hover
    expect(calls).toEqual(['hover 30,30'])
    r.fire('pointermove', air(40, 40))
    frame()
    expect(calls).toEqual(['hover 30,30', 'hover 40,40'])
  })

  it('never aims on a hover, and a pen move with a button down is no hover', () => {
    const { calls } = hovered()
    r.fire('pointermove', air(10, 10, { buttons: 2 })) // the barrel button held in the air
    frame()
    expect(calls).toEqual([])
  })

  it('a pen down sends one hoverEnd, and the press then aims, boxes and commits as it did', () => {
    const { calls } = hovered()
    r.fire('pointermove', air(100, 100))
    frame()
    calls.length = 0
    r.fire('pointerdown', down(100, 100))
    r.fire('pointermove', down(105, 100))
    r.fire('pointermove', down(140, 100))
    frame()
    r.fire('pointerup', up(140, 100))
    frame()
    expect(calls).toEqual(['hoverEnd', 'aim 100,100', 'aim 105,100', 'boxStart', 'boxMove 140,100', 'boxEnd'])
    // after the lift the pen in the air hovers again
    r.fire('pointermove', air(150, 100))
    frame()
    expect(calls.at(-1)).toBe('hover 150,100')
  })

  it('the press sequence is the same for a handler with hover as for one without', () => {
    const press = () => {
      r.fire('pointermove', air(100, 100))
      vi.advanceTimersByTime(HOVER_IDLE_MS + 20)
      r.fire('pointerdown', down(100, 100))
      r.fire('pointermove', down(104, 102))
      r.fire('pointerup', up(104, 102))
    }
    const { calls } = hovered()
    press()
    const plain: string[] = []
    r.module.setPenHandler({ aim: (p) => void plain.push(`aim ${p.x},${p.y}`), commit: (p) => void plain.push(`commit ${p.x},${p.y}`), cancel: () => void plain.push('cancel') })
    press()
    expect(calls.filter((c) => !c.startsWith('hover'))).toEqual(plain)
    expect(plain).toEqual(['aim 100,100', 'aim 104,102', 'commit 104,102'])
  })

  it('the pen leaving the view sends one hoverEnd', () => {
    const { calls } = hovered()
    r.fire('pointermove', air(10, 10))
    frame()
    r.fire('pointerleave', air(10, 10))
    expect(calls).toEqual(['hover 10,10', 'hoverEnd']) // at once, not from the idle timer
    r.fire('pointerleave', air(10, 10))
    vi.advanceTimersByTime(HOVER_IDLE_MS * 2)
    expect(calls).toEqual(['hover 10,10', 'hoverEnd'])
  })

  it('a pen pointercancel sends one hoverEnd', () => {
    const { calls } = hovered()
    r.fire('pointermove', air(10, 10))
    frame()
    r.fire('pointercancel', air(10, 10))
    expect(calls).toEqual(['hover 10,10', 'hoverEnd']) // at once, not from the idle timer
    vi.advanceTimersByTime(HOVER_IDLE_MS * 2)
    expect(calls).toEqual(['hover 10,10', 'hoverEnd'])
  })

  it('a finger landing sends one hoverEnd, and no hover comes while it is down', () => {
    const { calls } = hovered()
    r.fire('pointermove', air(10, 10))
    frame()
    r.fire('pointerdown', touch(1, 400, 300))
    expect(calls).toEqual(['hover 10,10', 'hoverEnd']) // at once, not from the idle timer
    r.fire('pointermove', touch(1, 440, 300))
    r.fire('pointermove', air(20, 20))
    frame()
    r.fire('pointerdown', touch(2, 500, 300))
    vi.advanceTimersByTime(HOVER_IDLE_MS * 2)
    expect(calls).toEqual(['hover 10,10', 'hoverEnd'])
    r.fire('pointerup', touch(2, 500, 300))
    r.fire('pointerup', touch(1, 440, 300))
    r.fire('pointermove', air(30, 30))
    frame()
    expect(calls.at(-1)).toBe('hover 30,30')
  })

  it(`sends one hoverEnd ${HOVER_IDLE_MS} ms after the last hover move, and none before`, () => {
    const { calls } = hovered()
    r.fire('pointermove', air(10, 10))
    frame()
    vi.advanceTimersByTime(HOVER_IDLE_MS - 50)
    r.fire('pointermove', air(12, 10)) // a move restarts the wait
    frame()
    vi.advanceTimersByTime(HOVER_IDLE_MS - 20)
    expect(ends(calls)).toBe(0)
    vi.advanceTimersByTime(20)
    expect(ends(calls)).toBe(1)
    vi.advanceTimersByTime(HOVER_IDLE_MS * 4)
    expect(calls).toEqual(['hover 10,10', 'hover 12,10', 'hoverEnd'])
  })

  it('sends no hoverEnd when no hover was sent: a sample still waiting for its frame is dropped', () => {
    const { calls } = hovered()
    r.fire('pointermove', air(10, 10))
    r.fire('pointerdown', down(10, 10)) // before the frame
    frame()
    r.fire('pointerup', up(10, 10))
    r.fire('pointerleave', air(10, 10))
    r.fire('pointerdown', touch(1, 400, 300))
    r.fire('pointerup', touch(1, 400, 300))
    vi.advanceTimersByTime(HOVER_IDLE_MS * 2)
    expect(calls).toEqual(['aim 10,10', 'commit 10,10'])
  })

  it('no hover while a Drag handle has the pen: its moves are the handle\'s', () => {
    const { calls } = hovered()
    const handle: HandleHandler = { press: () => true, move: (p) => void calls.push(`move ${p.x},${p.y}`), release: () => void calls.push('release'), cancel: vi.fn() }
    r.module.setHandleHandler(handle)
    r.fire('pointermove', air(10, 10))
    frame()
    r.fire('pointerdown', down(10, 10))
    r.fire('pointermove', { ...down(30, 10), buttons: 0 }) // even with no buttons reported
    frame()
    r.fire('pointerup', up(30, 10))
    expect(calls).toEqual(['hover 10,10', 'hoverEnd', 'move 30,10', 'release'])
  })

  it('no hover while the hold menu has the pen', () => {
    const { calls } = hovered()
    const hold: HoldHandler = { open: () => true, move: (p) => void calls.push(`hold move ${p.x},${p.y}`), release: () => void calls.push('hold release'), cancel: vi.fn(), isOpen: () => false, dismiss: vi.fn() }
    r.module.setHoldHandler(hold)
    r.fire('pointerdown', down(10, 10))
    vi.advanceTimersByTime(500)
    r.fire('pointermove', { ...down(40, 10), buttons: 0 })
    frame()
    r.fire('pointerup', up(40, 10))
    expect(calls.filter((c) => c.startsWith('hover') || c.startsWith('hold'))).toEqual(['hold move 40,10', 'hold release'])
  })

  it('a handler without hover sees nothing and no frame or timer is started', () => {
    const h: PenHandler = { aim: vi.fn(), commit: vi.fn(), cancel: vi.fn() }
    r.module.setPenHandler(h)
    r.fire('pointermove', air(10, 10))
    r.fire('pointerleave', air(10, 10))
    expect(vi.getTimerCount()).toBe(0)
    expect(h.aim).not.toHaveBeenCalled()
    expect(h.cancel).not.toHaveBeenCalled()
  })

  it('the mouse still aims on hover and the finger still orbits; neither reaches the pen\'s hover', () => {
    const { calls } = hovered()
    const mouse: PenHandler = { aim: vi.fn(), commit: vi.fn(), cancel: vi.fn(), hover: vi.fn(), hoverEnd: vi.fn() }
    r.module.setMouseHandler(mouse)
    r.fire('pointermove', { pointerId: 1, pointerType: 'mouse', clientX: 50, clientY: 50, buttons: 0 })
    r.fire('pointerleave', { pointerId: 1, pointerType: 'mouse', clientX: 50, clientY: 50 })
    const back = state(r.view).back
    r.fire('pointerdown', touch(2, 400, 300))
    r.fire('pointermove', touch(2, 460, 300))
    r.fire('pointerup', touch(2, 460, 300))
    frame()
    expect(mouse.aim).toHaveBeenCalledTimes(1)
    expect(mouse.cancel).toHaveBeenCalledTimes(1)
    expect(mouse.hover).not.toHaveBeenCalled()
    expect(state(r.view).back).not.toEqual(back)
    expect(calls).toEqual([])
  })

  it('a new pen handler or dispose ends the hover with the handler that had it, and drops a waiting frame', () => {
    const { calls } = hovered()
    r.fire('pointermove', air(10, 10))
    frame()
    r.fire('pointermove', air(20, 20)) // waiting for its frame
    const next: PenHandler = { aim: vi.fn(), commit: vi.fn(), cancel: vi.fn(), hover: vi.fn(), hoverEnd: vi.fn() }
    r.module.setPenHandler(next)
    frame()
    expect(calls).toEqual(['hover 10,10', 'hoverEnd'])
    expect(next.hover).not.toHaveBeenCalled()
    r.fire('pointermove', air(30, 30))
    frame()
    r.fire('pointermove', air(40, 40))
    r.module.dispose()
    expect(next.hoverEnd).toHaveBeenCalledTimes(1)
    expect(vi.getTimerCount()).toBe(0)
    frame()
    expect(next.hover).toHaveBeenCalledTimes(1)
  })
})
