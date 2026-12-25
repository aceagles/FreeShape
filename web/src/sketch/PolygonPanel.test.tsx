import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, expect, it } from 'vitest'
import { PolygonPanel, parseSides } from './PolygonPanel'
import { SketchStore } from './store'

afterEach(cleanup)

const store = () => new SketchStore({ send: () => true, onSketch: () => () => {}, onHello: () => () => {} })

it('parses sides as a whole number from 3 to 30', () => {
  expect(parseSides('8')).toEqual({ sides: 8 })
  expect(parseSides('2')).toMatchObject({ error: expect.stringContaining('3 to 30') })
  expect(parseSides('31')).toMatchObject({ error: expect.any(String) })
  expect(parseSides('4.5')).toMatchObject({ error: expect.any(String) })
})

it('the mode segments set the store, and the sides come from the pad', () => {
  const s = store()
  render(<PolygonPanel store={s} />)
  fireEvent.click(screen.getByRole('radio', { name: 'Circumscribed' }))
  expect(s.getState().polygon.mode).toBe('circumscribed')
  fireEvent.click(screen.getByRole('button', { name: /^Sides, 6/ }))
  // the pad's Del takes the 6 off, then 1, 2 and Enter make 12
  fireEvent.click(screen.getByRole('button', { name: 'Backspace' }))
  fireEvent.click(screen.getByRole('button', { name: '1' }))
  fireEvent.click(screen.getByRole('button', { name: '2' }))
  fireEvent.click(screen.getByRole('button', { name: 'Enter' }))
  expect(s.getState().polygon).toEqual({ sides: 12, mode: 'circumscribed' })
})

it('a number of sides the server would refuse is said and not set', () => {
  const s = store()
  render(<PolygonPanel store={s} />)
  fireEvent.click(screen.getByRole('button', { name: /^Sides, 6/ }))
  fireEvent.click(screen.getByRole('button', { name: 'Backspace' }))
  fireEvent.click(screen.getByRole('button', { name: '9' }))
  fireEvent.click(screen.getByRole('button', { name: '9' }))
  fireEvent.click(screen.getByRole('button', { name: 'Enter' }))
  expect(screen.getByTestId('polygon-refusal').textContent).toContain('3 to 30')
  expect(s.getState().polygon.sides).toBe(6)
})
