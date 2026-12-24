import { describe, expect, it } from 'vitest'
import { addBody, arcTurn, degenerate, polygonCorners, rubberBand } from './shapes'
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
