import { describe, expect, it } from 'vitest'
import { aheadOfServer, eased, EASE_STEP_PX, mmPerPx, shifted } from './predict'
import type { DragTarget } from './select'
import type { SketchConstraint, SketchData, Uv } from './wire'

// The prediction on its own (I5.1): what is known before the server speaks, and how a correction is spread over frames.
// The constraints mean what freeshape/sketch.py _make_eq says they do.

/** The Rectangle tool's sketch (sketch_ops.py rect), its first corner at the origin when `p1` is, with `more` on top. */
function rect(more: Partial<SketchData> = {}, p1 = 'p1'): SketchData {
  return {
    points: { origin: [0, 0], ...(p1 === 'origin' ? {} : { p1: [0, 0] as Uv }), p2: [60, 0], p3: [60, 48], p4: [0, 48], ...more.points },
    entities: {
      e1: { type: 'line', p1, p2: 'p2' },
      e2: { type: 'line', p1: 'p2', p2: 'p3' },
      e3: { type: 'line', p1: 'p3', p2: 'p4' },
      e4: { type: 'line', p1: 'p4', p2: p1 },
      ...more.entities,
    },
    constraints: [
      { id: 'k1', type: 'horizontal', refs: ['e1'] },
      { id: 'k2', type: 'horizontal', refs: ['e3'] },
      { id: 'k3', type: 'vertical', refs: ['e2'] },
      { id: 'k4', type: 'vertical', refs: ['e4'] },
      ...(more.constraints ?? []),
    ],
  }
}
const point = (id: string): DragTarget => ({ kind: 'point', id })
const entity = (id: string): DragTarget => ({ kind: 'entity', id })
const k = (type: string, ...refs: string[]): SketchConstraint => ({ id: 'k9', type, refs })
/** Dragged by (3, 4). */
const by = (data: SketchData, target: DragTarget) => aheadOfServer(data, target, [1, 1], [4, 5])

describe('before the server speaks', () => {
  it('a corner of a rectangle takes its two neighbours along, each in the direction that ties it', () => {
    expect(by(rect(), point('p3'))!.points).toEqual({ p3: [63, 52], p2: [63, 0], p4: [0, 52] })
  })
  it('a side moves whole, and stretches the sides next to it', () => {
    expect(by(rect(), entity('e2'))!.points).toEqual({ p2: [63, 4], p3: [63, 52], p1: [0, 4], p4: [0, 52] })
  })
  it('what is tied to the origin stays', () => {
    const data = rect({}, 'origin')
    expect(by(data, point('p2'))!.points).toEqual({ p2: [63, 0], p3: [63, 48] })
    expect(by(data, entity('e1'))!.points).toEqual({ p2: [63, 0], p3: [63, 48] })
  })
  it('a fixed point stays, with what is tied to it', () => {
    const fix = { ...k('fix', 'p1'), value: [0, 0] as unknown as number }
    expect(by(rect({ constraints: [fix] }), point('p2'))!.points).toEqual({ p2: [63, 0], p3: [63, 48] })
  })
  it('points in one place move together: coincident, and two circles about one centre', () => {
    const q = { points: { q: [60, 48] as Uv, r: [60, 48] as Uv }, entities: { c1: { type: 'circle', c: 'q', r: 5 }, c2: { type: 'circle', c: 'r', r: 9 } } }
    expect(by(rect({ ...q, constraints: [k('coincident', 'q', 'p3')] }), point('p3'))!.points['q']).toEqual([63, 52])
    expect(by(rect({ ...q, constraints: [k('concentric', 'c1', 'c2')] }), point('q'))!.points).toEqual({ q: [63, 52], r: [63, 52] })
  })
  it('a rim changes its radius alone, whatever its centre is tied to', () => {
    const data = rect({ entities: { c: { type: 'circle', c: 'p3', r: 5 } } })
    const live = aheadOfServer(data, entity('c'), [65, 48], [68, 48])!
    expect(live).toEqual({ points: {}, radii: { c: 8 }, labels: {} })
  })

  const on = { points: { q: [30, 0] as Uv }, entities: { c: { type: 'circle', c: 'q', r: 5 } } }
  it.each([
    ['a dimension', { constraints: [{ ...k('distance', 'e1'), value: 60 }] }],
    ['a point on a line', { ...on, constraints: [k('point_on', 'q', 'e1')] }],
    ['a parallel', { constraints: [k('parallel', 'e2', 'e4')] }],
    ['an arc on a corner', { points: { q: [30, 0] as Uv, s: [30, 78] as Uv }, entities: { a: { type: 'arc', c: 'q', p1: 'p3', p2: 's' } } }],
    ['a tie that does not hold', { ...on, constraints: [k('coincident', 'q', 'p2')] }],
    ['a tie to a point that is gone', { constraints: [k('horizontal', 'p2', 'nowhere')] }],
  ] as [string, Partial<SketchData>][])('%s anywhere along the ties leaves it to the server', (_what, more) => {
    expect(by(rect(more), point('p3'))).toBeNull()
  })
  it('a constraint elsewhere does not', () => {
    const far = { points: { q: [90, 0] as Uv, r: [99, 0] as Uv }, entities: { l: { type: 'line', p1: 'q', p2: 'r' } }, constraints: [{ ...k('distance', 'l'), value: 9 }] }
    expect(by(rect(far), point('p3'))).not.toBeNull()
  })
  it('a circle about the origin that touches a line is left to the server', () => {
    const data = rect({ entities: { c: { type: 'circle', c: 'origin', r: 48 } }, constraints: [k('tangent', 'e3', 'c')] })
    expect(by(data, entity('c'))).toBeNull()
  })
})

describe('easing', () => {
  it('shrinks everything by one share, the most by half a pixel, and closes', () => {
    const mm = 0.2
    let o: ReturnType<typeof eased> = { points: { a: [0.3, 0.4], b: [0.3, 0] }, radii: { c: 0.1 } }
    let size = 0.6
    for (let frames = 0; o !== null; frames++) {
      const next: ReturnType<typeof eased> = eased(o, mm)
      const a = next?.points['a'] ?? [0, 0]
      const step = Math.hypot(o.points['a']![0] - a[0], o.points['a']![1] - a[1]) + (o.radii['c']! - (next?.radii['c'] ?? 0))
      expect(step).toBeLessThanOrEqual(EASE_STEP_PX * mm + 1e-9)
      if (next) expect(next.points['b']![0]).toBeCloseTo(next.points['a']![0], 12)
      size -= step
      o = next
      expect(frames).toBeLessThan(10)
    }
    expect(size).toBeCloseTo(0, 9)
  })
  it('has nothing to go by when the view looks along the plane', () => {
    expect(eased({ points: { a: [5, 0] }, radii: {} }, null)).toBeNull()
    expect(mmPerPx(() => null, 0, 0)).toBeNull()
  })
  it('moves only what is drawn', () => {
    expect(shifted({ points: { a: [1, 1] }, radii: {}, labels: {} }, { points: { a: [1, 0], gone: [9, 9] }, radii: { gone: 1 } })).toEqual({ points: { a: [2, 1] }, radii: {}, labels: {} })
  })
  it('the millimetres under a pixel: turned, and the lesser way in a tilted view', () => {
    const c = Math.cos(0.4) * 0.25
    const s = Math.sin(0.4) * 0.25
    expect(mmPerPx((x, y) => [c * x + s * y, s * x - c * y], 300, 200)).toBeCloseTo(0.25, 9)
    expect(mmPerPx((x, y) => [0.25 * x, -2 * y], 300, 200)).toBeCloseTo(0.25, 9)
  })
})
