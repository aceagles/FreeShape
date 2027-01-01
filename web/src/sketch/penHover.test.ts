import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { SketchPointerTool } from './store'
import { rig } from './tools/testRig'
import type { Rig } from './tools/testRig'
import type { Uv } from './wire'

// Pen hover in a sketch (card I1.4): a pen held above the view highlights what it is over and shows a picking tool's
// preview, and with a drawing tool on it shows the mark, its snap and the band to it. It never arms a drag or puts the pen
// down, and its end takes the highlight and the band away without ending the shape. Driven through the pointer module.
let r: Rig
beforeEach(() => {
  r = rig()
  vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout', 'requestAnimationFrame', 'cancelAnimationFrame'] })
})
afterEach(() => {
  vi.useRealTimers()
  r.dispose()
})

const frame = () => vi.advanceTimersToNextFrame()
/** The pen in the air at `p` (a move with no buttons), then the frame that sends it to `hover`. */
const hover = (p: { x: number; y: number }) => {
  r.fire('pointermove', { pointerId: 7, pointerType: 'pen', clientX: p.x, clientY: p.y, pressure: 0, buttons: 0 })
  frame()
}
/** The pen leaves the view: the hover ends at once. */
const leave = (p: { x: number; y: number }) => r.fire('pointerleave', { pointerId: 7, pointerType: 'pen', clientX: p.x, clientY: p.y, buttons: 0 })
const drags = () => r.sent.filter((m) => String(m['type']).startsWith('sketch.drag.'))
const screenOf = (kind: 'point' | 'entity', id: string) => r.mode.report()!.screenOf(kind, id)!
const close = (a: Uv, b: Uv, digits = 6) => {
  expect(a[0]).toBeCloseTo(b[0], digits)
  expect(a[1]).toBeCloseTo(b[1], digits)
}

describe('hover with Select the tool', () => {
  it('highlights the item under the pen, and its end takes the highlight away', () => {
    hover(screenOf('point', 'p3'))
    expect(r.store.getState().aimed).toEqual({ kind: 'point', id: 'p3' })
    hover({ x: 20, y: 20 })
    expect(r.store.getState().aimed).toBeNull()
    hover(screenOf('point', 'p3'))
    leave(screenOf('point', 'p3'))
    expect(r.store.getState().aimed).toBeNull()
    expect(r.store.getState().selected).toEqual([])
  })

  it('hovering a movable point never arms a drag: a press elsewhere that moves far drags nothing', () => {
    hover(screenOf('point', 'p3'))
    r.pen('pointerdown', { x: 20, y: 20 })
    for (let i = 1; i <= 5; i++) r.pen('pointermove', { x: 20 + i * 12, y: 20 })
    r.pen('pointerup', { x: 80, y: 20 })
    expect(drags()).toEqual([])
  })

  it('hovering never puts the pen down: a press on a movable point after a hover still drags it', () => {
    hover({ x: 20, y: 20 })
    hover(screenOf('point', 'p3'))
    const p = screenOf('point', 'p3')
    r.pen('pointerdown', p)
    for (let i = 1; i <= 5; i++) r.pen('pointermove', { x: p.x + i * 6, y: p.y })
    r.pen('pointerup', { x: p.x + 30, y: p.y })
    expect(drags()[0]).toMatchObject({ type: 'sketch.drag.begin', point: 'p3' })
  })

  it('a picking tool hears the hover as an Aim and shows its preview; the end clears the preview and tells the tool', () => {
    const aims: (string | null)[] = []
    const tool: SketchPointerTool = {
      commit: () => false,
      doubleTap: () => false,
      aim: (hit, uv, pointer) => {
        aims.push(hit ? `${pointer} ${hit.kind} ${hit.id}` : `${pointer} nothing${uv ? '' : ' (no uv)'}`)
        r.store.setPreview(hit ? { kind: 'trim', from: [0, 0], to: [60, 0] } : null)
      },
    }
    const off = r.store.addPointerTool(tool)
    hover(screenOf('entity', 'e1'))
    expect(aims).toEqual(['pen entity e1'])
    expect(r.store.getState().preview).toEqual({ kind: 'trim', from: [0, 0], to: [60, 0] })
    leave(screenOf('entity', 'e1'))
    expect(aims.at(-1)).toBe('pen nothing (no uv)')
    expect(r.store.getState().preview).toBeNull()
    off()
  })
})

describe('hover with the line tool on', () => {
  beforeEach(() => r.store.chooseTool('line'))

  it('shows the band from the first point and the snap marker, and the landing commits the point the hover showed', async () => {
    r.stroke(r.at([5, 30]))
    expect(r.mode.report()!.draw.picks).toHaveLength(1)
    // near p4 (0, 48): the hover snaps to it
    const near = r.at([0.3, 47.8])
    hover(near)
    r.mode.update()
    const shown = r.mode.report()!.draw.aim!
    expect(shown.snap).toBe('point')
    close(shown.uv, [0, 48])
    expect(r.parent.querySelector('[data-kind="band"]')).not.toBeNull()
    expect(r.parent.querySelector('[data-kind="aim"][data-snap="point"]')).not.toBeNull()
    expect(r.store.getState().drawing).toBe(1)
    expect(r.adds()).toHaveLength(0)
    // the real sequence: the pen lands where it hovered (hoverEnd goes first), Aims there and lifts
    r.pen('pointerdown', near)
    r.pen('pointerup', near)
    await r.flush()
    const m = r.adds()[0]!
    const picks = m['picks'] as Uv[]
    close(picks[1]!, shown.uv)
    expect(m['constraints']).toEqual([{ type: 'coincident', refs: ['$p1', 'p4'] }])
  })

  it('the hover end removes the band and the marker without ending the shape', () => {
    r.stroke(r.at([5, 30]))
    hover(r.at([25, 40]))
    r.mode.update()
    expect(r.parent.querySelector('[data-kind="band"]')).not.toBeNull()
    leave(r.at([25, 40]))
    r.mode.update()
    expect(r.mode.report()!.draw.aim).toBeNull()
    expect(r.parent.querySelector('[data-kind="band"]')).toBeNull()
    expect(r.parent.querySelector('[data-kind="aim"]')).toBeNull()
    expect(r.mode.report()!.draw.picks).toHaveLength(1)
    expect(r.store.getState().drawing).toBe(1)
    expect(r.store.getState().aimed).toBeNull()
  })

  it('a hover places nothing and never highlights an item under it', () => {
    hover(screenOf('point', 'p3'))
    r.mode.update()
    expect(r.mode.report()!.draw.aim).not.toBeNull()
    expect(r.mode.report()!.draw.picks).toHaveLength(0)
    expect(r.store.getState().aimed).toBeNull()
    expect(r.adds()).toHaveLength(0)
  })

  it('a hover outside the view drops the aim', () => {
    r.stroke(r.at([5, 30]))
    hover(r.at([25, 40]))
    expect(r.mode.report()!.draw.aim).not.toBeNull()
    hover({ x: -100, y: 20 })
    expect(r.mode.report()!.draw.aim).toBeNull()
    expect(r.mode.report()!.draw.picks).toHaveLength(1)
  })

  it('a tool chosen mid-hover: the highlight from before goes, and the hover then aims the tool', () => {
    r.store.chooseTool('select')
    hover(screenOf('point', 'p3'))
    expect(r.store.getState().aimed).toEqual({ kind: 'point', id: 'p3' })
    r.store.chooseTool('line')
    hover(r.at([25, 40]))
    expect(r.store.getState().aimed).toBeNull()
    expect(r.mode.report()!.draw.aim).not.toBeNull()
    leave(r.at([25, 40]))
    expect(r.mode.report()!.draw.aim).toBeNull()
  })
})
