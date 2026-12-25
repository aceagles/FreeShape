import { describe, expect, it } from 'vitest'
import { addBody, arcTurn, axisDistance, degenerate, ellipseOutline, picksNeeded, polygonCorners, rubberBand, slotOutline } from './shapes'
import type { Pick } from './shapes'

const pk = (u: number, v: number): Pick => ({ uv: [u, v], snap: null })

describe('the centre arc', () => {
  it('sends the centre, start and end with the pen\'s turn as its sweep', () => {
    expect(addBody('arc_center', [pk(0, 0), pk(10, 0), pk(0, 10)], false, { turn: Math.PI / 2 })).toEqual({ shape: 'arc_center', picks: [[0, 0], [10, 0], [0, 10]], sweep: Math.PI / 2 })
    expect(addBody('arc_center', [pk(0, 0), pk(10, 0), pk(0, 10)], true, { turn: -4 })).toMatchObject({ sweep: -4, construction: true })
  })
  it('without a turn the sweep is the sign of the side the end is on', () => {
    expect(arcTurn([pk(0, 0), pk(10, 0), pk(0, 10)])).toBe(1)
    expect(arcTurn([pk(0, 0), pk(10, 0), pk(0, -10)])).toBe(-1)
  })
  it('constrains the centre and the start to what they snapped to, and not the end', () => {
    const snapped = (id: string): Pick => ({ uv: [0, 0], snap: { kind: 'point', id } as Pick['snap'] })
    const body = addBody('arc_center', [snapped('p1'), snapped('p2'), snapped('p3')])
    expect(body['constraints']).toEqual([
      { type: 'coincident', refs: ['$p0', 'p1'] },
      { type: 'coincident', refs: ['$p1', 'p2'] },
    ])
  })
  it('refuses an end in the direction of the start', () => {
    expect(degenerate('arc_center', [pk(0, 0), pk(10, 0)], [20, 0])).toBe(true)
    expect(degenerate('arc_center', [pk(0, 0), pk(10, 0)], [-20, 0])).toBe(false)
    expect(degenerate('arc_center', [pk(0, 0), pk(10, 0)], [0, 0])).toBe(true)
  })
  it('the band follows the turn: counterclockwise past half way round, and clockwise', () => {
    const arc = (turn: number) => rubberBand('arc_center', [pk(0, 0), pk(10, 0)], [0, -10], { turn })[2]!
    // end direction is -90 degrees: counterclockwise from 0 it is 270 degrees (through 90 and 180), clockwise 90 degrees
    const ccw = arc(5)
    const cw = arc(-1)
    expect(ccw.some(([, v]) => v > 9)).toBe(true)
    expect(cw.every(([, v]) => v < 1e-9)).toBe(true)
  })
})

describe('the polygon', () => {
  it('sends its sides and mode', () => {
    expect(addBody('polygon', [pk(0, 0), pk(10, 0)], false, { polygon: { sides: 6, mode: 'inscribed' } })).toEqual({ shape: 'polygon', picks: [[0, 0], [10, 0]], sides: 6, mode: 'inscribed' })
    expect(addBody('polygon', [pk(0, 0), pk(10, 0)], false, { polygon: { sides: 5, mode: 'circumscribed' } })).toMatchObject({ sides: 5, mode: 'circumscribed' })
  })
  it('draws the outline the server makes: a corner at the pen inscribed, the middle of a side circumscribed', () => {
    const ins = polygonCorners([0, 0], [10, 0], 4, 'inscribed')
    expect(ins).toHaveLength(5)
    expect(ins[0]![0]).toBeCloseTo(10)
    const circ = polygonCorners([0, 0], [10, 0], 4, 'circumscribed')
    // a square about a circle of radius 10: its corners are 10 * sqrt(2) out and the first side's middle is at the pen
    expect(Math.hypot(...circ[0]!)).toBeCloseTo(10 * Math.SQRT2)
    expect((circ[0]![0] + circ[1]![0]) / 2).toBeCloseTo(10)
  })
})

describe('the slot and the ellipse', () => {
  it('a slot sends its two centres and a width of twice the pen\'s distance from their line', () => {
    expect(addBody('slot', [pk(0, 0), pk(10, 0), pk(4, 3)])).toEqual({ shape: 'slot', picks: [[0, 0], [10, 0]], width: 6 })
    expect(addBody('slot', [pk(0, 0), pk(10, 0)], true, { fixed: 5 })).toEqual({ shape: 'slot', picks: [[0, 0], [10, 0]], width: 5, construction: true })
  })
  it('an ellipse sends its centre, major end and the pen\'s distance from the axis as the minor radius', () => {
    expect(addBody('ellipse', [pk(0, 0), pk(10, 0), pk(3, -4)])).toEqual({ shape: 'ellipse', picks: [[0, 0], [10, 0]], minor: 4 })
    expect(addBody('ellipse', [pk(0, 0), pk(10, 0)], false, { fixed: 2.5 })).toMatchObject({ minor: 2.5 })
  })
  it('a typed width or minor radius leaves no third point', () => {
    expect(picksNeeded('slot')).toBe(3)
    expect(picksNeeded('slot', 4)).toBe(2)
    expect(picksNeeded('ellipse', 4)).toBe(2)
    expect(picksNeeded('line', 4)).toBe(2)
  })
  it('constrains only the first two points to what they snapped to', () => {
    const snapped = (id: string): Pick => ({ uv: [0, 0], snap: { kind: 'point', id } as Pick['snap'] })
    expect(addBody('slot', [snapped('p1'), snapped('p2'), snapped('p3')])['constraints']).toEqual([
      { type: 'coincident', refs: ['$p0', 'p1'] },
      { type: 'coincident', refs: ['$p1', 'p2'] },
    ])
  })
  it('refuses a third point on the axis and a second on the first', () => {
    expect(degenerate('slot', [pk(0, 0), pk(10, 0)], [20, 0])).toBe(true)
    expect(degenerate('ellipse', [pk(0, 0), pk(10, 0)], [5, 2])).toBe(false)
    expect(degenerate('slot', [pk(0, 0)], [0, 0])).toBe(true)
  })
  it('measures the distance from the line through two points', () => {
    expect(axisDistance([0, 0], [10, 0], [3, -4])).toBe(4)
    expect(axisDistance([1, 1], [1, 1], [4, 5])).toBe(5)
  })
  it('the slot\'s outline is round both centres at half the width', () => {
    const out = slotOutline([0, 0], [10, 0], 4)
    expect(out[0]).toEqual(out[out.length - 1])
    expect(Math.min(...out.map((q) => q[0]))).toBeCloseTo(-2)
    expect(Math.max(...out.map((q) => q[0]))).toBeCloseTo(12)
    expect(Math.max(...out.map((q) => q[1]))).toBeCloseTo(2)
  })
  it('the ellipse\'s outline reaches the major end and the minor radius', () => {
    const out = ellipseOutline([0, 0], [0, 10], 3)
    expect(Math.max(...out.map((q) => q[1]))).toBeCloseTo(10)
    expect(Math.max(...out.map((q) => q[0]))).toBeCloseTo(3)
  })
  it('the bands: a line to the pen, then the outline and the axis', () => {
    expect(rubberBand('slot', [pk(0, 0)], [10, 0])).toHaveLength(1)
    expect(rubberBand('slot', [pk(0, 0), pk(10, 0)], [5, 2])).toHaveLength(2)
    expect(rubberBand('ellipse', [pk(0, 0)], [10, 0])).toEqual([[[0, 0], [10, 0]]])
    expect(rubberBand('ellipse', [pk(0, 0)], [10, 0], { fixed: 3 })).toHaveLength(2)
  })
})
