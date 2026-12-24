// @vitest-environment node
import { expect, it } from 'vitest'
import { removesMaterial } from './useFeatureDialog'

// FS-78: the dialogs that preview on open because their preview carries a red cut ghost, as the server's
// dialog_schema.removes_material decides (tests/test_engine_preview_removed.py checks that side).
it('a Hole, a Boolean Subtract or Intersect, and a Remove or Intersect op take material away; nothing else does', () => {
  expect(removesMaterial('hole', {})).toBe(true)
  expect(removesMaterial('extrude', { op: { value: 'remove' } })).toBe(true)
  expect(removesMaterial('revolve', { op: { value: 'intersect' } })).toBe(true)
  expect(removesMaterial('boolean', { op: { value: 'subtract' } })).toBe(true)
  expect(removesMaterial('boolean', { op: { value: 'union' } })).toBe(false)
  expect(removesMaterial('extrude', { op: { value: 'add' } })).toBe(false)
  expect(removesMaterial('fillet', {})).toBe(false)
})
