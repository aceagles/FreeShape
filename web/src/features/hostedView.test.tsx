import { act, renderHook } from '@testing-library/react'
import { expect, it, vi } from 'vitest'
import type { ConnectionStore } from '../net/connection'
import { useFeatureEdits } from './useFeatureEdits'

function setup(reply: Record<string, unknown>, hosted: boolean) {
  const store = { edit: vi.fn(async () => ({ rebuilt: [], ...reply })), reload: vi.fn() }
  const onError = vi.fn()
  const { result } = renderHook(() =>
    useFeatureEdits({ store: store as unknown as ConnectionStore, tab: 'T1', readOnly: false, documentName: 'Bracket', onError, hosted, featureName: (id) => (id === 'f3' ? 'Extrude 1' : id) }),
  )
  return { store, onError, result }
}

it('an undone reply with a skipped key names the feature, the key and the other person', async () => {
  const { store, onError, result } = setup({ type: 'undone', skipped: [{ tab: 'T1', feature: 'f3', key: 'depth', reason: 'changed', by: 'Priya' }] }, true)
  await act(async () => result.current.undo())
  expect(store.edit).toHaveBeenCalledWith('T1', { op: 'undo' })
  expect(onError).toHaveBeenCalledTimes(1)
  const [title, text] = onError.mock.calls[0]!
  expect(title).toMatch(/Undo skipped/)
  expect(text).toContain('Extrude 1')
  expect(text).toContain('depth')
  expect(text).toContain('Priya')
})

it('an undone reply that skipped nothing shows no notice', async () => {
  const { onError, result } = setup({ type: 'undone', skipped: [] }, true)
  await act(async () => result.current.redo())
  expect(onError).not.toHaveBeenCalled()
})

it('hosted: set_rollback is sent and the view redraws from the reply, no changed needed', async () => {
  const { store, result } = setup({}, true)
  await act(async () => void (await result.current.setRollback(2)))
  expect(store.edit).toHaveBeenCalledWith('T1', { op: 'set_rollback', index: 2 })
  expect(store.reload).toHaveBeenCalledTimes(1)
})

it('hosted: an eye toggle redraws from the reply', async () => {
  const { store, result } = setup({}, true)
  await act(async () => result.current.setFeatureHidden('f3', true))
  expect(store.reload).toHaveBeenCalledTimes(1)
})

it('folder mode: no reload after the edit (the changed message does it) and no notice', async () => {
  const { store, onError, result } = setup({ type: 'undone', skipped: [{ feature: 'f3', key: 'depth', reason: 'changed', by: 'Priya' }] }, false)
  await act(async () => void (await result.current.setRollback(2)))
  await act(async () => result.current.undo())
  expect(store.reload).not.toHaveBeenCalled()
  expect(onError).not.toHaveBeenCalled()
})
