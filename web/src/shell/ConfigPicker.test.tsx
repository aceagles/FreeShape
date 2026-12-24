import { cleanup, fireEvent, render, renderHook, screen, waitFor } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import { ConfigPicker } from './ConfigPicker'
import { useFeatureEdits } from '../features/useFeatureEdits'
import type { ConnectionStore } from '../net/connection'

afterEach(cleanup)

it('is absent when the Part Studio has no configurations', () => {
  render(<ConfigPicker names={[]} active={0} disabled={false} pick={vi.fn()} />)
  expect(screen.queryByTestId('config-picker')).toBeNull()
})

it('shows the active name from its props and picks a row by name', () => {
  const pick = vi.fn()
  const { rerender } = render(<ConfigPicker names={['A', 'B']} active={0} disabled={false} pick={pick} />)
  expect(screen.getByTestId('config-picker').textContent).toContain('A')
  fireEvent.click(screen.getByTestId('config-picker'))
  fireEvent.click(screen.getByRole('menuitemradio', { name: 'B' }))
  expect(pick).toHaveBeenCalledWith('B')
  expect(screen.queryByRole('menu')).toBeNull()
  // no copy of its own: the next outputs say B is active
  rerender(<ConfigPicker names={['A', 'B']} active={1} disabled={false} pick={pick} />)
  expect(screen.getByTestId('config-picker').textContent).toContain('B')
})

it('does not send when the active row is chosen again', () => {
  const pick = vi.fn()
  render(<ConfigPicker names={['A', 'B']} active={1} disabled={false} pick={pick} />)
  fireEvent.click(screen.getByTestId('config-picker'))
  fireEvent.click(screen.getByRole('menuitemradio', { name: 'B' }))
  expect(pick).not.toHaveBeenCalled()
})

it('the edit hook sends set_active_config with the name', async () => {
  const edit = vi.fn().mockResolvedValue({ rebuilt: [] })
  const store = { edit } as unknown as ConnectionStore
  const { result } = renderHook(() => useFeatureEdits({ store, tab: 'T1', readOnly: false, documentName: 'D', onError: vi.fn() }))
  result.current.setActiveConfig('B')
  await waitFor(() => expect(edit).toHaveBeenCalledWith('T1', { op: 'set_active_config', config: 'B' }))
})
