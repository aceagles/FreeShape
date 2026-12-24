import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import type { FeatureEntry } from '../wire'
import { ConfigTable } from './ConfigTable'
import { draftOf, setConfigsEdit } from './configTable'

afterEach(cleanup)

const feature = (id: string, type: string, name: string): FeatureEntry => ({ id, type, label: name, name, suppressed: false }) as unknown as FeatureEntry
const FEATURES = [feature('F1', 'variable', 'Variable 1'), feature('F2', 'sketch', 'Sketch 1'), feature('F3', 'extrude', 'Extrude 1'), feature('F4', 'fillet', 'Fillet 1')]

it('the payload of a table is the set_configs op: rows with name, vars and suppress, and the active index', () => {
  const draft = draftOf([{ name: 'A', vars: { w: '10' }, suppress: [] }, { name: 'B', vars: { w: '30', h: ' ' }, suppress: ['F4'] }], 1)
  expect(draft.columns).toEqual(['w', 'h'])
  expect(setConfigsEdit(draft)).toEqual({
    op: 'set_configs',
    rows: [{ name: 'A', vars: { w: '10' }, suppress: [] }, { name: 'B', vars: { w: '30' }, suppress: ['F4'] }],
    active: 1,
  })
})

it('Accept sends one edit for the table that was built; Cancel sends nothing', () => {
  const onAccept = vi.fn()
  const onCancel = vi.fn()
  render(<ConfigTable configs={[{ name: 'A', vars: { w: '10' }, suppress: [] }]} active={0} features={FEATURES} variables={['w', 'h']} onAccept={onAccept} onCancel={onCancel} />)
  expect(screen.queryByLabelText('Suppress Variable 1 in A')).toBeNull()
  fireEvent.click(screen.getByTestId('config-add-row'))
  fireEvent.change(screen.getByTestId('config-name-1'), { target: { value: 'B' } })
  fireEvent.click(screen.getByTestId('config-suppress-1-F4'))
  fireEvent.click(screen.getByRole('button', { name: 'Accept' }))
  expect(onAccept).toHaveBeenCalledExactlyOnceWith({
    op: 'set_configs',
    rows: [{ name: 'A', vars: { w: '10' }, suppress: [] }, { name: 'B', vars: {}, suppress: ['F4'] }],
    active: 0,
  })

  fireEvent.click(screen.getByRole('button', { name: 'Cancel' }))
  expect(onCancel).toHaveBeenCalledOnce()
  expect(onAccept).toHaveBeenCalledOnce()
})

it('a blank or repeated name stops Accept', () => {
  const onAccept = vi.fn()
  render(<ConfigTable configs={[{ name: 'A', vars: {}, suppress: [] }, { name: 'B', vars: {}, suppress: [] }]} active={0} features={[]} variables={[]} onAccept={onAccept} onCancel={() => {}} />)
  fireEvent.change(screen.getByTestId('config-name-1'), { target: { value: 'A' } })
  expect(screen.getByTestId('config-problem').textContent).toMatch(/same name/)
  expect((screen.getByRole('button', { name: 'Accept' }) as HTMLButtonElement).disabled).toBe(true)
})

it('a column renamed to another variable keeps its cells', () => {
  const onAccept = vi.fn()
  render(<ConfigTable configs={[{ name: 'A', vars: { w: '10' }, suppress: [] }]} active={0} features={[]} variables={['w', 'h']} onAccept={onAccept} onCancel={() => {}} />)
  fireEvent.change(screen.getByTestId('config-column-0'), { target: { value: 'h' } })
  fireEvent.click(screen.getByRole('button', { name: 'Accept' }))
  expect(onAccept.mock.calls[0]![0]).toMatchObject({ rows: [{ name: 'A', vars: { h: '10' } }] })
})
