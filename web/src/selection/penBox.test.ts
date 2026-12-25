import { Vector3 } from 'three'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { isSmallBox, PEN_BOX_SLOP, PEN_BOX_SMALL, PointerModule } from '../input/pointer'
import type { BoxDrag } from '../input/pointer'
import { fixture } from '../test/fixtures'
import { studioBoxHits } from '../viewport/boxSelect'
import { ViewCamera, STANDARD_VIEWS } from '../viewport/camera'
import { PickIndex } from '../viewport/pick'
import { buildScene } from '../viewport/scene'
import type { StudioOutputs } from '../wire'
import { wireSelection } from './aimCommit'
import { SelectionStore } from './store'
import type { SelectionItem } from './store'

// FS-78: the pen's selection box in a Part Studio (an Assembly is wired by the same function), on the Bracket with a real
// picker and a fixed camera (1024 x 768, iso, fitted). Tablet mode unless a test says otherwise: the pen's box is in both.

interface Rig {
  canvas: HTMLCanvasElement
  view: ViewCamera
  outputs: StudioOutputs
  selection: SelectionStore
  pointer: PointerModule
  index: PickIndex
  drawn: (BoxDrag | null)[]
  fire: (type: string, init: PointerEventInit) => void
}

function rig(desktop = false): Rig {
  const { outputs } = fixture('bracket')
  const built = buildScene(outputs)
  const view = new ViewCamera()
  view.resize(1024, 768)
  view.setBack(STANDARD_VIEWS['iso'])
  view.fit(built.fitBounds)
  const index = new PickIndex(outputs, built)
  const host = { view, pickPoint: () => null, modelCentre: () => new Vector3(), fit: vi.fn(), requestRender: vi.fn() }
  const canvas = document.createElement('canvas')
  canvas.setPointerCapture = (() => {}) as unknown as typeof canvas.setPointerCapture
  document.body.append(canvas)
  const pointer = new PointerModule(canvas, host)
  pointer.setDesktop(desktop)
  const selection = new SelectionStore()
  const drawn: (BoxDrag | null)[] = []
  wireSelection(pointer, selection, (x, y, kind, filter) => index.pick(view, x, y, kind, filter), {
    hits: (b, filter) => studioBoxHits(outputs, new Set(index.partIds), view, b, filter),
    draw: (b) => void drawn.push(b),
  })
  const fire = (type: string, init: PointerEventInit) => canvas.dispatchEvent(new PointerEvent(type, { bubbles: true, cancelable: true, ...init }))
  return { canvas, view, outputs, selection, pointer, index, drawn, fire }
}

let r: Rig
beforeEach(() => {
  r = rig()
})
afterEach(() => {
  r.pointer.dispose()
  r.canvas.remove()
})

type P = { x: number; y: number }
const pen = (x: number, y: number): PointerEventInit => ({ pointerId: 7, pointerType: 'pen', clientX: x, clientY: y, pressure: 0.5 })

/** A pen drag from `a` to `b` in a few moves, lifted at `b`. */
function drag(rg: Rig, a: P, b: P, type: 'pen' | 'touch' | 'mouse' = 'pen') {
  const at = (p: P): PointerEventInit => (type === 'pen' ? pen(p.x, p.y) : { pointerId: type === 'touch' ? 3 : 20, pointerType: type, clientX: p.x, clientY: p.y, button: 0 })
  rg.fire('pointerdown', at(a))
  for (let i = 1; i <= 4; i++) rg.fire('pointermove', at({ x: a.x + ((b.x - a.x) * i) / 4, y: a.y + ((b.y - a.y) * i) / 4 }))
  rg.fire('pointerup', at(b))
}

/** Where every drawn point of the model is on screen, by the camera itself. */
function extent(rg: Rig): { x0: number; y0: number; x1: number; y1: number } {
  let [x0, y0, x1, y1] = [Infinity, Infinity, -Infinity, -Infinity]
  for (const part of rg.outputs.parts) {
    const pos = part.mesh!.positions
    for (let i = 0; i < pos.length; i += 3) {
      const s = rg.view.project([pos[i]!, pos[i + 1]!, pos[i + 2]!])
      x0 = Math.min(x0, s.x)
      y0 = Math.min(y0, s.y)
      x1 = Math.max(x1, s.x)
      y1 = Math.max(y1, s.y)
    }
  }
  return { x0, y0, x1, y1 }
}

/** A spot where the pen picks a face, and its item id. */
function faceSpot(rg: Rig, skip = 0): P & { id: string } {
  let n = 0
  const seen = new Set<number>()
  for (let y = 10; y < 768; y += 14) {
    for (let x = 10; x < 1024; x += 14) {
      const hit = rg.index.pick(rg.view, x, y, 'pen')
      if (hit?.kind !== 'face' || seen.has(hit.index)) continue
      seen.add(hit.index)
      if (n++ === skip) {
        rg.fire('pointerdown', pen(x, y))
        const id = rg.selection.getAimed()!.id
        rg.fire('pointercancel', pen(x, y))
        return { x, y, id }
      }
    }
  }
  throw new Error('no face under the pen')
}

const kinds = (items: readonly SelectionItem[]) => [...new Set(items.map((i) => i.kind))].sort()
const ids = (rg: Rig) => rg.selection.getState().items.map((i) => i.id)

describe('a pen drag that begins on empty space', () => {
  it('left to right round the whole model draws a box and selects every face and edge, by the same hit test as the mouse’s box', () => {
    const e = extent(r)
    const a = { x: e.x0 - 30, y: e.y0 - 30 }
    const b = { x: e.x1 + 30, y: e.y1 + 30 }
    expect(r.index.pick(r.view, a.x, a.y, 'pen')).toBeNull()
    drag(r, a, b)
    const want = studioBoxHits(r.outputs, new Set(r.index.partIds), r.view, { x0: a.x, y0: a.y, x1: b.x, y1: b.y })
    expect(want.length).toBeGreaterThan(10)
    expect(ids(r)).toEqual(want.map((i) => i.id))
    expect(kinds(r.selection.getState().items)).toEqual(['edge', 'face'])
    // the box was drawn while it was dragged, from the press to the pen, and taken away at the lift
    expect(r.drawn[0]).toMatchObject({ x0: a.x, y0: a.y })
    expect(r.drawn.at(-1)).toBeNull()
    expect(r.selection.getAimed()).toBeNull()
  })

  it('a window box over part of the model takes only what is wholly inside; the same box right to left also takes what it touches', () => {
    const e = extent(r)
    const mid = (e.x0 + e.x1) / 2
    const a = { x: e.x0 - 30, y: e.y0 - 30 }
    const b = { x: mid, y: e.y1 + 30 }
    drag(r, a, b)
    const windowed = ids(r)
    drag(r, { x: b.x, y: a.y }, { x: a.x, y: b.y })
    const crossing = ids(r)
    expect(crossing.length).toBeGreaterThan(windowed.length)
    for (const id of windowed) expect(crossing).toContain(id)
    expect(crossing).toEqual(studioBoxHits(r.outputs, new Set(r.index.partIds), r.view, { x0: b.x, y0: a.y, x1: a.x, y1: b.y }).map((i) => i.id))
    // a crossing box is told apart for the drawing by its direction
    expect(r.drawn.filter((d) => d !== null).at(-1)!.x1).toBeLessThan(b.x)
  })

  it('single mode: the box replaces the selection, and a box with nothing in it clears it', () => {
    const f = faceSpot(r)
    drag(r, f, f)
    expect(ids(r)).toEqual([f.id])
    const e = extent(r)
    drag(r, { x: e.x0 - 30, y: e.y0 - 30 }, { x: e.x1 + 30, y: e.y1 + 30 })
    expect(ids(r).length).toBeGreaterThan(10)
    drag(r, { x: 5, y: 5 }, { x: 40, y: 40 })
    expect(ids(r)).toEqual([])
  })

  it('Multi mode: the box adds to the selection, keeps what was selected, and an empty box changes nothing', () => {
    const e = extent(r)
    const out = { x: e.x1 + 40, y: e.y1 + 40 }
    // an edge of the far half, picked on its own first
    r.selection.setMulti(true)
    const right = studioBoxHits(r.outputs, new Set(r.index.partIds), r.view, { x0: (e.x0 + e.x1) / 2, y0: e.y0 - 30, x1: out.x, y1: out.y })
    r.selection.addBox([right[0]!], false)
    drag(r, { x: e.x0 - 30, y: e.y0 - 30 }, { x: (e.x0 + e.x1) / 2, y: e.y1 + 30 })
    const after = ids(r)
    expect(after[0]).toBe(right[0]!.id)
    expect(after.length).toBeGreaterThan(1)
    drag(r, { x: 5, y: 5 }, { x: 40, y: 40 })
    expect(ids(r)).toEqual(after)
  })

  it('the Select filter decides what the box takes: edges only', () => {
    r.selection.setUserFilter(['edge'])
    const e = extent(r)
    drag(r, { x: e.x0 - 30, y: e.y0 - 30 }, { x: e.x1 + 30, y: e.y1 + 30 })
    expect(kinds(r.selection.getState().items)).toEqual(['edge'])
  })

  it('is the same in Desktop mode', () => {
    r.pointer.dispose()
    r.canvas.remove()
    r = rig(true)
    const e = extent(r)
    drag(r, { x: e.x0 - 30, y: e.y0 - 30 }, { x: e.x1 + 30, y: e.y1 + 30 })
    expect(ids(r).length).toBeGreaterThan(10)
  })

  it('a pointercancel takes the box away and leaves the selection as it was', () => {
    const f = faceSpot(r)
    drag(r, f, f)
    const e = extent(r)
    r.fire('pointerdown', pen(e.x0 - 30, e.y0 - 30))
    r.fire('pointermove', pen(e.x1, e.y1))
    expect(r.drawn.at(-1)).not.toBeNull()
    r.fire('pointercancel', pen(e.x1, e.y1))
    expect(r.drawn.at(-1)).toBeNull()
    expect(ids(r)).toEqual([f.id])
  })

  it('Escape takes the box away, and lifting the pen afterwards neither selects nor clears', () => {
    const f = faceSpot(r)
    drag(r, f, f)
    const e = extent(r)
    r.fire('pointerdown', pen(e.x0 - 30, e.y0 - 30))
    r.fire('pointermove', pen(e.x1, e.y1))
    window.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true }))
    expect(r.drawn.at(-1)).toBeNull()
    r.fire('pointerup', pen(e.x1 + 60, e.y1 + 60))
    expect(ids(r)).toEqual([f.id])
  })
})

describe('a small box that lifts over an item is an Aim (hold and steer)', () => {
  /** An empty spot and a face 28 px to its right: the pen lands on the first and steers onto the second. */
  function steer(rg: Rig, skip = 0): { from: P; to: P; id: string } {
    let n = 0
    for (let y = 10; y < 758; y += 7) {
      for (let x = 10; x < 980; x += 7) {
        if (rg.index.pick(rg.view, x, y, 'pen') !== null) continue
        const hit = rg.index.pick(rg.view, x + 28, y, 'pen')
        if (hit?.kind !== 'face' || n++ < skip) continue
        rg.fire('pointerdown', pen(x + 28, y))
        const id = rg.selection.getAimed()!.id
        rg.fire('pointercancel', pen(x + 28, y))
        return { from: { x, y }, to: { x: x + 28, y }, id }
      }
    }
    throw new Error('no empty spot beside a face')
  }

  it('the distance steered is past the box slop and under the small-box size', () => {
    expect(28).toBeGreaterThan(PEN_BOX_SLOP)
    expect(28).toBeLessThan(PEN_BOX_SMALL)
    expect(isSmallBox({ x0: 0, y0: 0, x1: 24, y1: 31 })).toBe(true)
    expect(isSmallBox({ x0: 0, y0: 0, x1: -24, y1: 33 })).toBe(false)
  })

  it('the pen lands on empty space beside a face, steers onto it and lifts: that face replaces the selection', () => {
    const other = faceSpot(r, 3)
    drag(r, other, other)
    const s = steer(r)
    expect(s.id).not.toBe(other.id)
    drag(r, s.from, s.to)
    expect(ids(r)).toEqual([s.id])
    expect(r.selection.getAimed()).toBeNull()
    expect(r.drawn.at(-1)).toBeNull()
  })

  it('the lift commits the face that is highlighted, even when the lift itself lands off it', () => {
    const s = steer(r)
    r.fire('pointerdown', pen(s.from.x, s.from.y))
    r.fire('pointermove', pen(s.to.x, s.to.y))
    expect(r.selection.getAimed()?.id).toBe(s.id)
    // the pointerup arrives over empty space (where the pen landed), with no move before it
    r.fire('pointerup', pen(s.from.x, s.from.y))
    expect(ids(r)).toEqual([s.id])
  })

  it('Escape during a small box takes the highlight away with the box, and the lift selects nothing', () => {
    const s = steer(r)
    r.fire('pointerdown', pen(s.from.x, s.from.y))
    r.fire('pointermove', pen(s.to.x, s.to.y))
    expect(r.selection.getAimed()?.id).toBe(s.id)
    window.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true }))
    expect(r.selection.getAimed()).toBeNull()
    expect(r.drawn.at(-1)).toBeNull()
    r.fire('pointerup', pen(s.to.x, s.to.y))
    expect(ids(r)).toEqual([])
  })

  it('a small right to left box that lifts over empty space is a box: drawn as crossing, and it clears in single mode', () => {
    const f = faceSpot(r)
    drag(r, f, f)
    drag(r, { x: 40, y: 30 }, { x: 20, y: 15 })
    const last = r.drawn.filter((d) => d !== null).at(-1)!
    expect(last.x1).toBeLessThan(last.x0)
    expect(ids(r)).toEqual([])
  })

  it('Multi mode: it toggles that one face, as a pen Commit does', () => {
    r.selection.setMulti(true)
    const s = steer(r)
    drag(r, s.from, s.to)
    expect(ids(r)).toEqual([s.id])
    drag(r, s.from, s.to)
    expect(ids(r)).toEqual([])
  })

  it('a small box that lifts over empty space is still a box: it clears in single mode', () => {
    const f = faceSpot(r)
    drag(r, f, f)
    drag(r, { x: 5, y: 5 }, { x: 25, y: 20 })
    expect(r.drawn.length).toBeGreaterThan(0)
    expect(ids(r)).toEqual([])
  })

  it('in a field that takes several items it is one pick for the field, not a box', () => {
    const one = vi.fn()
    const many = vi.fn()
    r.selection.enterDialog()
    r.selection.setPickFilter(['face'])
    r.selection.setDialogMulti(true)
    r.selection.setFieldPicker(one)
    r.selection.setFieldBoxPicker(many)
    const s = steer(r)
    drag(r, s.from, s.to)
    expect(many).not.toHaveBeenCalled()
    expect(one).toHaveBeenCalledTimes(1)
    expect((one.mock.calls[0]![0] as SelectionItem).id).toBe(s.id)
  })

  it('a large box that happens to lift over a face still selects by the box', () => {
    const e = extent(r)
    const a = { x: e.x0 - 30, y: e.y0 - 30 }
    const f = faceSpot(r, 2)
    expect(Math.hypot(f.x - a.x, f.y - a.y)).toBeGreaterThan(PEN_BOX_SMALL)
    drag(r, a, f)
    expect(ids(r)).toEqual(studioBoxHits(r.outputs, new Set(r.index.partIds), r.view, { x0: a.x, y0: a.y, x1: f.x, y1: f.y }).map((i) => i.id))
    expect(ids(r)).not.toEqual([f.id])
  })

  it('the Aim highlight shows while the box is small, goes when it grows past the size, and comes back when it shrinks', () => {
    const s = steer(r)
    r.fire('pointerdown', pen(s.from.x, s.from.y))
    r.fire('pointermove', pen(s.to.x, s.to.y))
    expect(r.drawn.at(-1)).not.toBeNull()
    expect(r.selection.getAimed()?.id).toBe(s.id)
    // far along the same line, still over the model or not: the box is all that shows
    const far = faceSpot2(r, s.from)
    r.fire('pointermove', pen(far.x, far.y))
    expect(r.selection.getAimed()).toBeNull()
    r.fire('pointermove', pen(s.to.x, s.to.y))
    expect(r.selection.getAimed()?.id).toBe(s.id)
    r.fire('pointercancel', pen(s.to.x, s.to.y))
    expect(r.selection.getAimed()).toBeNull()
  })
})

/** A spot on a face more than the small-box size away from `from`. */
function faceSpot2(rg: Rig, from: P): P {
  for (let y = 10; y < 768; y += 14) {
    for (let x = 10; x < 1024; x += 14) {
      if (Math.hypot(x - from.x, y - from.y) > PEN_BOX_SMALL + 20 && rg.index.pick(rg.view, x, y, 'pen')?.kind === 'face') return { x, y }
    }
  }
  throw new Error('no far face')
}

describe('what stays as it was', () => {
  it('a pen drag that begins on a face is an Aim: no box, and lifting on another face selects that face', () => {
    const a = faceSpot(r, 0)
    const b = faceSpot(r, 1)
    drag(r, a, b)
    expect(r.drawn).toEqual([])
    expect(ids(r)).toEqual([b.id])
  })

  it('a pen that moves no further than the slop from empty space still clears on its lift, with no box', () => {
    const f = faceSpot(r)
    drag(r, f, f)
    drag(r, { x: 5, y: 5 }, { x: 12, y: 10 })
    expect(r.drawn).toEqual([])
    expect(ids(r)).toEqual([])
  })

  it('a finger drag from empty space orbits and selects nothing; the mouse in Tablet mode draws no box', () => {
    const before = r.view.state().back
    const e = extent(r)
    drag(r, { x: e.x0 - 30, y: e.y0 - 30 }, { x: e.x1 + 30, y: e.y1 + 30 }, 'touch')
    expect(r.drawn).toEqual([])
    expect(ids(r)).toEqual([])
    expect(r.view.state().back).not.toEqual(before)
    drag(r, { x: 5, y: 5 }, { x: 300, y: 300 }, 'mouse')
    expect(r.drawn).toEqual([])
  })
})

describe('while a dialog has the view', () => {
  const whole = (rg: Rig) => {
    const e = extent(rg)
    drag(rg, { x: e.x0 - 30, y: e.y0 - 30 }, { x: e.x1 + 30, y: e.y1 + 30 })
  }

  it('a field that takes several edges gets every edge of the box in one call, and no face', () => {
    const one = vi.fn()
    const many = vi.fn()
    r.selection.enterDialog()
    r.selection.setPickFilter(['edge'])
    r.selection.setDialogMulti(true)
    r.selection.setFieldPicker(one)
    r.selection.setFieldBoxPicker(many)
    whole(r)
    expect(one).not.toHaveBeenCalled()
    expect(many).toHaveBeenCalledTimes(1)
    const got = many.mock.calls[0]![0] as SelectionItem[]
    expect(got.length).toBeGreaterThan(5)
    expect(kinds(got)).toEqual(['edge'])
    // the general selection is the dialog's to show: the box put nothing in it
    expect(ids(r)).toEqual([])
  })

  it('what the field already holds is not sent again (a box never removes)', () => {
    const many = vi.fn()
    r.selection.enterDialog()
    r.selection.setPickFilter(['edge'])
    r.selection.setDialogMulti(true)
    r.selection.setFieldPicker(vi.fn())
    r.selection.setFieldBoxPicker(many)
    whole(r)
    const first = many.mock.calls[0]![0] as SelectionItem[]
    r.selection.set(first.slice(0, 3))
    whole(r)
    const second = many.mock.calls[1]![0] as SelectionItem[]
    expect(second.map((i) => i.id)).toEqual(first.slice(3).map((i) => i.id))
  })

  it('a field that takes one item gets the first of the box only', () => {
    const many = vi.fn()
    r.selection.enterDialog()
    r.selection.setPickFilter(['face'])
    r.selection.setDialogMulti(false)
    r.selection.setFieldPicker(vi.fn())
    r.selection.setFieldBoxPicker(many)
    whole(r)
    expect((many.mock.calls[0]![0] as SelectionItem[]).map((i) => i.kind)).toEqual(['face'])
  })

  it('without a box picker the items go to the field’s picker one by one', () => {
    const one = vi.fn()
    r.selection.enterDialog()
    r.selection.setPickFilter(['face'])
    r.selection.setDialogMulti(true)
    r.selection.setFieldPicker(one)
    whole(r)
    expect(one.mock.calls.length).toBeGreaterThan(3)
    expect(one.mock.calls.every((c) => (c[0] as SelectionItem).kind === 'face')).toBe(true)
  })

  it('with no active field no box is drawn', () => {
    r.selection.enterDialog()
    r.selection.setPickFilter([])
    whole(r)
    expect(r.drawn).toEqual([])
  })
})
