import { expect, it } from 'vitest'
import { insertEdit } from './useAssembly'

it('carries config only when one is chosen', () => {
  expect(insertEdit('T1', null)).toEqual({ op: 'insert', tab: 'T1' })
  expect(insertEdit('T1', 'P1')).toEqual({ op: 'insert', tab: 'T1', part: 'P1' })
  expect(insertEdit('T1', null, '')).toEqual({ op: 'insert', tab: 'T1' })
  expect(insertEdit('T1', 'P1', 'B')).toEqual({ op: 'insert', tab: 'T1', part: 'P1', config: 'B' })
})
