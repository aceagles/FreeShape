import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { PointerModule } from '../input/pointer'
import type { BoxDrag } from '../input/pointer'
import { ViewCamera } from '../viewport/camera'
import { SketchMode } from './mode'
import { SketchStore } from './store'
import type { SketchTransport } from './store'
import { FRONT, openedMessage, rectAndCircle } from './testFixture'

// FS-78: the pen's selection box in an open sketch. The fixture is a 60 x 48 rectangle (e1 bottom, e2 right, e3 top, e4
// left) with a circle e5 in the middle and a construction diagonal e6, drawn by a real SketchMode on an 800 x 600 view.

interface Rig {
  store: SketchStore
  mode: SketchMode
  canvas: HTMLCanvasElement
  parent: HTMLDivElement
  pointer: PointerModule
  sent: Record<string, unknown>[]
  drawn: (BoxDrag | null)[]
  fire: (type: string, init: PointerEventInit) => void
  at: (id: string) => { x: number; y: number }
}

function rig(): Rig {
  const view = new ViewCamera()
  view.resize(800, 600)
  const sent: Record<string, unknown>[] = []
  let listener: (m: Record<string, unknown>) => void = () => {}
  const transport: SketchTransport = { send: (m) => (sent.push(m), true), onSketch: (l) => ((listener = l), () => {}), onHello: () => () => {} }
  const store = new SketchStore(transport)
  const parent = document.createElement('div')
  const canvas = document.createElement('canvas')
  canvas.setPointerCapture = vi.fn() as unknown as typeof canvas.setPointerCapture
  parent.append(canvas)
  document.body.append(parent)
  const host = { view, requestRender: vi.fn(), pickPoint: () => null, modelCentre: () => view.target.clone(), fit: vi.fn() }
  const pointer = new PointerModule(canvas, host)
  const drawn: (BoxDrag | null)[] = []
  const mode = new SketchMode({ view, pointer, overlayParent: parent, requestRender: vi.fn(), modelBounds: () => null, drawBox: (b) => void drawn.push(b) }, store)
  listener(openedMessage(rectAndCircle(), FRONT))
  mode.update()
  const fire = (type: string, init: PointerEventInit) => canvas.dispatchEvent(new PointerEvent(type, { bubbles: true, cancelable: true, ...init }))
  const at = (id: string) => mode.report()!.screenOf('point', id)!
  return { store, mode, canvas, parent, pointer, sent, drawn, fire, at }
}

type P = { x: number; y: number }
const pen = (p: P): PointerEventInit => ({ pointerId: 7, pointerType: 'pen', clientX: p.x, clientY: p.y, pressure: 0.5 })
function drag(rg: Rig, a: P, b: P, type: 'pen' | 'touch' = 'pen') {
  const ev = (p: P): PointerEventInit => (type === 'pen' ? pen(p) : { pointerId: 3, pointerType: 'touch', clientX: p.x, clientY: p.y })
  rg.fire('pointerdown', ev(a))
  for (let i = 1; i <= 4; i++) rg.fire('pointermove', ev({ x: a.x + ((b.x - a.x) * i) / 4, y: a.y + ((b.y - a.y) * i) / 4 }))
  rg.fire('pointerup', ev(b))
}
const selected = (rg: Rig) => rg.store.getState().selected.map((h) => `${h.kind}:${h.id}`).sort()

/** The sketch's corners on screen: top left (p4), bottom right (p2), and the centre of the circle. */
function corners(rg: Rig) {
  const tl = rg.at('p4')
  const br = rg.at('p2')
  return { tl, br, c: rg.at('c1'), outTL: { x: tl.x - 40, y: tl.y - 40 }, outBR: { x: br.x + 40, y: br.y + 40 } }
}

let r: Rig
beforeEach(() => {
  r = rig()
})
afterEach(() => {
  r.mode.dispose()
  r.pointer.dispose()
  r.parent.remove()
})

describe('a pen drag in an open sketch that begins on empty space', () => {
  it('left to right round everything selects every line and curve (points are not taken), and draws the box meanwhile', () => {
    const k = corners(r)
    drag(r, k.outTL, k.outBR)
    expect(selected(r)).toEqual(['entity:e1', 'entity:e2', 'entity:e3', 'entity:e4', 'entity:e5', 'entity:e6'])
    expect(r.drawn[0]).toMatchObject({ x0: k.outTL.x, y0: k.outTL.y })
    expect(r.drawn.at(-1)).toBeNull()
    expect(r.store.getState().aimed).toBeNull()
    // nothing was dragged and nothing was sent to the server for it
    expect(r.sent.filter((m) => String(m['type']).startsWith('sketch.drag'))).toEqual([])
  })

  it('a window box over the left edge takes only the left edge; right to left it also takes the three lines it crosses', () => {
    const k = corners(r)
    // from outside the top left to a little inside the rectangle, short of the circle
    const inside = { x: k.tl.x + (k.c.x - k.tl.x) * 0.3, y: k.br.y + 40 }
    drag(r, k.outTL, inside)
    expect(selected(r)).toEqual(['entity:e4'])
    drag(r, { x: inside.x, y: k.outTL.y }, { x: k.outTL.x, y: inside.y })
    expect(selected(r)).toEqual(['entity:e1', 'entity:e3', 'entity:e4', 'entity:e6'])
  })

  it('single mode replaces the selection and an empty box clears it; Multi mode adds and an empty box changes nothing', () => {
    const k = corners(r)
    const empty: [P, P] = [{ x: k.outBR.x + 10, y: k.outBR.y + 10 }, { x: k.outBR.x + 60, y: k.outBR.y + 50 }]
    r.store.setSelection([{ kind: 'point', id: 'p3' }])
    const inside = { x: k.tl.x + (k.c.x - k.tl.x) * 0.3, y: k.br.y + 40 }
    drag(r, k.outTL, inside)
    expect(selected(r)).toEqual(['entity:e4'])
    drag(r, ...empty)
    expect(selected(r)).toEqual([])
    r.store.setMulti(true)
    r.store.setSelection([{ kind: 'point', id: 'p3' }])
    drag(r, k.outTL, inside)
    expect(selected(r)).toEqual(['entity:e4', 'point:p3'])
    drag(r, ...empty)
    expect(selected(r)).toEqual(['entity:e4', 'point:p3'])
  })

  it('a pointercancel takes the box away and leaves the selection; the next press on a point still drags it', () => {
    const k = corners(r)
    r.store.setSelection([{ kind: 'entity', id: 'e5' }])
    r.fire('pointerdown', pen(k.outTL))
    r.fire('pointermove', pen(k.c))
    expect(r.drawn.at(-1)).not.toBeNull()
    r.fire('pointercancel', pen(k.c))
    expect(r.drawn.at(-1)).toBeNull()
    expect(selected(r)).toEqual(['entity:e5'])
    // a box leaves the pen ready: a drag from a corner moves the corner, as before
    drag(r, k.outTL, k.outBR)
    r.drawn.length = 0
    drag(r, r.at('p3'), { x: r.at('p3').x + 60, y: r.at('p3').y - 30 })
    expect(r.drawn).toEqual([])
    expect(r.sent.some((m) => m['type'] === 'sketch.drag.begin' || String(m['type']).includes('drag'))).toBe(true)
  })
})

describe('a small box in a sketch that lifts over an item is an Aim', () => {
  // p3 is the rectangle's top right corner: 25 px right of it and 20 px above is outside the rectangle, 32 px away
  const beside = (rg: Rig) => ({ x: rg.at('p3').x + 25, y: rg.at('p3').y - 20 })

  it('the pen lands on empty space beside a corner point, steers onto it and lifts: the point replaces the selection', () => {
    r.store.setSelection([{ kind: 'entity', id: 'e5' }])
    drag(r, beside(r), r.at('p3'))
    expect(selected(r)).toEqual(['point:p3'])
    expect(r.store.getState().aimed).toBeNull()
    expect(r.drawn.at(-1)).toBeNull()
    // it was a pick, not a drag of the point
    expect(r.sent.filter((m) => String(m['type']).includes('drag'))).toEqual([])
  })

  it('the lift selects the point that is highlighted, even when the lift itself lands off it', () => {
    r.fire('pointerdown', pen(beside(r)))
    r.fire('pointermove', pen(r.at('p3')))
    expect(r.store.getState().aimed).toEqual({ kind: 'point', id: 'p3' })
    r.fire('pointerup', pen(beside(r)))
    expect(selected(r)).toEqual(['point:p3'])
  })

  it('Multi mode: the point is added, and the same again takes it out', () => {
    r.store.setMulti(true)
    r.store.setSelection([{ kind: 'entity', id: 'e5' }])
    drag(r, beside(r), r.at('p3'))
    expect(selected(r)).toEqual(['entity:e5', 'point:p3'])
    drag(r, beside(r), r.at('p3'))
    expect(selected(r)).toEqual(['entity:e5'])
  })

  it('the point is highlighted while the box is small, not once it has grown, and again when it shrinks back', () => {
    const p3 = r.at('p3')
    r.fire('pointerdown', pen(beside(r)))
    r.fire('pointermove', pen(p3))
    expect(r.store.getState().aimed).toEqual({ kind: 'point', id: 'p3' })
    r.fire('pointermove', pen(r.at('p1')))
    expect(r.store.getState().aimed).toBeNull()
    r.fire('pointermove', pen(p3))
    expect(r.store.getState().aimed).toEqual({ kind: 'point', id: 'p3' })
    r.fire('pointercancel', pen(p3))
    expect(r.store.getState().aimed).toBeNull()
  })

  it('a large box that lifts over a point still selects by the box (points are not taken)', () => {
    const k = corners(r)
    drag(r, k.outTL, r.at('p2'))
    expect(selected(r).every((s) => s.startsWith('entity:'))).toBe(true)
    expect(selected(r)).toContain('entity:e5')
  })
})

describe('a box that is no longer allowed when the pen lifts', () => {
  it('a drawing tool chosen while the box is open: the lift takes the box away and selects nothing', () => {
    const k = corners(r)
    r.store.setSelection([{ kind: 'point', id: 'p3' }])
    r.fire('pointerdown', pen(k.outTL))
    r.fire('pointermove', pen(k.outBR))
    expect(r.drawn.at(-1)).not.toBeNull()
    r.store.chooseTool('line')
    r.fire('pointerup', pen(k.outBR))
    expect(r.drawn.at(-1)).toBeNull()
    expect(selected(r).filter((s) => s.startsWith('entity'))).toEqual([])
  })

  it('a finger dragged while the box is open does not pan the sketch, so the box takes what was under it', () => {
    const k = corners(r)
    r.fire('pointerdown', pen(k.outTL))
    r.fire('pointermove', pen(k.outBR))
    const touch = (x: number, y: number): PointerEventInit => ({ pointerId: 3, pointerType: 'touch', clientX: x, clientY: y })
    r.fire('pointerdown', touch(300, 300))
    for (let i = 1; i <= 5; i++) r.fire('pointermove', touch(300 + 60 * i, 300 + 40 * i))
    r.fire('pointerup', touch(600, 500))
    expect(r.at('p4').x).toBeCloseTo(k.tl.x, 6)
    r.fire('pointerup', pen(k.outBR))
    expect(selected(r)).toEqual(['entity:e1', 'entity:e2', 'entity:e3', 'entity:e4', 'entity:e5', 'entity:e6'])
  })
})

describe('what stays as it was in a sketch', () => {
  it('a pen drag that begins on a line drags the line: no box', () => {
    const k = corners(r)
    const onLeft = { x: k.tl.x, y: (k.tl.y + k.br.y) / 2 + 30 }
    drag(r, onLeft, { x: onLeft.x - 80, y: onLeft.y })
    expect(r.drawn).toEqual([])
    expect(r.sent.some((m) => String(m['type']).includes('drag'))).toBe(true)
  })

  it('with a drawing tool or Dimension on, a pen drag from empty space is the tool’s: no box', () => {
    const k = corners(r)
    for (const tool of ['line', 'dimension']) {
      r.store.chooseTool(tool)
      drag(r, k.outTL, k.outBR)
      expect(r.drawn).toEqual([])
      r.store.toSelect()
    }
  })

  it('a finger drag from empty space pans the 2D sketch and selects nothing', () => {
    const k = corners(r)
    drag(r, k.outTL, { x: k.outTL.x + 100, y: k.outTL.y + 60 }, 'touch')
    expect(r.drawn).toEqual([])
    expect(selected(r)).toEqual([])
    expect(r.at('p4').x - k.tl.x).toBeCloseTo(100, 4)
  })
})
