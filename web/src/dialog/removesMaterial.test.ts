// @vitest-environment node
import { expect, it } from 'vitest'
import { previewsOnOpen, removesMaterial } from './useFeatureDialog'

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

// FS-78 item 22: a Chamfer or Fillet that opens holding edges shows its result at once; with none it has nothing to build.
it('a Chamfer or Fillet previews on open only when it opens with edges picked; the arrow, Canvas and removing types always do', () => {
  const edge = [{ ok: true, kind: 'edge', ref: {}, name: null }]
  expect(previewsOnOpen('chamfer', {}, { edges: edge })).toBe(true)
  expect(previewsOnOpen('fillet', {}, { edges: edge, vertices: [] })).toBe(true)
  expect(previewsOnOpen('chamfer', {}, { edges: [] })).toBe(false)
  expect(previewsOnOpen('fillet', {}, {})).toBe(false)
  expect(previewsOnOpen('shell', {}, { faces: edge })).toBe(false)
  expect(previewsOnOpen('extrude', { op: { value: 'add' } }, {})).toBe(true)
  expect(previewsOnOpen('canvas', {}, {})).toBe(true)
  expect(previewsOnOpen('hole', {}, {})).toBe(true)
  expect(previewsOnOpen('revolve', { op: { value: 'add' } }, { regions: edge })).toBe(false)
})
