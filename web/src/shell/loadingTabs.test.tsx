// I3.2: a tab whose model the server is still loading shows a quiet note, and the tools that need the model are off
// until a `tabs` push says it is ready. The tab list itself (Add tab) stays usable.
import { act, cleanup, render, screen, within } from '@testing-library/react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { Shell } from './Shell'
import { MODE_KEY } from './mode'
import { makeStore, stubFetch, tab } from '../test/fakes'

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

const loading = (id: string, kind: string, name: string) => ({ ...tab(id, kind, name), state: 'loading', revision: null })

function mount() {
  stubFetch(() => undefined)
  const { store, sock } = makeStore()
  store.watch('d')
  render(<Shell store={store} documentId="d" onLeave={() => {}} />)
  sock.say({ type: 'hello', client: 'abcdefgh', document: { id: 'd', name: 'Bracket' }, tabs: [loading('T1', 'studio', 'Part Studio 1'), loading('T2', 'assembly', 'Assembly 1')], read_only: false, holder: null })
  return sock
}

const tools = () => within(screen.getByRole('toolbar', { name: 'Tools' })).getAllByRole('button') as HTMLButtonElement[]
const featureTools = () => tools().filter((b) => b.dataset.tool !== undefined && !['undo', 'redo', 'section', 'fit', 'iso', 'export', 'import'].includes(b.dataset.tool))

it('a loading tab shows the note and its feature tools are off with that reason', () => {
  mount()
  const notes = screen.getAllByTestId('tab-loading')
  expect(notes).toHaveLength(2)
  expect(notes[0]?.textContent).toBe('Loading the model')
  const studio = screen.getByRole('button', { name: 'Part Studio 1' })
  expect(studio.getAttribute('aria-busy')).toBe('true')
  expect(featureTools().length).toBeGreaterThan(5)
  for (const b of featureTools()) expect(b.disabled, b.dataset.tool).toBe(true)
  expect(tools().find((b) => b.dataset.tool === 'sketch')!.title).toBe('Loading the model')
  expect((screen.getByRole('button', { name: 'Add tab' }) as HTMLButtonElement).disabled).toBe(false)
  expect(screen.queryByTestId('read-only-banner')).toBeNull()
})

it('when the tabs push says the tab is ready the note goes and the tools come on', () => {
  const sock = mount()
  act(() => sock.say({ type: 'tabs', document: 'd', tabs: [tab('T1', 'studio', 'Part Studio 1'), loading('T2', 'assembly', 'Assembly 1')] }))
  expect(within(screen.getByRole('button', { name: 'Part Studio 1' })).queryByTestId('tab-loading')).toBeNull()
  expect(screen.getAllByTestId('tab-loading')).toHaveLength(1)
  expect(tools().find((b) => b.dataset.tool === 'sketch')!.disabled).toBe(false)
})
