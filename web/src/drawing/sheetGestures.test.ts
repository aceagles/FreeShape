import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { DOUBLE_TAP_MS, SheetGestures } from './sheetGestures'

let el: HTMLDivElement
let clock = 0
let g: SheetGestures
const h = { pan: vi.fn(), zoom: vi.fn(), tap: vi.fn(), doubleTap: vi.fn() }

function fire(type: string, id: number, x: number, y: number, kind = 'touch', button = 0): void {
  el.dispatchEvent(new PointerEvent(type, { bubbles: true, cancelable: true, pointerId: id, pointerType: kind, clientX: x, clientY: y, button }))
}

beforeEach(() => {
  el = document.createElement('div')
  document.body.append(el)
  for (const f of Object.values(h)) f.mockReset()
  clock = 0
  g = new SheetGestures(el, h, () => clock)
})
afterEach(() => {
  g.dispose()
  el.remove()
})

describe('sheet gestures', () => {
  it('a finger drag pans by the movement and is not a tap', () => {
    fire('pointerdown', 1, 100, 100)
    fire('pointermove', 1, 120, 100)
    fire('pointermove', 1, 150, 90)
    fire('pointerup', 1, 150, 90)
    expect(h.pan).toHaveBeenCalled()
    const [dx, dy] = h.pan.mock.calls.reduce(([a, b], [x, y]) => [a + x, b + y], [0, 0])
    expect(dx).toBe(50)
    expect(dy).toBe(-10)
    expect(h.tap).not.toHaveBeenCalled()
  })

  it('two fingers spreading zoom in about their middle, and are not a tap', () => {
    fire('pointerdown', 1, 90, 100)
    fire('pointerdown', 2, 110, 100)
    fire('pointermove', 1, 60, 100)
    fire('pointermove', 2, 140, 100)
    fire('pointerup', 1, 60, 100)
    fire('pointerup', 2, 140, 100)
    const factor = h.zoom.mock.calls.reduce((a, [f]) => a * f, 1)
    expect(factor).toBeCloseTo(4)
    expect(h.zoom.mock.calls.at(-1)![1]).toBe(100)
    expect(h.tap).not.toHaveBeenCalled()
  })

  it('a short still press is a tap, two close together a double tap', () => {
    fire('pointerdown', 1, 50, 60)
    fire('pointerup', 1, 52, 61)
    expect(h.tap).toHaveBeenCalledWith(50, 60)
    expect(h.doubleTap).not.toHaveBeenCalled()
    clock += DOUBLE_TAP_MS / 2
    fire('pointerdown', 1, 55, 62)
    fire('pointerup', 1, 55, 62)
    expect(h.doubleTap).toHaveBeenCalledTimes(1)
    clock += DOUBLE_TAP_MS * 2
    fire('pointerdown', 1, 55, 62)
    fire('pointerup', 1, 55, 62)
    expect(h.doubleTap).toHaveBeenCalledTimes(1)
  })

  it('the pen taps but never pans', () => {
    fire('pointerdown', 7, 10, 10, 'pen')
    fire('pointermove', 7, 80, 80, 'pen')
    fire('pointerup', 7, 80, 80, 'pen')
    expect(h.pan).not.toHaveBeenCalled()
    expect(h.tap).not.toHaveBeenCalled()
    fire('pointerdown', 7, 10, 10, 'pen')
    fire('pointerup', 7, 10, 10, 'pen')
    expect(h.tap).toHaveBeenCalledWith(10, 10)
  })

  it('the wheel zooms at the pointer', () => {
    el.dispatchEvent(new WheelEvent('wheel', { bubbles: true, cancelable: true, clientX: 30, clientY: 40, deltaY: -100 }))
    expect(h.zoom).toHaveBeenCalledTimes(1)
    expect(h.zoom.mock.calls[0]![0]).toBeGreaterThan(1)
    expect(h.zoom.mock.calls[0]!.slice(1)).toEqual([30, 40])
  })
})
