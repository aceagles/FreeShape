import { expect, it } from 'vitest'
import { decodeStandardParts, insertStandardEdit, lengthFor, parseQuantity } from './standardApi'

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
