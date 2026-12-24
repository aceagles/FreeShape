import { expect, test } from 'vitest'
import { drawingEdits, drawingSource } from './drawingApi'

const studio = { tab: 'T1', name: 'bracket' }

test('a part source names the Part Studio tab and the part; no part is the whole Part Studio', () => {
  expect(drawingSource({ studio, part: 'F2/1' })).toEqual({ kind: 'studio', tab: 'T1', part: 'F2/1', studio_name: 'bracket' })
  expect(drawingSource({ studio, part: null }).part).toBe('*')
})

test('the edits set the source, then the sheet, then lay out only when asked', () => {
  const req = { studio, part: 'F2/1', size: 'A3', orientation: 'landscape', layout: true } as const
  expect(drawingEdits(req).map((e) => e['op'])).toEqual(['set_source', 'set_sheet', 'auto_layout'])
  expect(drawingEdits(req)[1]).toEqual({ op: 'set_sheet', size: 'A3', orientation: 'landscape' })
  expect(drawingEdits({ ...req, layout: false }).map((e) => e['op'])).toEqual(['set_source', 'set_sheet'])
})
