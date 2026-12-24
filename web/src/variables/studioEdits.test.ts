// @vitest-environment node
import { describe, expect, it } from 'vitest'
import { addRowEdit, freshName, newRowEdit, removeRowEdit, setRowEdit } from './studioEdits'

describe('Variable Studio edits (VARIABLES_OPS fields)', () => {
  it('add_row carries name and expression, and index only when given', () => {
    expect(addRowEdit('a', '10')).toEqual({ op: 'add_row', name: 'a', expression: '10' })
    expect(addRowEdit('a', '10', 2)).toEqual({ op: 'add_row', name: 'a', expression: '10', index: 2 })
  })

  it('set_row carries the index and only the fields changed', () => {
    expect(setRowEdit(1, { name: 'b' })).toEqual({ op: 'set_row', index: 1, name: 'b' })
    expect(setRowEdit(1, { expression: '#a * 2' })).toEqual({ op: 'set_row', index: 1, expression: '#a * 2' })
    expect(setRowEdit(0, { name: 'c', expression: '3' })).toEqual({ op: 'set_row', index: 0, name: 'c', expression: '3' })
  })

  it('remove_row carries the index', () => {
    expect(removeRowEdit(3)).toEqual({ op: 'remove_row', index: 3 })
  })

  it('a new row gets a free name, value 0, and goes after the chosen row', () => {
    const rows = [{ name: 'v1', expression: '1' }, { name: 'a', expression: '2' }]
    expect(freshName(rows)).toBe('v2')
    expect(newRowEdit(rows)).toEqual({ op: 'add_row', name: 'v2', expression: '0' })
    expect(newRowEdit(rows, 0)).toEqual({ op: 'add_row', name: 'v2', expression: '0', index: 1 })
  })
})
