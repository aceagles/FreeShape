import { describe, expect, it } from 'vitest'
import type { SnapHit } from '../snap'
import { complete, dimensionEdit, dimensionTextEdit, dimensionValueEdit, kindsFor, orientOf } from './dimension'

const pt = (k: number, x: number, y: number, centre = false): SnapHit => ({ kind: 'point', view: 'V1', k, at: [x, y], centre })
const line = (k: number, a: [number, number], b: [number, number]): SnapHit => ({ kind: 'line', view: 'V1', k, a, b })
const circle = (k: number): SnapHit => ({ kind: 'circle', view: 'V1', k, c: [115, 120], r: 5 })

describe('the Dimension tool chooses the kind as the desktop does', () => {
  it('turns a linear dimension the way the text is placed (drawing_ui _orient)', () => {
    expect(orientOf([0, 0], [10, 0], [5, 30])).toBe('h')
    expect(orientOf([0, 0], [0, 10], [30, 5])).toBe('v')
    expect(orientOf([0, 0], [10, 10], [5, 30])).toBe('h')
    expect(orientOf([0, 0], [10, 10], [30, 5])).toBe('v')
    expect(orientOf([0, 0], [10, 10], [5, 5])).toBe('a')
  })

  it('offers only the kinds the picks fit, the desktop choice first', () => {
    expect(kindsFor([circle(0)], [0, 0])).toEqual({ kinds: ['dia', 'rad'], auto: 'dia' })
    expect(kindsFor([pt(0, 100, 100), pt(1, 160, 100)], [130, 80])).toEqual({ kinds: ['h'], auto: 'h' })
    expect(kindsFor([pt(0, 100, 100), pt(2, 160, 140)], [130, 160])).toEqual({ kinds: ['h', 'v', 'a'], auto: 'h' })
    expect(kindsFor([line(0, [100, 100], [160, 100]), line(1, [160, 100], [160, 140])], [0, 0])).toEqual({ kinds: ['ang'], auto: 'ang' })
    expect(kindsFor([line(0, [100, 100], [160, 100]), line(2, [160, 140], [100, 140])], [0, 0])).toEqual({ kinds: ['pl'], auto: 'pl' })
    expect(kindsFor([pt(4, 115, 120, true), line(0, [100, 100], [160, 100])], [0, 0])).toEqual({ kinds: ['pl'], auto: 'pl' })
    // one corner is not enough; one edge is (its length)
    expect(kindsFor([pt(0, 100, 100)], [0, 0])).toBeNull()
    expect(kindsFor([line(0, [100, 100], [160, 100])], [130, 80])).toEqual({ kinds: ['h'], auto: 'h' })
    expect(complete([circle(0)])).toBe(true)
    expect(complete([line(0, [100, 100], [160, 100])])).toBe(false)
  })

  it('builds add_dimension with the ends as references into the snap data', () => {
    expect(dimensionEdit([pt(0, 100, 100), pt(1, 160, 100)], 'h', [130.123, 80])).toEqual({
      op: 'add_dimension',
      dimension: { view: 'V1', pos: [130.12, 80], type: 'lin', a: { point: 0 }, b: { point: 1 }, orient: 'h' },
    })
    expect(dimensionEdit([circle(3)], 'dia', [140, 130])).toEqual({ op: 'add_dimension', dimension: { view: 'V1', pos: [140, 130], type: 'dia', a: { circle: 3 } } })
    expect(dimensionEdit([line(0, [100, 100], [160, 100])], 'h', [130, 80])).toMatchObject({ dimension: { type: 'lin', a: { at: [100, 100] }, b: { at: [160, 100] }, orient: 'h' } })
    expect(dimensionEdit([pt(4, 115, 120, true), line(0, [100, 100], [160, 100])], 'pl', [90, 110])).toMatchObject({
      dimension: { type: 'pl', a: { point: 4 }, b: { at: [100, 100] }, b2: { at: [160, 100] } },
    })
    expect(dimensionEdit([line(0, [100, 100], [160, 100]), line(1, [160, 100], [160, 140])], 'ang', [150, 110])).toMatchObject({
      dimension: { type: 'ang', a: { at: [100, 100] }, b: { at: [160, 100] }, c: { at: [160, 100] }, d: { at: [160, 140] } },
    })
    // a kind the picks do not fit makes nothing
    expect(dimensionEdit([pt(0, 100, 100), pt(1, 160, 100)], 'v', [130, 80])).toBeNull()
  })

  it('moves the text and sets the override with set_dimension', () => {
    expect(dimensionTextEdit('A1', [10.005, 20])).toEqual({ op: 'set_dimension', id: 'A1', pos: [10.01, 20] })
    expect(dimensionValueEdit('A1', '')).toEqual({ op: 'set_dimension', id: 'A1', text: '' })
  })
})
