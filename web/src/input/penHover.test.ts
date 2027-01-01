import { describe, expect, it } from 'vitest'
import { isPenHoverEnd, isPenHoverMove } from './penHover'

const ev = (type: string, init: PointerEventInit) => new PointerEvent(type, init)

describe('isPenHoverMove', () => {
  it('is a pen move with no buttons, whatever its pressure', () => {
    expect(isPenHoverMove(ev('pointermove', { pointerType: 'pen', buttons: 0 }))).toBe(true)
    expect(isPenHoverMove(ev('pointermove', { pointerType: 'pen', buttons: 0, pressure: 0.2 }))).toBe(true)
  })

  it('is not a pen touching, a barrel button, another event, the mouse or a finger', () => {
    expect(isPenHoverMove(ev('pointermove', { pointerType: 'pen', buttons: 1 }))).toBe(false)
    expect(isPenHoverMove(ev('pointermove', { pointerType: 'pen', buttons: 2 }))).toBe(false)
    expect(isPenHoverMove(ev('pointerover', { pointerType: 'pen', buttons: 0 }))).toBe(false)
    expect(isPenHoverMove(ev('pointermove', { pointerType: 'mouse', buttons: 0 }))).toBe(false)
    expect(isPenHoverMove(ev('pointermove', { pointerType: 'touch', buttons: 0 }))).toBe(false)
  })
})

describe('isPenHoverEnd', () => {
  it('is the pen leaving or cancelled, not pointerout, and not the mouse', () => {
    expect(isPenHoverEnd(ev('pointerleave', { pointerType: 'pen' }))).toBe(true)
    expect(isPenHoverEnd(ev('pointercancel', { pointerType: 'pen' }))).toBe(true)
    expect(isPenHoverEnd(ev('pointerout', { pointerType: 'pen' }))).toBe(false)
    expect(isPenHoverEnd(ev('pointerleave', { pointerType: 'mouse' }))).toBe(false)
  })
})
