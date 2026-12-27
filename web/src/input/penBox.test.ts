import { Vector3 } from 'three'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { ViewCamera } from '../viewport/camera'
import { HOLD_SLOP, HOLD_TIME, PEN_BOX_SLOP, PointerModule } from './pointer'
import type { HandleHandler, HoldHandler, PenHandler, TapHandler } from './pointer'

// FS-78: the pen's selection box as the pointer module sees it. The handler only records what it is sent and says whether
// it takes a box; what a box selects is tested with the views (selection/penBox.test.ts, sketch/penBox.test.ts).

interface Rig {
  canvas: HTMLCanvasElement
  view: ViewCamera
  module: PointerModule
  calls: string[]
  handler: PenHandler
  fire: (type: string, init: PointerEventInit) => void
}

function rig(takesBox = true): Rig {
  const view = new ViewCamera()
  view.resize(800, 600)
  const host = { view, pickPoint: () => new Vector3(), modelCentre: () => new Vector3(), fit: vi.fn(), requestRender: vi.fn() }
  const canvas = document.createElement('canvas')
  canvas.setPointerCapture = vi.fn() as unknown as typeof canvas.setPointerCapture
  document.body.append(canvas)
  const module = new PointerModule(canvas, host)
  const calls: string[] = []
  const handler: PenHandler = {
    aim: (p) => void calls.push(`aim ${p.x},${p.y}`),
    commit: (p) => void calls.push(`commit ${p.x},${p.y}`),
    cancel: () => void calls.push('cancel'),
    boxStart: (p, origin) => {
      calls.push(`boxStart ${p.x},${p.y} from ${origin.x},${origin.y}`)
      return takesBox
    },
    boxMove: (b) => void calls.push(`boxMove ${b.x0},${b.y0} ${b.x1},${b.y1}`),
    boxEnd: (b, additive) => void calls.push(`boxEnd ${b.x0},${b.y0} ${b.x1},${b.y1} ${additive}`),
    boxCancel: () => void calls.push('boxCancel'),
  }
  const fire = (type: string, init: PointerEventInit) => canvas.dispatchEvent(new PointerEvent(type, { bubbles: true, cancelable: true, ...init }))
  return { canvas, view, module, calls, handler, fire }
}

const pen = (x: number, y: number): PointerEventInit => ({ pointerId: 7, pointerType: 'pen', clientX: x, clientY: y, pressure: 0.5 })
const touch = (x: number, y: number): PointerEventInit => ({ pointerId: 3, pointerType: 'touch', clientX: x, clientY: y })
const mouse = (x: number, y: number): PointerEventInit => ({ pointerId: 20, pointerType: 'mouse', clientX: x, clientY: y, button: 0 })

let r: Rig
afterEach(() => {
  r.module.dispose()
  r.canvas.remove()
  vi.useRealTimers()
})

describe('the pen and the selection box', () => {
  beforeEach(() => {
    r = rig()
    r.module.setPenHandler(r.handler)
  })

  it('a press that stays within the slop is an Aim that Commits on release, as before', () => {
    r.fire('pointerdown', pen(100, 100))
    r.fire('pointermove', pen(100 + PEN_BOX_SLOP, 100))
    r.fire('pointerup', pen(100 + PEN_BOX_SLOP, 100))
    expect(r.calls).toEqual(['aim 100,100', `aim ${100 + PEN_BOX_SLOP},100`, `commit ${100 + PEN_BOX_SLOP},100`])
  })

  it('past the slop the handler is asked once, with where the pen went down; a box then gets every move and the release, and no Aim or Commit', () => {
    r.fire('pointerdown', pen(100, 100))
    r.fire('pointermove', pen(120, 110))
    r.fire('pointermove', pen(200, 180))
    r.fire('pointerup', pen(210, 190))
    expect(r.calls).toEqual(['aim 100,100', 'boxStart 120,110 from 100,100', 'boxMove 100,100 120,110', 'boxMove 100,100 200,180', 'boxEnd 100,100 210,190 false'])
  })

  it('the box keeps its direction: a drag to the left ends with x1 below x0', () => {
    r.fire('pointerdown', pen(300, 100))
    r.fire('pointermove', pen(200, 150))
    r.fire('pointerup', pen(180, 160))
    expect(r.calls.at(-1)).toBe('boxEnd 300,100 180,160 false')
  })

  it('a pointercancel ends the box: nothing is selected and nothing is committed', () => {
    r.fire('pointerdown', pen(100, 100))
    r.fire('pointermove', pen(160, 160))
    r.fire('pointercancel', pen(160, 160))
    expect(r.calls.slice(-2)).toEqual(['boxCancel', 'cancel'])
    expect(r.calls.some((c) => c.startsWith('boxEnd') || c.startsWith('commit'))).toBe(false)
    // the next press starts fresh
    r.calls.length = 0
    r.fire('pointerdown', pen(50, 50))
    r.fire('pointerup', pen(50, 50))
    expect(r.calls).toEqual(['aim 50,50', 'commit 50,50'])
  })

  it('Escape ends the box and keeps the key from anything else; the rest of the press does nothing and its release commits nothing', () => {
    const outside = vi.fn()
    window.addEventListener('keydown', outside)
    r.fire('pointerdown', pen(100, 100))
    r.fire('pointermove', pen(160, 160))
    window.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true }))
    expect(r.calls.at(-1)).toBe('boxCancel')
    expect(outside).not.toHaveBeenCalled()
    r.fire('pointermove', pen(220, 220))
    r.fire('pointerup', pen(220, 220))
    expect(r.calls.slice(-2)).toEqual(['boxCancel', 'cancel'])
    // with no box open Escape is everyone else's again
    window.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true }))
    expect(outside).toHaveBeenCalledTimes(1)
    window.removeEventListener('keydown', outside)
  })

  it('a handler swapped while its box is open has the box cancelled, and the new handler gets nothing of that press', () => {
    const other: PenHandler = { aim: vi.fn(), commit: vi.fn(), cancel: vi.fn(), boxMove: vi.fn(), boxEnd: vi.fn() }
    r.fire('pointerdown', pen(100, 100))
    r.fire('pointermove', pen(160, 160))
    r.module.setPenHandler(other)
    expect(r.calls.at(-1)).toBe('boxCancel')
    r.fire('pointermove', pen(200, 200))
    r.fire('pointerup', pen(200, 200))
    expect(other.aim).not.toHaveBeenCalled()
    expect(other.commit).not.toHaveBeenCalled()
    expect(other.boxEnd).not.toHaveBeenCalled()
  })

  it('a press held still opens the hold menu, not a box, and its later movement is the menu’s', () => {
    vi.useFakeTimers()
    const hold = { open: vi.fn(() => true), move: vi.fn(), release: vi.fn(), cancel: vi.fn(), isOpen: () => false, dismiss: vi.fn() }
    r.module.setHoldHandler(hold)
    r.fire('pointerdown', pen(100, 100))
    r.fire('pointermove', pen(100 + HOLD_SLOP - 1, 100))
    vi.advanceTimersByTime(HOLD_TIME + 1)
    expect(hold.open).toHaveBeenCalled()
    r.fire('pointermove', pen(200, 200))
    r.fire('pointerup', pen(200, 200))
    expect(r.calls.some((c) => c.startsWith('box'))).toBe(false)
    expect(hold.release).toHaveBeenCalled()
  })

  it('the box slop is beyond the hold slop, so a press being timed for a hold never becomes a box', () => {
    expect(PEN_BOX_SLOP).toBeGreaterThan(HOLD_SLOP)
  })

  it('a finger drag never asks for a box: it orbits', () => {
    const before = r.view.state()
    r.fire('pointerdown', touch(100, 100))
    for (let i = 1; i <= 5; i++) r.fire('pointermove', touch(100 + 20 * i, 100 + 10 * i))
    r.fire('pointerup', touch(200, 150))
    expect(r.calls).toEqual([])
    expect(r.view.state().back).not.toEqual(before.back)
  })

  it('the mouse in Tablet mode never asks for a box, whatever its handler offers', () => {
    r.module.setMouseHandler(r.handler)
    r.fire('pointerdown', mouse(100, 100))
    r.fire('pointermove', mouse(200, 200))
    r.fire('pointerup', mouse(200, 200))
    expect(r.calls.some((c) => c.startsWith('box'))).toBe(false)
    expect(r.calls.at(-1)).toBe('commit 200,200')
  })
})

describe('Ruler mode and the pen’s box', () => {
  const ruler = () => {
    const h = (): PenHandler => ({ aim: vi.fn(), commit: vi.fn(), cancel: vi.fn() })
    return { pen: h(), mouse: h(), tap: { tap: vi.fn<TapHandler['tap']>(), undoTap: vi.fn<TapHandler['undoTap']>() }, handle: { press: vi.fn<HandleHandler['press']>(() => false), move: vi.fn<HandleHandler['move']>(), release: vi.fn<HandleHandler['release']>(), cancel: vi.fn<HandleHandler['cancel']>() } }
  }
  beforeEach(() => {
    r = rig()
    r.module.setPenHandler(r.handler)
  })

  it('Ruler mode turned on while a box is open cancels the box with the handler that drew it; the ruler gets nothing of that press', () => {
    const on = ruler()
    r.fire('pointerdown', pen(100, 100))
    r.fire('pointermove', pen(160, 160))
    r.module.setRulerMode(on)
    expect(r.calls.at(-1)).toBe('boxCancel')
    r.fire('pointermove', pen(200, 200))
    r.fire('pointerup', pen(200, 200))
    expect(on.pen.aim).not.toHaveBeenCalled()
    expect(on.pen.commit).not.toHaveBeenCalled()
    expect(r.calls.filter((c) => c === 'boxCancel')).toHaveLength(1)
  })

  it('Ruler mode turned off while the ruler’s pen handler has a box open cancels that box', () => {
    const on = ruler()
    on.pen.boxStart = () => true
    on.pen.boxMove = vi.fn()
    on.pen.boxEnd = vi.fn()
    on.pen.boxCancel = vi.fn()
    r.module.setRulerMode(on)
    r.fire('pointerdown', pen(100, 100))
    r.fire('pointermove', pen(160, 160))
    r.module.setRulerMode(null)
    expect(on.pen.boxCancel).toHaveBeenCalledTimes(1)
    r.fire('pointerup', pen(160, 160))
    expect(on.pen.boxEnd).not.toHaveBeenCalled()
    expect(r.calls.some((c) => c.startsWith('boxEnd') || c.startsWith('commit'))).toBe(false)
  })
})

describe('fingers while the pen draws a box', () => {
  const finger = (id: number, x: number, y: number): PointerEventInit => ({ pointerId: id, pointerType: 'touch', clientX: x, clientY: y })
  const mocks = () => ({
    tap: { tap: vi.fn<TapHandler['tap']>(), undoTap: vi.fn<TapHandler['undoTap']>() },
    hold: { open: vi.fn<HoldHandler['open']>(() => true), move: vi.fn<HoldHandler['move']>(), release: vi.fn<HoldHandler['release']>(), cancel: vi.fn<HoldHandler['cancel']>(), isOpen: () => false, dismiss: vi.fn<HoldHandler['dismiss']>() },
    handle: { press: vi.fn<HandleHandler['press']>(() => false), move: vi.fn<HandleHandler['move']>(), release: vi.fn<HandleHandler['release']>(), cancel: vi.fn<HandleHandler['cancel']>() },
  })
  let tap: ReturnType<typeof mocks>['tap']
  let hold: ReturnType<typeof mocks>['hold']
  let handle: ReturnType<typeof mocks>['handle']
  beforeEach(() => {
    vi.useFakeTimers()
    r = rig()
    r.module.setPenHandler(r.handler)
    ;({ tap, hold, handle } = mocks())
    r.module.setTapHandler(tap)
    r.module.setHoldHandler(hold)
    r.module.setHandleHandler(handle)
  })
  const openBox = () => {
    r.fire('pointerdown', pen(100, 100))
    r.fire('pointermove', pen(200, 200))
  }

  it('a finger that lands and drags does not move the camera, and the box ends where the pen lifts', () => {
    openBox()
    const before = JSON.stringify(r.view.state())
    r.fire('pointerdown', finger(1, 400, 300))
    for (let i = 1; i <= 5; i++) r.fire('pointermove', finger(1, 400 + 20 * i, 300 + 12 * i))
    r.fire('pointerup', finger(1, 500, 360))
    expect(JSON.stringify(r.view.state())).toBe(before)
    r.fire('pointerup', pen(220, 220))
    expect(r.calls.at(-1)).toBe('boxEnd 100,100 220,220 false')
  })

  it('two fingers do not pan, zoom or roll', () => {
    openBox()
    const before = JSON.stringify(r.view.state())
    r.fire('pointerdown', finger(1, 300, 300))
    r.fire('pointerdown', finger(2, 500, 300))
    r.fire('pointermove', finger(1, 250, 350))
    r.fire('pointermove', finger(2, 560, 240))
    r.fire('pointerup', finger(1, 250, 350))
    r.fire('pointerup', finger(2, 560, 240))
    expect(JSON.stringify(r.view.state())).toBe(before)
  })

  it('a finger tap selects nothing, a finger held still opens no hold menu, and a finger takes no Drag handle', () => {
    openBox()
    r.fire('pointerdown', finger(1, 400, 300))
    r.fire('pointerup', finger(1, 400, 300))
    expect(tap.tap).not.toHaveBeenCalled()
    r.fire('pointerdown', finger(2, 420, 320))
    vi.advanceTimersByTime(HOLD_TIME + 50)
    expect(hold.open).not.toHaveBeenCalled()
    r.fire('pointerup', finger(2, 420, 320))
    expect(handle.press).not.toHaveBeenCalledWith(expect.anything(), 'touch')
  })

  it('a finger already down when the box opens stops navigating, is no tap, and opens no hold menu', () => {
    r.fire('pointerdown', finger(1, 400, 300))
    handle.press.mockClear()
    openBox()
    const before = JSON.stringify(r.view.state())
    r.fire('pointermove', finger(1, 460, 340))
    vi.advanceTimersByTime(HOLD_TIME + 50)
    r.fire('pointerup', finger(1, 460, 340))
    expect(JSON.stringify(r.view.state())).toBe(before)
    expect(hold.open).not.toHaveBeenCalled()
    expect(tap.tap).not.toHaveBeenCalled()
  })

  it('once the pen has lifted, a finger navigates and taps again', () => {
    openBox()
    r.fire('pointerdown', finger(1, 400, 300))
    r.fire('pointerup', pen(220, 220))
    r.fire('pointerup', finger(1, 400, 300))
    const before = JSON.stringify(r.view.state())
    r.fire('pointerdown', finger(2, 400, 300))
    for (let i = 1; i <= 5; i++) r.fire('pointermove', finger(2, 400 + 20 * i, 300))
    r.fire('pointerup', finger(2, 500, 300))
    expect(JSON.stringify(r.view.state())).not.toBe(before)
  })
})

describe('a pen handler that refuses the box (the press began on an item)', () => {
  beforeEach(() => {
    r = rig(false)
    r.module.setPenHandler(r.handler)
  })

  it('is asked once, and the press stays an Aim that Commits where the pen lifts', () => {
    r.fire('pointerdown', pen(100, 100))
    r.fire('pointermove', pen(140, 140))
    r.fire('pointermove', pen(180, 180))
    r.fire('pointerup', pen(180, 180))
    expect(r.calls).toEqual(['aim 100,100', 'boxStart 140,140 from 100,100', 'aim 140,140', 'aim 180,180', 'commit 180,180'])
  })

  it('a handler with no box methods is never a box', () => {
    const plain: PenHandler = { aim: vi.fn(), commit: vi.fn(), cancel: vi.fn() }
    r.module.setPenHandler(plain)
    r.fire('pointerdown', pen(100, 100))
    r.fire('pointermove', pen(180, 180))
    r.fire('pointerup', pen(180, 180))
    expect(plain.aim).toHaveBeenCalledTimes(2)
    expect(plain.commit).toHaveBeenCalledTimes(1)
  })
})
