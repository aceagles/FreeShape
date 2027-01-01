import { Vector3 } from 'three'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { PointerModule } from '../input/pointer'
import { HOVER_IDLE_MS } from '../input/penHover'
import { fixture } from '../test/fixtures'
import { studioBoxHits } from '../viewport/boxSelect'
import { ViewCamera, STANDARD_VIEWS } from '../viewport/camera'
import { PickIndex } from '../viewport/pick'
import type { PickFilter, PickKind, PickPointer } from '../viewport/pick'
import { buildScene } from '../viewport/scene'
import type { StudioOutputs } from '../wire'
import { wireSelection } from './aimCommit'
import { itemOf, SelectionStore } from './store'
import type { SelectionItem } from './store'

// I1.3: a pen held above the view shows what it is over in the pre-selection look (the Aim, which the viewport draws as the
// mouse's hover). A Part Studio on the Bracket with a real picker and a fixed camera (1024 x 768, iso, fitted), as in
// penBox.test.ts; an Assembly is wired by the same function. The pointer module's side (when hover and hoverEnd are sent)
// is in input/pointer.test.ts.

interface Rig {
  canvas: HTMLCanvasElement
  view: ViewCamera
  outputs: StudioOutputs
  selection: SelectionStore
  pointer: PointerModule
  index: PickIndex
  fire: (type: string, init: PointerEventInit) => void
}

function rig(): Rig {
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
  const selection = new SelectionStore()
  wireSelection(pointer, selection, (x, y, kind, filter) => index.pick(view, x, y, kind, filter), {
    hits: (b, filter) => studioBoxHits(outputs, new Set(index.partIds), view, b, filter),
    draw: () => {},
  })
  const fire = (type: string, init: PointerEventInit) => canvas.dispatchEvent(new PointerEvent(type, { bubbles: true, cancelable: true, ...init }))
  return { canvas, view, outputs, selection, pointer, index, fire }
}

let r: Rig
beforeEach(() => {
  vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout', 'requestAnimationFrame', 'cancelAnimationFrame'] })
  r = rig()
})
afterEach(() => {
  r.pointer.dispose()
  r.canvas.remove()
  vi.useRealTimers()
})

type P = { x: number; y: number }
const air = (x: number, y: number): PointerEventInit => ({ pointerId: 7, pointerType: 'pen', clientX: x, clientY: y, buttons: 0, pressure: 0 })
const down = (x: number, y: number): PointerEventInit => ({ pointerId: 7, pointerType: 'pen', clientX: x, clientY: y, buttons: 1, pressure: 0.5 })
const up = (x: number, y: number): PointerEventInit => ({ ...down(x, y), buttons: 0, pressure: 0 })
const mouseAt = (x: number, y: number): PointerEventInit => ({ pointerId: 20, pointerType: 'mouse', clientX: x, clientY: y, buttons: 0 })

/** The pen held above `p`, and the animation frame that sends its hover. */
function hover(rg: Rig, p: P) {
  rg.fire('pointermove', air(p.x, p.y))
  vi.advanceTimersToNextFrame()
}

/** A pen tap (down and up, no move) at `p`. */
function tap(rg: Rig, p: P) {
  rg.fire('pointerdown', down(p.x, p.y))
  rg.fire('pointerup', up(p.x, p.y))
}

const itemAt = (rg: Rig, p: P, pointer: PickPointer, filter?: PickFilter): SelectionItem | null => {
  const hit = rg.index.pick(rg.view, p.x, p.y, pointer, filter)
  return hit ? itemOf(hit) : null
}

/** The `skip`-th spot (on a 7 px grid) where `test` holds. */
function spot(test: (p: P) => boolean, skip = 0): P {
  let n = 0
  for (let y = 10; y < 760; y += 7) {
    for (let x = 10; x < 1015; x += 7) {
      if (test({ x, y }) && n++ === skip) return { x, y }
    }
  }
  throw new Error('no such spot')
}
const kindAt = (rg: Rig, kind: PickKind, skip = 0) => spot((p) => rg.index.pick(rg.view, p.x, p.y, 'pen')?.kind === kind, skip)
const empty = (rg: Rig) => spot((p) => rg.index.pick(rg.view, p.x, p.y, 'pen') === null)
const ids = (rg: Rig) => rg.selection.getState().items.map((i) => i.id)

describe('a pen held above the view', () => {
  it.each(['face', 'edge', 'vertex'] as const)('over a %s Aims at it, as the pen’s own pick there', (kind) => {
    const p = kindAt(r, kind)
    hover(r, p)
    const want = itemAt(r, p, 'pen')!
    expect(want.kind).toBe(kind)
    expect(r.selection.getAimed()?.id).toBe(want.id)
  })

  it('picks with the pen’s radius, not the mouse’s', () => {
    // a spot the pen reaches an edge or vertex from and the mouse does not reach the same item from
    const p = spot((q) => {
      const pen = itemAt(r, q, 'pen')
      return pen !== null && pen.kind !== 'face' && itemAt(r, q, 'mouse')?.id !== pen.id
    })
    hover(r, p)
    expect(r.selection.getAimed()?.id).toBe(itemAt(r, p, 'pen')!.id)
    expect(r.selection.getAimed()?.id).not.toBe(itemAt(r, p, 'mouse')?.id)
  })

  it('follows the Select filter: over a face with edges only it shows an edge or nothing, never the face', () => {
    const p = kindAt(r, 'face', 3)
    r.selection.setUserFilter(['edge'])
    hover(r, p)
    expect(r.selection.getAimed()?.id ?? null).toBe(itemAt(r, p, 'pen', ['edge'])?.id ?? null)
    expect(r.selection.getAimed()?.kind ?? 'edge').toBe('edge')
  })

  it('moves with the pen, and HOVER_IDLE_MS with no move takes it away', () => {
    const a = kindAt(r, 'face', 0)
    const b = spot((p) => {
      const it = itemAt(r, p, 'pen')
      return it?.kind === 'face' && it.id !== itemAt(r, a, 'pen')!.id
    })
    hover(r, a)
    expect(r.selection.getAimed()?.id).toBe(itemAt(r, a, 'pen')!.id)
    hover(r, b)
    expect(r.selection.getAimed()?.id).toBe(itemAt(r, b, 'pen')!.id)
    vi.advanceTimersByTime(HOVER_IDLE_MS + 20)
    expect(r.selection.getAimed()).toBeNull()
  })
})

describe('hover never changes the selection', () => {
  it('hovering over another face and leaving keeps the selection; the leave clears only the highlight', () => {
    const a = kindAt(r, 'face', 0)
    tap(r, a)
    const selected = ids(r)
    expect(selected).toHaveLength(1)
    const b = spot((p) => itemAt(r, p, 'pen')?.kind === 'face' && itemAt(r, p, 'pen')!.id !== selected[0])
    hover(r, b)
    expect(r.selection.getAimed()?.id).toBe(itemAt(r, b, 'pen')!.id)
    expect(ids(r)).toEqual(selected)
    r.fire('pointerleave', air(b.x, b.y))
    expect(r.selection.getAimed()).toBeNull()
    expect(ids(r)).toEqual(selected)
  })

  it('in Multi mode too: nothing is added while the pen hovers and after it goes', () => {
    r.selection.setMulti(true)
    const a = kindAt(r, 'face', 0)
    tap(r, a)
    const selected = ids(r)
    hover(r, kindAt(r, 'edge', 2))
    expect(r.selection.getAimed()?.kind).toBe('edge')
    expect(ids(r)).toEqual(selected)
    vi.advanceTimersByTime(HOVER_IDLE_MS + 20)
    expect(ids(r)).toEqual(selected)
  })

  it('a hover over a face, then a pen tap on empty space, commits nothing from the hover', () => {
    const commit = vi.spyOn(r.selection, 'commit')
    r.selection.setMulti(true)
    const a = kindAt(r, 'face', 0)
    const e = empty(r)
    hover(r, a)
    expect(r.selection.getAimed()).not.toBeNull()
    tap(r, e)
    expect(commit).toHaveBeenCalledTimes(1)
    expect(commit).toHaveBeenCalledWith(null)
    expect(ids(r)).toEqual([])
    expect(r.selection.getAimed()).toBeNull()
  })

  it('a hover over a face, then a pen tap on another face, selects the tapped face', () => {
    const a = kindAt(r, 'face', 0)
    const b = spot((p) => itemAt(r, p, 'pen')?.kind === 'face' && itemAt(r, p, 'pen')!.id !== itemAt(r, a, 'pen')!.id)
    hover(r, a)
    expect(r.selection.getAimed()?.id).toBe(itemAt(r, a, 'pen')!.id)
    tap(r, b)
    expect(ids(r)).toEqual([itemAt(r, b, 'pen')!.id])
  })
})

describe('while a dialog has the view', () => {
  it('the hover follows the active field’s filter, as the mouse’s does, and gives the field nothing', () => {
    const picker = vi.fn()
    r.selection.enterDialog()
    r.selection.setPickFilter(['edge'])
    r.selection.setFieldPicker(picker)
    const p = spot((q) => itemAt(r, q, 'pen')?.kind === 'face' && itemAt(r, q, 'pen', ['edge']) !== null)
    hover(r, p)
    expect(r.selection.getAimed()?.id).toBe(itemAt(r, p, 'pen', ['edge'])!.id)
    expect(r.selection.getAimed()?.kind).toBe('edge')
    r.fire('pointerleave', air(p.x, p.y))
    expect(r.selection.getAimed()).toBeNull()
    expect(picker).not.toHaveBeenCalled()
  })

  it('with no active field it shows nothing, as the mouse shows nothing', () => {
    r.selection.enterDialog()
    r.selection.setPickFilter([])
    r.selection.setFieldPicker(null)
    const p = kindAt(r, 'face', 0)
    r.fire('pointermove', mouseAt(p.x, p.y))
    expect(r.selection.getAimed()).toBeNull()
    hover(r, p)
    expect(r.selection.getAimed()).toBeNull()
    hover(r, kindAt(r, 'edge', 0))
    expect(r.selection.getAimed()).toBeNull()
    // a field that takes faces becomes active: the same hover now shows the face
    r.selection.setPickFilter(['face'])
    r.selection.setFieldPicker(vi.fn())
    hover(r, p)
    expect(r.selection.getAimed()?.id).toBe(itemAt(r, p, 'pen', ['face'])!.id)
  })
})
