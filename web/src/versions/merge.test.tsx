import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { Shell } from '../shell/Shell'
import { MODE_KEY } from '../shell/mode'
import { MeContext } from '../net/me'
import type { Role } from '../net/me'
import { baseWorkspace, MAIN, setWorkspace } from '../net/workspace'
import { makeStore, stubFetch, tab } from '../test/fakes'
import type { Call } from '../test/fakes'
import { fixture } from '../test/fixtures'
import { displayReply } from '../test/displayServer'

const bracket = fixture('bracket')
const wanted = bracket.outputs.features[1]!
const me = { id: 'p1', email: 'bob@example.test', name: 'Bob', admin: false }
const tabs = [tab('T1', 'studio', 'Part Studio 1')]
const opened = { document: { id: 'd', name: 'Bracket' }, tabs, read_only: false, holder: null }
const ws = (id: string, name: string) => ({ id, name, head: `m-${id}`, created: 1_800_000_000, person: 'Alice', from: null })
const hash = 'a'.repeat(64)

const place = (feature: string | null, feature_name: string | null, key: string[] | null) => ({ tab: 'T1', tab_name: 'Part Studio 1', feature, feature_name, key })
const preview = {
  base: 'm0',
  up_to_date: false,
  changes: [
    { ...place('F2', 'Extrude 1', ['params', 'depth']), action: 'set', value: 20 },
    { ...place('F9', 'Fillet 1', null), action: 'add', value: { id: 'F9' } },
  ],
  clashes: [{ ...place('F2', 'Extrude 1', ['params', 'depth']), base: 10, target: 15, source: 20 }],
  skips: [{ ...place('F3', 'Extrude 2', ['params', 'depth']), reason: 'deleted', message: '“Extrude 2” was deleted in the target' }],
  rekeyed: [],
  claimed: [] as Array<{ person: string; name: string }>,
  plan: 'plan-1',
}

beforeEach(() => {
  window.localStorage.clear()
  window.localStorage.setItem(MODE_KEY, 'tablet')
  window.history.replaceState(null, '', '/')
  Object.defineProperty(window, 'innerWidth', { configurable: true, value: 1366 })
  setWorkspace('d', 'alt')
})
afterEach(() => {
  cleanup()
  setWorkspace('d', MAIN)
  vi.unstubAllGlobals()
  window.localStorage.clear()
  window.history.replaceState(null, '', '/')
})

type Reply = { status?: number; json?: unknown; bytes?: ArrayBuffer }
function server(over: (c: Call, path: string) => Reply | undefined = () => undefined) {
  return (c: Call) => {
    const [path = ''] = c.url.split('?')
    const own = over(c, path) ?? displayReply(c, bracket.bytes, 'T1')
    if (own) return own
    if (path === '/me') return { json: me }
    if (path === '/documents/d/workspaces') return { json: { workspaces: [ws('w0', 'main'), ws('w1', 'alt')] } }
    if (path === '/documents/d/history') return { json: { items: [{ id: 'm6', person: 'Alice', created: 1_800_000_000, kind: 'edit', summary: ['Added Fillet 1'] }], next: null } }
    if (path === '/documents/d/versions') return { json: [{ id: 'v-1', name: 'First cut', note: '', person: 'Alice', created: 1_800_000_000, microversion: 'm1', workspace: 'main' }] }
    if (path === '/documents/d/open') return { json: opened }
    if (path === '/documents/d/close') return { json: { closed: true } }
    if (path === '/documents/d/merge/preview') return { json: preview }
    return undefined
  }
}

function mount(answer = server(), role: Role = 'edit') {
  const calls = stubFetch(answer)
  const { store, sock } = makeStore()
  store.watch('d')
  render(
    <MeContext.Provider value={me}>
      <Shell store={store} documentId="d" role={role} onLeave={() => {}} />
    </MeContext.Provider>,
  )
  sock.say({ type: 'hello', client: 'abcdefgh', ...opened, workspace: 'alt' })
  return { calls, sock }
}

const press = (name: string | RegExp) => act(async () => screen.getByRole('button', { name }).click())
const section = (name: string) => within(screen.getByRole('region', { name }))
const apply = () => screen.getByRole('button', { name: 'Apply' }) as HTMLButtonElement
const merge = async () => {
  await press(/^Workspace /)
  await press('Merge into…')
}

it('shows a clash with the source’s value marked, and the skip with its reason', async () => {
  const { calls } = mount()
  await merge()
  await waitFor(() => expect(apply().disabled).toBe(false))
  expect(calls.find((c) => c.url === '/documents/d/merge/preview')!.body).toEqual({ source: 'alt', target: 'main' })
  const clash = section('Clashes')
  expect(clash.getByText(/Extrude 1 · Depth/)).toBeTruthy()
  expect(clash.getByText(/^alt: 20 mm/).textContent).toContain('Goes in')
  expect(clash.getByText(/^main: 15 mm/).textContent).not.toContain('Goes in')
  expect(section('Skipped').getByText('“Extrude 2” was deleted in main')).toBeTruthy()
  expect(section('Changes').getByText('Add Fillet 1')).toBeTruthy()
})

it('says a sketch or a whole tab in words, never a hash', async () => {
  const sketch = { type: 'sketch', params: { sketch: { entities: { a: {}, b: {} } } } }
  mount(
    server((_, path) =>
      path === '/documents/d/merge/preview'
        ? { json: { ...preview, clashes: [{ ...place('F1', 'Sketch 1', null), base: sketch, target: sketch, source: sketch }, { ...place(null, null, null), base: hash, target: hash, source: hash }] } }
        : undefined,
    ),
  )
  await merge()
  await waitFor(() => expect(section('Clashes').getByText(/^alt: a sketch of 2 curves/)).toBeTruthy())
  expect(section('Clashes').getByText(/^main: main's version/)).toBeTruthy()
  expect(screen.getByRole('dialog').textContent).not.toContain(hash.slice(0, 12))
})

it('a blocking claim disables Apply and names the holder', async () => {
  mount(server((_, path) => (path === '/documents/d/merge/preview' ? { json: { ...preview, claimed: [{ person: 'p2', name: 'Carol' }] } } : undefined)))
  await merge()
  await screen.findByText(/Carol is editing/)
  expect(apply().disabled).toBe(true)
})

it('a 409 stale previews again', async () => {
  const { calls } = mount(server((_, path) => (path === '/documents/d/merge' ? { status: 409, json: { error: 'stale' } } : undefined)))
  await merge()
  await waitFor(() => expect(apply().disabled).toBe(false))
  await press('Apply')
  expect(calls.find((c) => c.url === '/documents/d/merge')!.body).toEqual({ source: 'alt', target: 'main', plan: 'plan-1' })
  await screen.findByText(/changed since the preview/)
  expect(calls.filter((c) => c.url === '/documents/d/merge/preview')).toHaveLength(2)
  expect(apply().disabled).toBe(false)
})

it('a failed feature in the report links to its row in the feature list', async () => {
  const failed = { tab: 'T1', feature: wanted.id, name: 'Extrude 1', error: 'No region left\nElement: abc' }
  const { calls } = mount(
    server((_, path) => (path === '/documents/d/merge' ? { json: { microversion: 'm9', applied: 2, clashes: [], skipped: [], failed: [failed] } } : undefined)),
  )
  await merge()
  await waitFor(() => expect(apply().disabled).toBe(false))
  await press('Apply')
  const report = section('Failed')
  expect(report.getByText('No region left')).toBeTruthy()
  await act(async () => report.getByRole('button', { name: /Extrude 1/ }).click())
  expect(screen.queryByRole('dialog')).toBeNull()
  expect(baseWorkspace('d')).toBe('main')
  expect(calls.some((c) => c.url === '/documents/d/open')).toBe(true)
  await waitFor(() => expect(screen.getByTestId('feature-panel').getAttribute('data-selected-feature')).toBe(wanted.id))
})

it('a view-only person gets no Merge into…', async () => {
  mount(server(), 'view')
  await press(/^Workspace /)
  expect(screen.queryByRole('button', { name: 'Merge into…' })).toBeNull()
})

it('Compare draws added, removed and changed rows', async () => {
  const row = (kind: string, id: string, name: string, lines: string[] = []) => ({ kind, id, name, type: 'extrude', keys: [], lines })
  const reply = {
    tabs: [{ id: 'T1', name: 'Part Studio 1', kind: 'studio', status: 'changed', lines: [], other: [], features: [row('added', 'F9', 'Fillet 1'), row('removed', 'F3', 'Extrude 2'), row('changed', 'F2', 'Extrude 1', ['Depth: 10 mm → 20 mm'])] }],
    old_label: 'First cut',
    new_label: 'alt',
  }
  const { calls } = mount(server((_, path) => (path === '/documents/d/compare' ? { json: reply } : undefined)))
  await press('Versions')
  await press('Compare…')
  await waitFor(() => expect(screen.getAllByTestId('compare-feature')).toHaveLength(3))
  expect(calls.some((c) => c.url === '/documents/d/compare?old=v%3Av-1&new=w%3Aalt')).toBe(true)
  expect(screen.getAllByTestId('compare-feature').map((e) => [e.dataset.kind, e.textContent])).toEqual([
    ['added', 'Added Fillet 1'],
    ['removed', 'Removed Extrude 2'],
    ['changed', 'Changed Extrude 1Depth: 10 mm → 20 mm'],
  ])
  fireEvent.change(screen.getByRole('combobox', { name: 'Old' }), { target: { value: 'm:m6' } })
  await waitFor(() => expect(calls.some((c) => c.url === '/documents/d/compare?old=m%3Am6&new=w%3Aalt')).toBe(true))
})
