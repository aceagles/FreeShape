import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { Shell } from '../shell/Shell'
import { MODE_KEY } from '../shell/mode'
import { MeContext } from '../net/me'
import type { Role } from '../net/me'
import { MAIN, setWorkspace } from '../net/workspace'
import { makeStore, stubFetch, tab } from '../test/fakes'
import type { Call } from '../test/fakes'

const me = { id: 'p1', email: 'bob@example.test', name: 'Bob', admin: false }
const tabs = [tab('T1', 'studio', 'Part Studio 1')]
const opened = { document: { id: 'd', name: 'Bracket' }, tabs, read_only: false, holder: null }
const v1 = { id: 'v-1', name: 'First cut', note: 'for review', person: 'Alice', created: 1_800_000_000, microversion: 'm1', workspace: 'main' }
const item = (id: string, person: string, summary: string, kind = 'edit') => ({ id, parents: [], person, created: 1_800_000_000, kind, summary })

beforeEach(() => {
  window.localStorage.clear()
  window.localStorage.setItem(MODE_KEY, 'tablet')
  Object.defineProperty(window, 'innerWidth', { configurable: true, value: 1366 })
})
afterEach(() => {
  cleanup()
  setWorkspace('d', MAIN)
  vi.unstubAllGlobals()
  window.localStorage.clear()
})

function server(restore: { status?: number; json: unknown } = { json: {} }) {
  return (c: Call) => {
    const [path, query = ''] = c.url.split('?')
    if (path === '/documents/d/versions') return c.method === 'POST' ? { status: 201, json: v1 } : { json: [v1] }
    if (path === '/documents/d/history')
      return query.includes('before=')
        ? { json: { items: [item('m1', 'Alice', 'Added Sketch 1')], next: null } }
        : { json: { items: [item('m2', 'Bob', 'Changed Extrude 1 depth')], next: 'm2' } }
    if (path === '/documents/d/open') return { json: query.startsWith('at=') ? { ...opened, at: 'm1', workspace: '@m1' } : opened }
    if (path === '/documents/d/restore') return restore
    if (path === '/documents/d/tabs') return { json: opened }
    return undefined
  }
}

async function mount(role: Role, answer = server()) {
  const calls = stubFetch(answer)
  const { store, sock } = makeStore()
  store.watch('d')
  render(
    <MeContext.Provider value={me}>
      <Shell store={store} documentId="d" role={role} onLeave={() => {}} />
    </MeContext.Provider>,
  )
  sock.say({ type: 'hello', client: 'abcdefgh', ...opened, workspace: 'main' })
  await act(async () => screen.getByRole('button', { name: 'Versions' }).click())
  await screen.findByTestId('version-row')
  return { calls, store, sock }
}

const tools = () => within(screen.getByRole('toolbar', { name: 'Tools' })).getAllByRole('button') as HTMLButtonElement[]
const sketchTool = () => tools().find((b) => b.dataset.tool === 'sketch')!

it('lists Versions and history rows, and reads older history on request', async () => {
  await mount('edit')
  expect(screen.getByTestId('version-row').textContent).toContain('First cut')
  expect(screen.getByTestId('version-row').textContent).toContain('for review')
  expect(screen.getByTestId('version-row').textContent).toContain('Alice')
  expect(screen.getByTestId('history-row').textContent).toContain('Changed Extrude 1 depth')
  await act(async () => screen.getByRole('button', { name: 'Show older' }).click())
  expect(screen.getAllByTestId('history-row').map((r) => r.textContent)).toEqual([expect.stringContaining('Bob'), expect.stringContaining('Added Sketch 1')])
})

it('Create Version posts the name and note', async () => {
  const { calls } = await mount('edit')
  fireEvent.click(screen.getByRole('button', { name: 'Create Version' }))
  fireEvent.change(screen.getByRole('textbox', { name: 'Name' }), { target: { value: 'v2' } })
  fireEvent.change(screen.getByRole('textbox', { name: 'Note' }), { target: { value: 'ready' } })
  await act(async () => within(screen.getByRole('dialog')).getByRole('button', { name: 'Create' }).click())
  const post = calls.find((c) => c.method === 'POST' && c.url === '/documents/d/versions')!
  expect(post.body).toEqual({ name: 'v2', note: 'ready', workspace: 'main' })
  await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
})

it('opening a Version shows the banner, disables editing and puts the Workspace on the session; Back removes it', async () => {
  const { calls, sock } = await mount('edit')
  expect(sketchTool().disabled).toBe(false)
  await act(async () => within(screen.getByTestId('version-row')).getByText('First cut').click())
  expect(calls.some((c) => c.url === '/documents/d/open?at=v%3Av-1')).toBe(true)
  expect(screen.getByTestId('past-banner').textContent).toContain('Version "First cut"')
  expect(sketchTool().disabled).toBe(true)
  expect((screen.getByRole('button', { name: 'Save' }) as HTMLButtonElement).disabled).toBe(true)
  expect((screen.getByRole('button', { name: 'Add tab' }) as HTMLButtonElement).disabled).toBe(true)
  expect(sock.sent.at(-1)).toMatchObject({ type: expect.any(String), document: 'd', workspace: '@m1' })
  expect(sock.sent).toContainEqual({ type: 'subscribe', document: 'd', workspace: '@m1' })
  expect(calls.some((c) => c.url === '/documents/d/tabs/T1/display?workspace=%40m1')).toBe(true)
  // the feature types are a dialog route, which a past state refuses: not asked
  expect(calls.some((c) => c.url.includes('/features/types') && c.url.includes('%40m1'))).toBe(false)

  await act(async () => screen.getByRole('button', { name: 'Back to Workspace' }).click())
  expect(screen.queryByTestId('past-banner')).toBeNull()
  expect(sketchTool().disabled).toBe(false)
  expect(calls.some((c) => c.url === '/documents/d/open')).toBe(true)
  expect(calls.some((c) => c.url === '/documents/d/close?workspace=%40m1')).toBe(true)
  expect(sock.sent).toContainEqual({ type: 'unsubscribe', document: 'd', workspace: '@m1' })
})

it('Restore asks first, then posts the Microversion', async () => {
  const { calls } = await mount('edit')
  fireEvent.click(within(screen.getByTestId('history-row')).getByRole('button', { name: /^Restore/ }))
  expect(calls.some((c) => c.url === '/documents/d/restore')).toBe(false)
  await act(async () => within(screen.getByRole('dialog')).getByRole('button', { name: 'Restore' }).click())
  expect(calls.find((c) => c.url === '/documents/d/restore')!.body).toEqual({ workspace: 'main', microversion: 'm2' })
})

it('a 409 claimed reply to Restore names the holders', async () => {
  await mount('edit', server({ status: 409, json: { error: 'claimed', holders: [{ person: 'p2', name: 'Alice' }] } }))
  fireEvent.click(within(screen.getByTestId('version-row')).getByRole('button', { name: /^Restore/ }))
  await act(async () => within(screen.getByRole('dialog')).getByRole('button', { name: 'Restore' }).click())
  expect((await within(screen.getByRole('complementary', { name: 'Versions and history' })).findByRole('alert')).textContent).toContain('Alice is editing')
})

it('a view-only person sees neither Create Version nor Restore', async () => {
  const { calls } = await mount('view')
  expect(calls.some((c) => c.url.includes('/features/types'))).toBe(false)
  expect(screen.queryByRole('button', { name: 'Create Version' })).toBeNull()
  expect(screen.queryByRole('button', { name: /^Restore/ })).toBeNull()
})

it('folder mode has no Versions button', () => {
  stubFetch(() => undefined)
  const { store } = makeStore()
  store.watch('d')
  render(<Shell store={store} documentId="d" onLeave={() => {}} />)
  expect(screen.queryByRole('button', { name: 'Versions' })).toBeNull()
})
