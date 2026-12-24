import { describe, expect, it } from 'vitest'
import { DRAWING_EXPORTS, drawingExportPath } from './DrawingMenu'

describe('DrawingMenu', () => {
  it('names the two export routes of a Drawing tab', () => {
    expect(DRAWING_EXPORTS.map((e) => e.label)).toEqual(['Export SVG', 'Export DXF', 'Export PDF'])
    expect(drawingExportPath('d1', 'T2', 'svg')).toBe('/documents/d1/tabs/T2/drawing.svg')
    expect(drawingExportPath('d1', 'T2', 'dxf')).toBe('/documents/d1/tabs/T2/drawing.dxf')
  })
})
