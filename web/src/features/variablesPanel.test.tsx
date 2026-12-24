import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, expect, it } from 'vitest'
import { PadField } from '../pad/NumberPad'
import { usePadEditor } from '../pad/usePadEditor'
import type { StudioOutputs } from '../wire'
import { VariablesPanel } from './VariablesPanel'

afterEach(cleanup)

const outputs = (variables: Record<string, number>) => ({ variables }) as unknown as StudioOutputs

function Pad() {
  const editor = usePadEditor({ value: '5 mm', variables: ['w'], onCommit: () => {}, onCancel: () => {} })
  return <PadField editor={editor} label="Depth" />
}

it('lists the names with their values in output order', () => {
  render(<VariablesPanel outputs={outputs({ '#wall': 3, '#w': 20, '#depth': 12.5 })} />)
  const rows = [...document.querySelectorAll<HTMLElement>('.variables-row')]
  expect(rows.map((r) => r.dataset.variable)).toEqual(['wall', 'w', 'depth'])
  expect(rows.map((r) => r.textContent)).toEqual(['#wall3', '#w20', '#depth12.5'])
})

it('says "No variables yet" when there are none, and while the outputs load', () => {
  const { rerender } = render(<VariablesPanel outputs={outputs({})} />)
  expect(screen.getByText('No variables yet')).toBeTruthy()
  rerender(<VariablesPanel outputs={null} />)
  expect(screen.getByText('No variables yet')).toBeTruthy()
})

it('a tap on a name while the pad is open types #name into it', () => {
  render(
    <>
      <Pad />
      <VariablesPanel outputs={outputs({ w: 20 })} />
    </>,
  )
  fireEvent.click(screen.getByRole('button', { name: /#w/ }))
  expect(screen.getByTestId('pad-field').textContent).toBe('#w')
})

it('a tap with no pad open changes nothing', () => {
  render(<VariablesPanel outputs={outputs({ w: 20 })} />)
  fireEvent.click(screen.getByRole('button', { name: /#w/ }))
  expect(document.querySelector('.variables-row')).not.toBeNull()
})
