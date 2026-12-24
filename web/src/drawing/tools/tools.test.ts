import { describe, expect, it } from 'vitest'
import { balloonEdit, bomEdit, noteEdit } from './annotate'
import { baseViewEdit } from './base'
import { centreLines, snapToCentre } from './centreSnap'
import { deleteEdit } from './delete'
import { detailViewEdit, parseFactor } from './detail'
import { DRAWING_STRIP, DRAWING_TOOLS, drawingToolState, parseToolId } from './index'
import { moveViewEdit } from './move'
import { projectedSide, projectedViewEdit } from './projected'
import { sectionViewEdit } from './section'

describe('the drawing tools', () => {
  it('build the engine edits in paper mm', () => {
    expect(baseViewEdit('front', [100.123, 80])).toEqual({ op: 'add_base_view', direction: [0, -1, 0], up: [0, 0, 1], centre: [100.12, 80] })
    expect(baseViewEdit('nope', [0, 0])).toBeNull()
    expect(projectedViewEdit('V1', [10, 20.456])).toEqual({ op: 'add_projected_view', parent: 'V1', point: [10, 20.46] })
    expect(moveViewEdit('V2', [1, -2])).toEqual({ op: 'move_view', view: 'V2', delta: [1, -2] })
    expect(deleteEdit(['V3'])).toEqual({ op: 'delete_items', ids: ['V3'] })
    expect(noteEdit('BREAK EDGES', [10.126, 20])).toEqual({ op: 'add_note', text: 'BREAK EDGES', pos: [10.13, 20] })
    expect(balloonEdit('V1', [50, 60], [70.005, 80])).toEqual({ op: 'add_balloon', view: 'V1', at: [50, 60], pos: [70.01, 80] })
    expect(bomEdit([400, 60])).toEqual({ op: 'add_bom', pos: [400, 60] })
    expect(sectionViewEdit('V1', [10.004, 0], [10, 50], [10, 120.555])).toEqual({ op: 'add_section_view', parent: 'V1', a: [10, 0], b: [10, 50], place: [10, 120.56] })
    expect(detailViewEdit('V1', [5, 6], 12.345, [200, 100], 3)).toEqual({ op: 'add_detail_view', parent: 'V1', centre: [5, 6], radius: 12.35, place: [200, 100], factor: 3 })
  })

  it('read the detail factor off the pad', () => {
    expect(parseFactor('2.5')).toEqual({ factor: 2.5 })
    expect(parseFactor(' x4 ')).toEqual({ factor: 4 })
    expect(parseFactor('0')).toHaveProperty('refusal')
    expect(parseFactor('2 mm')).toHaveProperty('refusal')
  })

  it('pull a cut line onto the centre lines of the view', () => {
    const out = { groups: [{ owner: 'V1', items: [{ kind: 'line', layer: 'CENTER', p0: [10, 0], p1: [10, 40] }, { kind: 'line', layer: 'CENTER', p0: [0, 20], p1: [30, 20] }, { kind: 'line', layer: 'VISIBLE', p0: [0, 0], p1: [30, 0] }] }] } as never
    const lines = centreLines(out, 'V1')
    expect(lines).toHaveLength(2)
    expect(snapToCentre(lines, [10.5, 31], 2)).toEqual({ at: [10, 31], on: 'centre line' })
    expect(snapToCentre(lines, [11, 19], 2)).toEqual({ at: [10, 20], on: 'crossing' })
    expect(snapToCentre(lines, [11, 31], 2, true).on).toBeNull()
    expect(snapToCentre(lines, [20, 5], 2).on).toBeNull()
  })

  it('name the side a projected view goes to as the engine decides it', () => {
    const box = [0, 0, 20, 10] as const
    expect(projectedSide(box, [60, 5])).toBe('View to the right')
    expect(projectedSide(box, [-40, 5])).toBe('View to the left')
    expect(projectedSide(box, [10, 50])).toBe('View above')
    expect(projectedSide(box, [10, -50])).toBe('View below')
    expect(projectedSide(box, [50, 40])).toBe('Isometric view')
    expect(projectedSide(box, [10, 5])).toBeNull()
  })

  it('make a registry that the strip and the id parser both follow', () => {
    expect(DRAWING_STRIP).toHaveLength(DRAWING_TOOLS.length)
    expect(parseToolId('base:isometric')).toMatchObject({ choice: 'isometric', tool: { id: 'base' } })
    expect(parseToolId('move')).toMatchObject({ choice: null, tool: { id: 'move' } })
    expect(parseToolId('nothing')).toBeNull()
  })

  it('dim Delete until something is selected', () => {
    expect(drawingToolState('delete', { selected: null, selectedView: false })).toBe('dimmed')
    expect(drawingToolState('delete', { selected: 'V1', selectedView: true })).toBe('ok')
    expect(drawingToolState('base:front', { selected: null, selectedView: false })).toBe('ok')
  })
})
