import { expect, it } from 'vitest'
import type { SelectionItem } from '../selection/store'
import { decodeStandardParts, decodeStandardPlan, holePicks, insertOntoHolesEdit, insertStandardEdit, lengthFor, parseQuantity, planSummary, setStandardParamsEdit } from './standardApi'

const body = {
  types: [
    { type: 'sp:fasteners/iso4762', label: 'Socket head cap screw', category: 'Screws', sizes: [{ size: 'M5', lengths: [10, 16, 20], default_length: 10 }, { size: 'M6', lengths: [12, 20], default_length: 12 }] },
    { type: 'sp:fasteners/nut', label: 'Hex nut', sizes: [{ size: 'M5', lengths: [], default_length: null }] },
    { nonsense: true },
  ],
}

it('decodes the catalogue, defaults the category and drops rows that are not types', () => {
  const t = decodeStandardParts(body)
  expect(t.map((x) => x.type)).toEqual(['sp:fasteners/iso4762', 'sp:fasteners/nut'])
  expect(t[1]?.category).toBe('Other')
  expect(t[0]?.sizes[0]).toEqual({ size: 'M5', lengths: [10, 16, 20], defaultLength: 10 })
  expect(() => decodeStandardParts({})).toThrow()
})

it('keeps the length across a size change when the new size has it, else takes the default; none for a lengthless type', () => {
  const t = decodeStandardParts(body)
  expect(lengthFor(t[0]!.sizes[1]!, 20)).toBe(20)
  expect(lengthFor(t[0]!.sizes[1]!, 16)).toBe(12)
  expect(lengthFor(t[1]!.sizes[0]!, 16)).toBeNull()
})

it('builds a free insert_standard edit and reads only whole quantities from 1 to 999', () => {
  expect(insertStandardEdit('sp:fasteners/iso4762', 'M5', 16, 2)).toEqual({ op: 'insert_standard', type: 'sp:fasteners/iso4762', params: { size: 'M5', length: 16 }, quantity: 2 })
  expect(insertStandardEdit('sp:fasteners/nut', 'M5', null, 1).params).toEqual({ size: 'M5' })
  expect([parseQuantity('3'), parseQuantity('0'), parseQuantity('1.5'), parseQuantity(''), parseQuantity('1000')]).toEqual([3, null, null, null, null])
})

const item = (kind: SelectionItem['kind'], index: number, instance?: string, point?: [number, number, number]): SelectionItem => ({ id: `${kind}${index}${instance ?? ''}`, kind, part: 'h', index, name: null, key: null, ...(instance === undefined ? {} : { instance }), ...(point === undefined ? {} : { point }) })

it('turns the selection into hole picks: faces and edges on instances, 1-based, a face with where it was picked', () => {
  const picks = holePicks([item('edge', 4, 'I1'), item('face', 0, 'I1', [1, 2, 3]), item('edge', 2), item('vertex', 1, 'I1'), item('part', -1, 'I1')])
  expect(picks).toEqual([
    { instance: 'I1', kind: 'edge', index: 5 },
    { instance: 'I1', kind: 'face', index: 1, point: [1, 2, 3] },
  ])
})

const plan = (found: number, sizes: string[] = ['M5'], unmatched = 0) =>
  decodeStandardPlan({
    groups: sizes.map((size) => ({ size, targets: Array.from({ length: found }, (_, i) => ({ instance: 'I1', edge: i + 1, diameter: 5.5, centre: [i, 0, 5] })), lengths: [10, 16], default_length: 10 })),
    unmatched: Array.from({ length: unmatched }, () => ({ instance: 'I1', edge: 9, diameter: 3, centre: [0, 0, 0] })),
  })

it('decodes the plan and says what it found: holes, size, and picks that matched nothing', () => {
  expect(plan(2).groups[0]).toEqual({ size: 'M5', targets: expect.any(Array), lengths: [10, 16], defaultLength: 10 })
  expect(() => decodeStandardPlan({})).toThrow()
  expect(planSummary(null, 0)).toMatch(/^Pick hole edges/)
  expect(planSummary(null, 2)).toMatch(/^Looking/)
  expect(planSummary(plan(2), 2)).toBe('2 holes, M5')
  expect(planSummary(plan(1), 1)).toBe('1 hole, M5')
  expect(planSummary(plan(2, ['M5', 'M6']), 4)).toBe('4 holes, M5 and M6')
  expect(planSummary(plan(2, ['M5'], 1), 3)).toBe('2 holes, M5, 1 hole not matched to a size')
  expect(planSummary(plan(0, [], 1), 1)).toMatch(/^No hole matches a size/)
  expect(planSummary(plan(0, [], 0), 1)).toBe('No hole found in the picks.')
})

it('builds the hole insert and the Edit edit', () => {
  const picks = [{ instance: 'I1', kind: 'edge' as const, index: 5 }]
  expect(insertOntoHolesEdit('sp:fasteners/iso4762', picks, {})).toEqual({ op: 'insert_standard', type: 'sp:fasteners/iso4762', picks })
  expect(insertOntoHolesEdit('sp:fasteners/iso4762', picks, { M5: 20 }).lengths).toEqual({ M5: 20 })
  expect(setStandardParamsEdit('I3', 'M5', 20)).toEqual({ op: 'set_standard_params', ids: ['I3'], params: { size: 'M5', length: 20 } })
  expect(setStandardParamsEdit('I3', 'M5', null).params).toEqual({ size: 'M5' })
})
