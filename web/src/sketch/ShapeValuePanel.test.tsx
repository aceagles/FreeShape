import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, expect, it } from 'vitest'
import { parseLength, ShapeValuePanel } from './ShapeValuePanel'
import { SketchStore } from './store'

afterEach(cleanup)

const store = () => new SketchStore({ send: () => true, onSketch: () => () => {}, onHello: () => () => {} })

it('parses a length as a number above zero', () => {
  expect(parseLength('4.5', 'Width')).toEqual({ value: 4.5 })
  expect(parseLength('0', 'Width')).toMatchObject({ error: expect.stringContaining('above zero') })
  expect(parseLength('', 'Width')).toMatchObject({ error: expect.any(String) })
  expect(parseLength('-2', 'Width')).toMatchObject({ error: expect.any(String) })
})

it('the Slot panel sets the width on the pad and the pen takes it back', () => {
  const s = store()
  render(<ShapeValuePanel store={s} kind="slot" />)
  fireEvent.click(screen.getByRole('button', { name: /^Width, set by the pen/ }))
  fireEvent.click(screen.getByRole('button', { name: '8' }))
  fireEvent.click(screen.getByRole('button', { name: 'Enter' }))
  expect(s.getState().dims).toEqual({ width: 8, minor: null })
  fireEvent.click(screen.getByRole('button', { name: 'Set Width by the pen' }))
  expect(s.getState().dims.width).toBeNull()
})

it('the Ellipse panel sets the minor radius', () => {
  const s = store()
  render(<ShapeValuePanel store={s} kind="ellipse" />)
  fireEvent.click(screen.getByRole('button', { name: /^Minor radius, set by the pen/ }))
  fireEvent.click(screen.getByRole('button', { name: '3' }))
  fireEvent.click(screen.getByRole('button', { name: 'Enter' }))
  expect(s.getState().dims.minor).toBe(3)
})

it('a value of zero is said and not set', () => {
  const s = store()
  render(<ShapeValuePanel store={s} kind="slot" />)
  fireEvent.click(screen.getByRole('button', { name: /^Width/ }))
  fireEvent.click(screen.getByRole('button', { name: '0' }))
  fireEvent.click(screen.getByRole('button', { name: 'Enter' }))
  expect(screen.getByTestId('shape-value-refusal').textContent).toContain('above zero')
  expect(s.getState().dims.width).toBeNull()
})
