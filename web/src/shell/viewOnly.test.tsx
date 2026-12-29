import { cleanup, render, screen, within } from '@testing-library/react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { Shell } from './Shell'
import { MODE_KEY } from './mode'
import { MeContext } from '../net/me'
import type { Role } from '../net/me'
import { makeStore, stubFetch, tab } from '../test/fakes'

const me = { id: 'p1', email: 'bob@example.test', name: 'Bob', admin: false }

beforeEach(() => {
  window.localStorage.clear()
  window.localStorage.setItem(MODE_KEY, 'desktop')
  Object.defineProperty(window, 'innerWidth', { configurable: true, value: 1440 })
})
afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
  window.localStorage.clear()
})

function mount(role: Role | undefined) {
  stubFetch(() => undefined)
  const { store, sock } = makeStore()
  store.watch('d')
  render(
    <MeContext.Provider value={me}>
      <Shell store={store} documentId="d" role={role} onLeave={() => {}} />
    </MeContext.Provider>,
  )
  sock.say({ type: 'hello', client: 'abcdefgh', document: { id: 'd', name: 'Bracket' }, tabs: [tab('T1', 'studio', 'Part Studio 1'), tab('T2', 'assembly', 'Assembly 1')], read_only: false, holder: null })
}

const tools = () => within(screen.getByRole('toolbar', { name: 'Tools' })).getAllByRole('button') as HTMLButtonElement[]

it('with role view the banner shows and every tool of the feature toolbar is disabled with the reason', () => {
  mount('view')
  expect(screen.getByTestId('view-only-banner').textContent).toContain('You can only view this Document')
  expect(screen.queryByRole('button', { name: 'Take over' })).toBeNull()
  const feature = tools().filter((b) => b.dataset.tool !== undefined && !['undo', 'redo', 'section', 'fit', 'iso', 'export', 'import'].includes(b.dataset.tool))
  expect(feature.length).toBeGreaterThan(5)
  for (const b of feature) expect(b.disabled, b.dataset.tool).toBe(true)
  expect(tools().find((b) => b.dataset.tool === 'sketch')!.title).toBe('You can only view this Document')
  expect((screen.getByRole('button', { name: 'Save' }) as HTMLButtonElement).disabled).toBe(true)
  expect((screen.getByRole('button', { name: 'Add tab' }) as HTMLButtonElement).disabled).toBe(true)
  expect(screen.queryByRole('button', { name: 'Share' })).toBeNull()
})

it('with role edit there is no banner and the Sketch tool is on', () => {
  mount('edit')
  expect(screen.queryByTestId('view-only-banner')).toBeNull()
  expect((tools().find((b) => b.dataset.tool === 'sketch') as HTMLButtonElement).disabled).toBe(false)
})

it('the owner has a Share button, and folder mode (no role) has no hosted control', () => {
  mount('owner')
  expect(screen.getByRole('button', { name: 'Share' })).toBeTruthy()
  expect(screen.getByTestId('person-chip').textContent).toBe('Bob')
  cleanup()
  stubFetch(() => undefined)
  const { store, sock } = makeStore()
  store.watch('d')
  render(<Shell store={store} documentId="d" onLeave={() => {}} />)
  sock.say({ type: 'hello', client: 'abcdefgh', document: { id: 'd', name: 'Bracket' }, tabs: [tab('T1', 'studio', 'Part Studio 1')], read_only: false, holder: null })
  expect(screen.queryByRole('button', { name: 'Share' })).toBeNull()
  expect(screen.queryByTestId('person-chip')).toBeNull()
})
