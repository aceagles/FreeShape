import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { PointerModule } from '../input/pointer'
import { ViewCamera } from '../viewport/camera'
import { applyLive, predict } from './predict'
import { SketchMode } from './mode'
import { SketchStore } from './store'
import type { SketchTransport } from './store'
import { FRONT, openedMessage, rectAndCircle } from './testFixture'
import { constructionPlan, deletionIds, isMovable } from './select'
import type { Uv } from './wire'

// Moving in a sketch (card I7.9): a pen press that goes past 6 px on a movable item drags it, a short one is an Aim and
// selects, a finger never drags the item and moves it only by its Drag handle, and what is drawn is always a solved sketch
// carried on to the pointer (FS-78).
type Msg = Record<string, unknown>
interface Rig {
  store: SketchStore
  mode: SketchMode
  pointer: PointerModule
  view: ViewCamera
  say: (m: Msg) => void
  sent: Msg[]
  /** Run the animation frame the drag has asked for; false when it asked for none. */
  frame: () => boolean
  /** Whether messages go out (the connection is up). */
  online: (up: boolean) => void
  fire: (type: string, init: PointerEventInit) => void
  at: (kind: 'point' | 'entity' | 'dimension', id: string) => { x: number; y: number }
}

let r: Rig
let parent: HTMLDivElement

function rig(): Rig {
  const view = new ViewCamera()
  view.resize(800, 600)
  const sent: Msg[] = []
  let up = true
  const listeners = new Set<(m: Msg) => void>()
  const transport: SketchTransport = {
    send: (m) => up && (sent.push(m), true),
    onSketch: (l) => (listeners.add(l), () => listeners.delete(l)),
    onHello: () => () => {},
    stamp: () => 1234,
  }
  const frames = new Map<number, () => void>()
  let asked = 0
  const store = new SketchStore(transport, { request: (step) => (frames.set(++asked, step), asked), cancel: (id) => void frames.delete(id) })
  const frame = (): boolean => {
    const steps = [...frames.values()]
    frames.clear()
    steps.forEach((f) => f())
    return steps.length > 0
  }
  parent = document.createElement('div')
  const canvas = document.createElement('canvas')
  canvas.setPointerCapture = vi.fn() as unknown as typeof canvas.setPointerCapture
  parent.append(canvas)
  document.body.append(parent)
  const host = { view, requestRender: vi.fn(), pickPoint: () => null, modelCentre: () => view.target.clone(), fit: vi.fn() }
  const pointer = new PointerModule(canvas, host)
  const mode = new SketchMode({ view, pointer, overlayParent: parent, requestRender: vi.fn(), modelBounds: () => null }, store)
  const say = (m: Msg) => listeners.forEach((l) => l(m))
  say(openedMessage(rectAndCircle(), FRONT))
  mode.update()
  const fire = (type: string, init: PointerEventInit) => canvas.dispatchEvent(new PointerEvent(type, { bubbles: true, cancelable: true, ...init }))
  const at = (kind: 'point' | 'entity' | 'dimension', id: string) => mode.report()!.screenOf(kind, id)!
  return { store, mode, pointer, view, say, sent, frame, online: (v) => (up = v), fire, at }
}

beforeEach(() => {
  r = rig()
})
afterEach(() => {
  r.mode.dispose()
  r.pointer.dispose()
  parent.remove()
})

const pen = (x: number, y: number): PointerEventInit => ({ pointerId: 7, pointerType: 'pen', clientX: x, clientY: y, pressure: 0.5 })
const finger = (x: number, y: number): PointerEventInit => ({ pointerId: 3, pointerType: 'touch', clientX: x, clientY: y })
const types = (): unknown[] => r.sent.map((m) => m['type'])
const dragMessages = (): Msg[] => r.sent.filter((m) => String(m['type']).startsWith('sketch.drag.'))

/** The server takes the drag on; `follow` is how each point goes with the pointer: [du/dx, dv/dx, du/dy, dv/dy]. */
const begun = (follow: Record<string, number[]> = {}, radii: Record<string, number[]> = {}): Msg => ({ type: 'sketch.drag.begun', follow: { points: follow, radii } })
const moved = (points: Record<string, Uv>, at: Uv, follow: Record<string, number[]> = {}, held = false): Msg => ({
  type: 'sketch.drag.moved', t: 1234, at, solve_ms: 3, points: { ...rectAndCircle().points, ...points }, radii: { e5: 10 }, held, follow: { points: follow, radii: {} },
})
/** The answer to the end: the sketch with `points` where the drag left them. */
const changed = (points: Record<string, Uv> = {}): Msg => {
  const data = rectAndCircle()
  return { ...openedMessage({ ...data, points: { ...data.points, ...points } }), type: 'sketch.changed' }
}
/** The point as drawn, in sketch millimetres. */
const drawn = (id: string): Uv => {
  r.mode.update()
  const s = r.at('point', id)
  return r.mode.report()!.uvAt(s.x, s.y)!
}
const near = (a: Uv, b: Uv): void => {
  expect(a[0]).toBeCloseTo(b[0], 4)
  expect(a[1]).toBeCloseTo(b[1], 4)
}

/** A pen press at `from`, `moves` steps to `to`, a lift there. */
function penDrag(from: { x: number; y: number }, to: { x: number; y: number }, moves = 5): void {
  r.fire('pointerdown', pen(from.x, from.y))
  for (let i = 1; i <= moves; i++) r.fire('pointermove', pen(from.x + ((to.x - from.x) * i) / moves, from.y + ((to.y - from.y) * i) / moves))
  r.fire('pointerup', pen(to.x, to.y))
}

describe('the pen drags the item it presses on', () => {
  it('a point: begin, moves and end, without having been selected first', () => {
    const p = r.at('point', 'p3')
    penDrag(p, { x: p.x + 30, y: p.y }, 5)
    const d = dragMessages()
    expect(d[0]).toMatchObject({ type: 'sketch.drag.begin', point: 'p3' })
    expect(d.filter((m) => m['type'] === 'sketch.drag.move').length).toBeGreaterThanOrEqual(1)
    expect(d.at(-1)).toEqual({ type: 'sketch.drag.end' })
    expect(types()).not.toContain('sketch.add')
    expect(r.store.getState().selected).toEqual([])
    // begun at the sketch point of the press, moves stamped with the connection's clock
    const at = d[0]!['at'] as Uv
    expect(at[0]).toBeCloseTo(60, 6)
    expect(at[1]).toBeCloseTo(48, 6)
    expect(d[1]!['t']).toBe(1234)
  })

  it('a line, and a circle, by the entity', () => {
    const l = r.at('entity', 'e1')
    penDrag(l, { x: l.x, y: l.y + 30 })
    expect(dragMessages()[0]).toMatchObject({ type: 'sketch.drag.begin', entity: 'e1' })
    expect(dragMessages().at(-1)).toEqual({ type: 'sketch.drag.end' })
    r.say(begun())
    r.say(changed())
    r.sent.length = 0
    const c = r.at('entity', 'e5')
    penDrag(c, { x: c.x + 30, y: c.y })
    expect(dragMessages()[0]).toMatchObject({ type: 'sketch.drag.begin', entity: 'e5' })
    expect(dragMessages().filter((m) => m['type'] === 'sketch.drag.move').length).toBeGreaterThanOrEqual(1)
  })

  it('a press that lifts within 6 px selects the point and sends no drag message', () => {
    const p = r.at('point', 'p3')
    r.fire('pointerdown', pen(p.x, p.y))
    r.fire('pointermove', pen(p.x + 3, p.y + 2))
    r.fire('pointerup', pen(p.x + 3, p.y + 2))
    expect(dragMessages()).toEqual([])
    expect(r.store.getState().selected).toEqual([{ kind: 'point', id: 'p3' }])
  })

  it('a press on empty space that moves far is not a drag', () => {
    penDrag({ x: 20, y: 20 }, { x: 80, y: 20 })
    expect(dragMessages()).toEqual([])
  })

  it('a pen press on a dimension label moves the label alone: one dimension.set at the lift, no drag messages', () => {
    const l = r.at('dimension', 'k3')
    penDrag(l, { x: l.x, y: l.y + 40 })
    expect(dragMessages()).toEqual([])
    const set = r.sent.at(-1)!
    expect(set).toMatchObject({ type: 'sketch.dimension.set', constraint: 'k3' })
    const to = r.mode.report()!.uvAt(l.x, l.y + 40)!
    const pos = set['pos'] as Uv
    expect(pos[0]).toBeCloseTo(to[0], 6)
    expect(pos[1]).toBeCloseTo(to[1], 6)
  })
})

describe('a finger moves an item only by its Drag handle', () => {
  it('a finger drag that starts on a point sends no drag message and pans the view', () => {
    const p = r.at('point', 'p3')
    const o = r.at('point', 'origin')
    r.fire('pointerdown', finger(p.x, p.y))
    r.fire('pointermove', finger(p.x + 30, p.y))
    r.fire('pointerup', finger(p.x + 30, p.y))
    expect(dragMessages()).toEqual([])
    expect(r.at('point', 'origin').x - o.x).toBeCloseTo(30, 3)
  })

  it('a selected point shows a handle; a finger press on it and a move send begin, moves and end', () => {
    expect(r.mode.report()!.handleOf('point', 'p3')).toBeNull()
    r.store.select({ kind: 'point', id: 'p3' })
    r.mode.update()
    expect(document.querySelectorAll('.sketch-layer [data-handle="point"]').length).toBe(1)
    const h = r.mode.report()!.handleOf('point', 'p3')!
    r.fire('pointerdown', finger(h.x, h.y))
    r.fire('pointermove', finger(h.x - 30, h.y + 10))
    r.fire('pointermove', finger(h.x - 60, h.y + 20))
    r.fire('pointerup', finger(h.x - 60, h.y + 20))
    const d = dragMessages()
    expect(d[0]).toMatchObject({ type: 'sketch.drag.begin', point: 'p3' })
    expect(d.filter((m) => m['type'] === 'sketch.drag.move').length).toBe(2)
    expect(d.at(-1)).toEqual({ type: 'sketch.drag.end' })
    // the view did not move
    expect(r.at('point', 'origin')).toEqual(r.at('point', 'origin'))
  })

  it('a press and lift on the handle moves nothing and sends nothing', () => {
    r.store.select({ kind: 'entity', id: 'e1' })
    r.mode.update()
    const h = r.mode.report()!.handleOf('entity', 'e1')!
    r.fire('pointerdown', finger(h.x, h.y))
    r.fire('pointerup', finger(h.x, h.y))
    expect(r.sent.filter((m) => String(m['type']).startsWith('sketch.'))).toEqual([])
  })

  it('the pen takes the handle too, and the origin shows none', () => {
    r.store.setSelection([{ kind: 'point', id: 'origin' }, { kind: 'point', id: 'p2' }])
    r.mode.update()
    expect(r.mode.report()!.handleOf('point', 'origin')).toBeNull()
    const h = r.mode.report()!.handleOf('point', 'p2')!
    penDrag(h, { x: h.x + 25, y: h.y })
    expect(dragMessages()[0]).toMatchObject({ type: 'sketch.drag.begin', point: 'p2' })
  })
})

describe('what is drawn while dragging', () => {
  // the fixture's rectangle with e1 horizontal and e2 vertical: p3 pulled right and up takes p2 along in x only
  const CORNER = { p3: [1, 0, 0, 1], p2: [1, 0, 0, 0] }

  it('a constrained corner takes its rectangle along on every frame, before and between the answers', () => {
    const p = r.at('point', 'p3')
    r.fire('pointerdown', pen(p.x, p.y))
    r.fire('pointermove', pen(p.x + 20, p.y + 10))
    // the server has not spoken: nothing is drawn that might break a constraint
    near(drawn('p3'), [60, 48])
    r.say(begun(CORNER))
    const square = (): void => {
      expect(drawn('p3')[0]).toBeCloseTo(drawn('p2')[0], 4)
      expect(drawn('p2')[1]).toBeCloseTo(0, 4)
    }
    for (const [x, y] of [[20, 10], [40, -15], [70, 30]] as const) {
      r.fire('pointermove', pen(p.x + x, p.y + y))
      const at = r.mode.report()!.uvAt(p.x + x, p.y + y)!
      near(drawn('p3'), at)
      square()
      if (x === 40) r.say(moved({ p3: at, p2: [at[0], 0] }, at, CORNER))
      square()
    }
  })

  it('with one direction held, only the other follows the pointer', () => {
    const p = r.at('point', 'p3')
    r.fire('pointerdown', pen(p.x, p.y))
    r.fire('pointermove', pen(p.x + 40, p.y + 25))
    r.say(begun({ p3: [1, 0, 0, 0], p2: [1, 0, 0, 0] }))
    const at = r.mode.report()!.uvAt(p.x + 40, p.y + 25)!
    near(drawn('p3'), [at[0], 48])
    near(drawn('p2'), [at[0], 0])
  })

  it('a late answer is carried on to where the pointer is now, not drawn where it was', () => {
    const p = r.at('point', 'p3')
    r.fire('pointerdown', pen(p.x, p.y))
    r.fire('pointermove', pen(p.x + 10, p.y))
    r.say(begun(CORNER))
    const old = r.mode.report()!.uvAt(p.x + 10, p.y)!
    r.fire('pointermove', pen(p.x + 60, p.y + 20))
    const now = r.mode.report()!.uvAt(p.x + 60, p.y + 20)!
    r.say(moved({ p3: old, p2: [old[0], 0] }, old, CORNER))
    near(drawn('p3'), now)
  })

  it('a point nothing constrains is at the pointer before any reply', () => {
    const p = r.at('point', 'c1')
    r.fire('pointerdown', pen(p.x, p.y))
    r.fire('pointermove', pen(p.x + 40, p.y + 10))
    near(drawn('c1'), r.mode.report()!.uvAt(p.x + 40, p.y + 10)!)
  })

  it('the end keeps the last answer on screen until the sketch comes back', () => {
    const p = r.at('point', 'p3')
    penDrag(p, { x: p.x + 40, y: p.y })
    r.say(begun(CORNER))
    const at = r.mode.report()!.uvAt(p.x + 40, p.y)!
    r.say(moved({ p3: at, p2: [at[0], 0] }, at, CORNER))
    near(drawn('p2'), [at[0], 0])
    r.say(changed({ p3: at, p2: [at[0], 0] }))
    expect(r.store.getState().live).toBeNull()
    expect(r.store.drag.active).toBe(false)
  })

  it('a dimension on the dragged point is drawn from the live points: its label follows the geometry', () => {
    const label = r.at('dimension', 'k3')
    const p = r.at('point', 'p2')
    r.fire('pointerdown', pen(p.x, p.y))
    r.fire('pointermove', pen(p.x + 40, p.y))
    r.say(begun({ p2: [1, 0, 0, 0] }))
    r.mode.update()
    // the dimension spans p1 to p2: p2 is 40 px further right, so the label centre is 20 px further right
    expect(r.at('point', 'p2').x).toBeCloseTo(p.x + 40, 3)
    expect(r.at('dimension', 'k3').x).toBeCloseTo(label.x + 20, 3)
    expect(r.at('dimension', 'k3').y).toBeCloseTo(label.y, 3)
  })

  it('a point the constraints hold stays put however the pointer moves', () => {
    const p = r.at('point', 'p2')
    r.fire('pointerdown', pen(p.x, p.y))
    r.fire('pointermove', pen(p.x + 40, p.y + 10))
    r.say(begun())
    r.fire('pointermove', pen(p.x + 60, p.y + 20))
    near(drawn('p2'), [60, 0])
    r.say(moved({}, [70, -5], {}, true))
    r.fire('pointermove', pen(p.x + 80, p.y + 30))
    near(drawn('p2'), [60, 0])
  })

  it('a refused begin ends the drag at once', () => {
    const p = r.at('point', 'p3')
    r.fire('pointerdown', pen(p.x, p.y))
    r.fire('pointermove', pen(p.x + 40, p.y))
    r.say({ type: 'error', for: 'sketch.drag.begin', message: 'a drag is in progress' })
    expect(r.store.drag.active).toBe(false)
    expect(r.store.getState().live).toBeNull()
  })

  it('the refused drag\'s moves and end, answered with errors, do not close the next drag', () => {
    const p = r.at('point', 'p3')
    penDrag(p, { x: p.x + 40, y: p.y })
    const c = r.at('point', 'c1')
    r.fire('pointerdown', pen(c.x, c.y))
    r.fire('pointermove', pen(c.x + 40, c.y))
    r.say({ type: 'error', for: 'sketch.drag.begin', message: 'no' })
    r.say({ type: 'error', for: 'sketch.drag.move', message: 'no drag is in progress' })
    r.say({ type: 'error', for: 'sketch.drag.end', message: 'no drag is in progress' })
    expect(r.store.drag.active).toBe(true)
  })

  it('predict follows the server rule: a point and an entity move by the offset, a circle takes the pointer radius', () => {
    const data = rectAndCircle()
    expect(predict(data, { kind: 'point', id: 'p2' }, [0, 0], [3, 4]).points).toEqual({ p2: [63, 4] })
    const line = predict(data, { kind: 'entity', id: 'e1' }, [0, 0], [1, 2]).points
    expect(line).toEqual({ p1: [1, 2], p2: [61, 2] })
    expect(predict(data, { kind: 'entity', id: 'e5' }, [40, 24], [45, 24]).radii).toEqual({ e5: 15 })
    expect(applyLive(data, predict(data, { kind: 'entity', id: 'e5' }, [40, 24], [45, 24])).entities['e5']!.r).toBe(15)
    expect(applyLive(data, null)).toBe(data)
  })
})

describe('the drawing between and after the answers (I5.1)', () => {
  const CORNER = { p3: [1, 0, 0, 1], p2: [1, 0, 0, 0] }
  /** The rectangle as the Rectangle tool makes it, off the origin: each side tied level or upright, no dimension. */
  const tied = (): Msg => {
    const data = rectAndCircle()
    const sides = [['horizontal', 'e1'], ['vertical', 'e2'], ['horizontal', 'e3'], ['vertical', 'e4']] as const
    return openedMessage({ points: { ...data.points, p1: [5, 5], p2: [60, 5], p4: [5, 48] }, entities: data.entities, constraints: sides.map(([type, e], i) => ({ id: `k${i}`, type, refs: [e] })) })
  }
  const IDS = ['p1', 'p2', 'p3', 'p4', 'c1']
  const screen = (): { x: number; y: number }[] => {
    r.mode.update()
    return IDS.map((id) => r.at('point', id))
  }
  const most = (a: { x: number; y: number }[], b: { x: number; y: number }[]): number => Math.max(...a.map((p, i) => Math.hypot(p.x - b[i]!.x, p.y - b[i]!.y)))
  /** Run frames until the drag asks for no more: how many, and the most anything moved in one. */
  const easeOut = (): { frames: number; most: number } => {
    let frames = 0
    let far = 0
    for (let was = screen(); r.frame(); frames++) {
      const now = screen()
      far = Math.max(far, most(was, now))
      was = now
      if (frames > 2000) throw new Error('the easing does not end')
    }
    return { frames, most: far }
  }
  /** p3 pressed, moved by (dx, dy) px and taken on by the server. Returns the press, in pixels. */
  const hold = (dx: number, dy: number): { x: number; y: number } => {
    const p = r.at('point', 'p3')
    r.fire('pointerdown', pen(p.x, p.y))
    r.fire('pointermove', pen(p.x + dx, p.y + dy))
    r.say(begun(CORNER))
    return p
  }
  const uv = (p: { x: number; y: number }): Uv => r.mode.report()!.uvAt(p.x, p.y)!

  it('with the answers held back, every point and radius follows the last answer by its follow', () => {
    const p = hold(20, 0)
    const at = uv({ x: p.x + 20, y: p.y })
    const points: Record<string, Uv> = { p3: [70, 50], p2: [70, 2], c1: [33, 25] }
    r.say({ ...moved(points, at), follow: { points: { p3: [0.5, 0.25, -0.25, 1], p2: [0.5, 0, -0.25, 0] }, radii: { e5: [0.1, 0.2] } } })
    while (r.frame()) continue
    for (let i = 1; i <= 30; i++) {
      r.fire('pointermove', pen(p.x + 20 + 3 * i, p.y - 2 * i))
      const now = uv({ x: p.x + 20 + 3 * i, y: p.y - 2 * i })
      const [dx, dy] = [now[0] - at[0], now[1] - at[1]]
      near(drawn('p3'), [70 + 0.5 * dx - 0.25 * dy, 50 + 0.25 * dx + dy])
      near(drawn('p2'), [70 + 0.5 * dx - 0.25 * dy, 2])
      near(drawn('c1'), [33, 25])
      expect(r.store.getState().live!.radii['e5']).toBeCloseTo(10 + 0.1 * dx + 0.2 * dy, 6)
    }
  })

  it('a corner of a drawn rectangle is under the pen from the first move, before the server has spoken', () => {
    r.say(tied())
    r.mode.update()
    const p = r.at('point', 'p3')
    r.fire('pointerdown', pen(p.x, p.y))
    for (let i = 1; i <= 20; i++) {
      r.fire('pointermove', pen(p.x + 8 * i, p.y - 5 * i))
      const at = uv({ x: p.x + 8 * i, y: p.y - 5 * i })
      near(drawn('p3'), at)
      near(drawn('p2'), [at[0], 5])
      near(drawn('p4'), [5, at[1]])
      near(drawn('p1'), [5, 5])
    }
    // the server agrees: nothing moves, and there is nothing to ease
    const was = screen()
    r.say(begun({ p3: [1, 0, 0, 1], p2: [1, 0, 0, 0], p4: [0, 0, 0, 1] }))
    expect(most(was, screen())).toBeLessThan(1e-3)
    expect(r.frame()).toBe(false)
  })

  it('an answer replaces the prediction, a small gap in one frame', () => {
    const p = hold(40, 0)
    const at = uv({ x: p.x + 40, y: p.y })
    const mm = at[0] - uv({ x: p.x + 39, y: p.y })[0]
    r.say(moved({ p3: [at[0] + 0.4 * mm, 48], p2: [at[0] + 0.4 * mm, 0] }, at, CORNER))
    expect(easeOut().frames).toBe(1)
    near(drawn('p3'), [at[0] + 0.4 * mm, 48])
  })

  it('a gap over the tolerance eases, moves nothing more than half a pixel in a frame, and keeps the sketch square', () => {
    const p = hold(40, 0)
    const at = uv({ x: p.x + 40, y: p.y })
    const before = screen()
    r.say(moved({ p3: [at[0] + 2, 47], p2: [at[0] + 2, 0] }, at, CORNER))
    expect(most(before, screen())).toBeLessThan(1e-6)
    for (let i = 0; i < 5; i++) {
      r.frame()
      expect(drawn('p3')[0]).toBeCloseTo(drawn('p2')[0], 6)
    }
    const rest = easeOut()
    expect(rest.frames).toBeGreaterThan(3)
    expect(rest.most).toBeLessThanOrEqual(0.5 + 1e-6)
    near(drawn('p3'), [at[0] + 2, 47])
  })

  it('answers that keep coming do not add up to a jump', () => {
    const p = hold(40, 0)
    const at = uv({ x: p.x + 40, y: p.y })
    const mm = at[0] - uv({ x: p.x + 39, y: p.y })[0]
    let was = screen()
    for (let i = 1; i <= 12; i++) {
      // two in one frame, each within the tolerance
      for (const k of [2 * i - 1, 2 * i]) r.say(moved({ p3: [at[0] + 0.4 * k * mm, 48], p2: [at[0] + 0.4 * k * mm, 0] }, at, CORNER))
      r.frame()
      const now = screen()
      expect(most(was, now)).toBeLessThanOrEqual(0.5 + 1e-6)
      was = now
    }
    expect(easeOut().most).toBeLessThanOrEqual(0.5 + 1e-6)
    near(drawn('p3'), [at[0] + 9.6 * mm, 48])
  })

  it('the first answer of a drag that could not be drawn yet is drawn at once', () => {
    const p = hold(40, 0)
    near(drawn('p3'), uv({ x: p.x + 40, y: p.y }))
    expect(r.frame()).toBe(false)
  })

  it('the end of the drag eases to the sketch the server kept, and then draws that sketch alone', () => {
    const p = hold(40, 0)
    const at = uv({ x: p.x + 40, y: p.y })
    r.fire('pointerup', pen(p.x + 40, p.y))
    const before = screen()
    r.say(changed({ p3: [at[0] + 2, 48], p2: [at[0] + 2, 0] }))
    expect(r.store.drag.active).toBe(false)
    expect(most(before, screen())).toBeLessThan(1e-6)
    const out = easeOut()
    expect(out.frames).toBeGreaterThan(3)
    expect(out.most).toBeLessThanOrEqual(0.5 + 1e-6)
    expect(r.store.getState().live).toBeNull()
    near(drawn('p3'), [at[0] + 2, 48])
  })

  it('an item the new sketch has not got is not drawn while the rest eases', () => {
    const p = hold(40, 0)
    r.fire('pointerup', pen(p.x + 40, p.y))
    const m = changed({ p3: [64, 48] })
    const sketch = rectAndCircle()
    delete (sketch.points as Record<string, Uv>)['c1']
    delete (sketch.entities as Record<string, unknown>)['e5']
    r.say({ ...m, sketch })
    expect(r.store.getState().live).not.toBeNull()
    r.mode.update()
    expect(r.mode.report()!.screenOf('point', 'c1')).toBeNull()
    expect(r.mode.report()!.screenOf('entity', 'e5')).toBeNull()
  })

  it.each([
    ['another step', () => changed()],
    ['a constraint', () => ({ ...changed(), type: 'sketch.constrained', accepted: true })],
    ['the sketch sent again', () => ({ ...openedMessage(), type: 'sketch.state' })],
    ['a commit', () => ({ type: 'sketch.committed', revision: 4 })],
    ['a cancel', () => ({ type: 'sketch.cancelled' })],
    ['a refusal', () => ({ type: 'error', for: 'sketch.add', message: 'no' })],
  ] as [string, () => Msg][])('%s during the easing ends it at once', (_what, message) => {
    const p = hold(40, 0)
    r.fire('pointerup', pen(p.x + 40, p.y))
    r.say(changed())
    expect(r.store.getState().live).not.toBeNull()
    r.say(message())
    expect(r.store.getState().live).toBeNull()
    expect(r.frame()).toBe(false)
  })

  it('the easing leaves alone what another tool draws', () => {
    const p = hold(40, 0)
    r.fire('pointerup', pen(p.x + 40, p.y))
    r.say(changed())
    const other = { points: {}, radii: {}, labels: {}, extra: [] }
    r.store.setLive(other)
    r.frame()
    expect(r.store.getState().live).toBe(other)
    expect(r.frame()).toBe(false)
  })

  it('a new drag begun during the easing follows the pen, and the easing still ends', () => {
    const p = hold(40, 0)
    r.fire('pointerup', pen(p.x + 40, p.y))
    r.say(changed())
    r.mode.update()
    const c = r.at('point', 'c1')
    r.fire('pointerdown', pen(c.x, c.y))
    r.fire('pointermove', pen(c.x + 30, c.y))
    near(drawn('c1'), uv({ x: c.x + 30, y: c.y }))
    expect(easeOut().most).toBeLessThanOrEqual(0.5 + 1e-6)
    near(drawn('p3'), [60, 48])
    near(drawn('c1'), uv({ x: c.x + 30, y: c.y }))
  })
})

describe('a drag that something else cuts across', () => {
  it('a second drag begins before the first one\'s end is answered, and each answer goes to its own', () => {
    const p = r.at('point', 'p3')
    penDrag(p, { x: p.x + 40, y: p.y })
    r.say(begun())
    const c = r.at('point', 'c1')
    r.fire('pointerdown', pen(c.x, c.y))
    r.fire('pointermove', pen(c.x + 40, c.y))
    expect(dragMessages().filter((m) => m['type'] === 'sketch.drag.begin').length).toBe(2)
    r.say(changed())
    expect(r.store.drag.active).toBe(true)
    const at = r.mode.report()!.uvAt(c.x + 40, c.y)!
    near(drawn('c1'), at)
    r.fire('pointerup', pen(c.x + 40, c.y))
    expect(dragMessages().at(-1)).toEqual({ type: 'sketch.drag.end' })
    r.say(begun({ c1: [1, 0, 0, 1] }))
    r.say(changed({ c1: at }))
    expect(r.store.getState().live).toBeNull()
  })

  it('the answer to an earlier step does not end the drag', () => {
    const c = r.at('point', 'c1')
    r.fire('pointerdown', pen(c.x, c.y))
    r.fire('pointermove', pen(c.x + 40, c.y))
    r.say(changed())
    expect(r.store.drag.active).toBe(true)
    near(drawn('c1'), r.mode.report()!.uvAt(c.x + 40, c.y)!)
    r.fire('pointerup', pen(c.x + 40, c.y))
    expect(dragMessages().at(-1)).toEqual({ type: 'sketch.drag.end' })
  })

  it.each(['pen', 'touch'] as const)('a %s taken away by the system leaves the item where it had got to', (kind) => {
    let at = r.at('point', 'p3')
    if (kind === 'touch') {
      r.store.select({ kind: 'point', id: 'p3' })
      r.mode.update()
      at = r.mode.report()!.handleOf('point', 'p3')!
    }
    const ev = kind === 'pen' ? pen : finger
    r.fire('pointerdown', ev(at.x, at.y))
    r.fire('pointermove', ev(at.x + 30, at.y))
    r.fire('pointercancel', ev(at.x + 30, at.y))
    expect(dragMessages().at(-1)).toEqual({ type: 'sketch.drag.end' })
  })

  it('a slow drag of 6 to 10 px is not taken by the quick menu', () => {
    vi.useFakeTimers()
    try {
      const p = r.at('point', 'p3')
      r.fire('pointerdown', pen(p.x, p.y))
      r.fire('pointermove', pen(p.x + 8, p.y))
      vi.advanceTimersByTime(1000)
      expect(document.querySelector('[data-testid="quick-menu"]')).toBeNull()
      expect(r.store.drag.active).toBe(true)
      r.fire('pointermove', pen(p.x + 40, p.y))
      expect(dragMessages().at(-1)).toMatchObject({ type: 'sketch.drag.move' })
    } finally {
      vi.useRealTimers()
    }
  })

  it('an end lost with the connection is sent when the sketch is back, so the server does not stay in the drag', () => {
    const p = r.at('point', 'p3')
    r.fire('pointerdown', pen(p.x, p.y))
    r.fire('pointermove', pen(p.x + 40, p.y))
    r.say(begun())
    r.online(false)
    r.fire('pointerup', pen(p.x + 40, p.y))
    r.online(true)
    r.sent.length = 0
    r.say({ ...openedMessage(), type: 'sketch.state' })
    expect(r.sent).toEqual([{ type: 'sketch.drag.end' }])
    r.say(changed())
    expect(r.store.getState().live).toBeNull()
  })

  it('a drag goes on over a connection that dropped and came back', () => {
    const p = r.at('point', 'p3')
    r.fire('pointerdown', pen(p.x, p.y))
    r.fire('pointermove', pen(p.x + 40, p.y))
    r.say(begun())
    r.say({ ...openedMessage(), type: 'sketch.state' })
    expect(r.store.drag.active).toBe(true)
    r.fire('pointerup', pen(p.x + 40, p.y))
    expect(dragMessages().at(-1)).toEqual({ type: 'sketch.drag.end' })
  })
})

describe('Delete and Construct', () => {
  it('Delete sends the selected ids and clears the selection', () => {
    r.store.setSelection([{ kind: 'entity', id: 'e1' }, { kind: 'point', id: 'p3' }, { kind: 'dimension', id: 'k3' }])
    r.store.deleteSelected()
    expect(r.sent.at(-1)).toEqual({ type: 'sketch.delete', ids: ['e1', 'p3', 'k3'] })
    expect(r.store.getState().selected).toEqual([])
    r.sent.length = 0
    r.store.deleteSelected()
    expect(r.sent).toEqual([])
  })

  it('Construct turns the selected entities to construction, and back when all are', () => {
    r.store.setSelection([{ kind: 'entity', id: 'e1' }, { kind: 'point', id: 'p3' }])
    r.store.toggleConstruction()
    expect(r.sent.at(-1)).toEqual({ type: 'sketch.construction', ids: ['e1'], value: true })
    r.store.setSelection([{ kind: 'entity', id: 'e6' }])
    r.store.toggleConstruction()
    expect(r.sent.at(-1)).toEqual({ type: 'sketch.construction', ids: ['e6'], value: false })
    r.store.setSelection([{ kind: 'entity', id: 'e6' }, { kind: 'entity', id: 'e1' }])
    r.store.toggleConstruction()
    expect(r.sent.at(-1)).toEqual({ type: 'sketch.construction', ids: ['e6', 'e1'], value: true })
    r.sent.length = 0
    // a selection of a point has no entity to flag: it sets the construction mode, as the desktop does
    r.store.setSelection([{ kind: 'point', id: 'p3' }])
    r.store.toggleConstruction()
    expect(r.sent).toEqual([])
    expect(r.store.getState().construction).toBe(true)
  })

  it('the helpers', () => {
    const data = rectAndCircle()
    expect(deletionIds([{ kind: 'point', id: 'origin' }, { kind: 'entity', id: 'e1' }])).toEqual(['e1'])
    expect(constructionPlan(data, [])).toBeNull()
    expect(isMovable(data, { kind: 'constraint', id: 'k1' })).toBe(false)
    expect(isMovable(data, { kind: 'point', id: 'origin' })).toBe(false)
    expect(isMovable(data, { kind: 'entity', id: 'e5' })).toBe(true)
    expect(isMovable(data, { kind: 'dimension', id: 'k3' })).toBe(true)
  })
})

describe('a circle dragged by its rim (F14)', () => {
  const data = rectAndCircle()
  const start: Uv = [40, 24]
  const at: Uv = [45, 27]
  it('resizes when its radius is free', () => {
    const live = predict(data, { kind: 'entity', id: 'e5' }, start, at)
    expect(live.points).toEqual({})
    expect(live.radii['e5']).toBeCloseTo(Math.hypot(15, 3), 6)
  })
  it('grows by the distance gone from the centre when the press was off the rim (a Drag handle)', () => {
    const live = predict(data, { kind: 'entity', id: 'e5' }, [46, 24], [48, 24])
    expect(live.radii['e5']).toBeCloseTo(12, 6)
  })
  it('moves whole when a diameter dimension holds the radius, with no radius drawn', () => {
    const held = { ...data, constraints: [...data.constraints, { id: 'k9', type: 'diameter', refs: ['e5'], value: 20 }] }
    const live = predict(held, { kind: 'entity', id: 'e5' }, start, at)
    expect(live.radii).toEqual({})
    expect(live.points['c1']).toEqual([35, 27])
  })
})

describe('a mouse drag in the sketch (F14)', () => {
  it('drags a circle by its rim past the threshold and sends sketch.drag.begin for the entity', () => {
    const rim = r.at('entity', 'e5')
    r.fire('pointerdown', { pointerId: 20, pointerType: 'mouse', button: 0, buttons: 1, clientX: rim.x, clientY: rim.y })
    r.fire('pointermove', { pointerId: 20, pointerType: 'mouse', button: -1, buttons: 1, clientX: rim.x + 30, clientY: rim.y + 10 })
    expect(r.sent.find((m) => m['type'] === 'sketch.drag.begin')).toMatchObject({ entity: 'e5' })
    expect(r.sent.some((m) => m['type'] === 'sketch.drag.move')).toBe(true)
    r.fire('pointerup', { pointerId: 20, pointerType: 'mouse', button: 0, buttons: 0, clientX: rim.x + 30, clientY: rim.y + 10 })
    expect(r.sent.some((m) => m['type'] === 'sketch.drag.end')).toBe(true)
  })
})
