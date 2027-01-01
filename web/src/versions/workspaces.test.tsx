import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { App } from '../App'
import { Shell } from '../shell/Shell'
import { MODE_KEY } from '../shell/mode'
import { MeContext } from '../net/me'
import type { Role } from '../net/me'
import { baseWorkspace, MAIN, setWorkspace } from '../net/workspace'
import { makeStore, stubFetch, tab } from '../test/fakes'
import type { Call } from '../test/fakes'

const me = { id: 'p1', email: 'bob@example.test', name: 'Bob', admin: false }
const tabs = [tab('T1', 'studio', 'Part Studio 1')]
const opened = { document: { id: 'd', name: 'Bracket' }, tabs, read_only: false, holder: null }
const v1 = { id: 'v-1', name: 'First cut', note: '', person: 'Alice', created: 1_800_000_000, microversion: 'm1', workspace: 'main' }
const ws = (id: string, name: string, head: string) => ({ id, name, head, created: 1_800_000_000, person: 'Alice', from: null })
const all = [ws('w0', 'main', 'm5'), ws('w1', 'alt', 'm6'), ws('w2', 'spare', 'm1')]

beforeEach(() => {
  window.localStorage.clear()
  window.localStorage.setItem(MODE_KEY, 'tablet')
  window.history.replaceState(null, '', '/')
  Object.defineProperty(window, 'innerWidth', { configurable: true, value: 1366 })
})
afterEach(() => {
  cleanup()
  setWorkspace('d', MAIN)
  vi.unstubAllGlobals()
  window.localStorage.clear()
  window.history.replaceState(null, '', '/')
})

type Reply = { status?: number; json: unknown }
function server(over: (c: Call, path: string, query: string) => Reply | undefined = () => undefined) {
  return (c: Call) => {
    const [path = '', query = ''] = c.url.split('?')
    const own = over(c, path, query)
    if (own) return own
    if (path === '/me') return { json: me }
    if (path === '/health') return { json: { version: '1' } }
    if (path === '/documents') return { json: { documents: [{ id: 'd', name: 'Bracket', modified: 1, holder: null, open: false, missing: false }] } }
    if (path === '/documents/d/workspaces') return c.method === 'POST' ? { status: 201, json: ws('w3', 'beta', 'm1') } : { json: { workspaces: all } }
    if (path.startsWith('/documents/d/workspaces/')) return { json: {} }
    if (path === '/documents/d/history') return { json: { items: [{ id: 'm6', person: query.includes('=alt') ? 'Carol' : 'Alice', created: 1_800_000_000, kind: 'edit', summary: [] }], next: null } }
    if (path === '/documents/d/versions') return { json: [v1] }
    if (path === '/documents/d/open') return { json: opened }
    if (path === '/documents/d/close') return { json: { closed: true } }
    return undefined
  }
}

async function mount(role: Role = 'edit', answer = server()) {
  const calls = stubFetch(answer)
  const { store, sock } = makeStore()
  store.watch('d')
  render(
    <MeContext.Provider value={me}>
      <Shell store={store} documentId="d" role={role} onLeave={() => {}} />
    </MeContext.Provider>,
  )
  sock.say({ type: 'hello', client: 'abcdefgh', ...opened, workspace: 'main' })
  return { calls, sock }
}

const button = (name: string | RegExp) => screen.getByRole('button', { name })
const press = (name: string | RegExp) => act(async () => button(name).click())
const row = (name: string) => screen.getAllByTestId('workspace-row').find((r) => r.querySelector('.versions-name')!.textContent === name)!
const picker = async () => {
  await press(/^Workspace /)
  await screen.findAllByTestId('workspace-row')
}
const dialog = () => within(screen.getByRole('dialog'))
const confirm = (name: string) => act(async () => dialog().getByRole('button', { name }).click())
const field = () => screen.getByRole('textbox', { name: 'Name' })

it('lists the Workspaces with who changed each last; main shows no Rename or Delete', async () => {
  await mount()
  await picker()
  await waitFor(() => expect(row('alt').textContent).toContain('by Carol'))
  expect(screen.getAllByTestId('workspace-row')).toHaveLength(3)
  expect(screen.queryByRole('button', { name: 'Delete main' })).toBeNull()
  expect(screen.queryByRole('button', { name: 'Rename main' })).toBeNull()
  expect(button('Delete alt')).toBeTruthy()
})

it('says who made the Workspace when its history cannot be read', async () => {
  await mount(
    'edit',
    server((_, path) => (path === '/documents/d/history' ? { status: 404, json: {} } : undefined)),
  )
  await picker()
  expect(row('alt').textContent).toMatch(/Made .* by Alice/)
})

it('switching opens the Workspace, moves the socket to it and closes the one left', async () => {
  const { calls, sock } = await mount()
  await picker()
  await act(async () => within(row('alt')).getByText('alt').click())
  expect(calls.some((c) => c.url === '/documents/d/open?workspace=alt')).toBe(true)
  expect(calls.some((c) => c.url === '/documents/d/close')).toBe(true)
  expect(sock.sent).toContainEqual({ type: 'subscribe', document: 'd', workspace: 'alt' })
  expect(button('Workspace alt')).toBeTruthy()
  expect(screen.queryByRole('dialog')).toBeNull()

  // the open one: Rename and Delete are off, and why is said
  await picker()
  expect((button('Delete alt') as HTMLButtonElement).disabled).toBe(true)
  expect(row('alt').textContent).toContain('Open another Workspace')
})

it('New Workspace posts the chosen Version and moves to it', async () => {
  const { calls } = await mount()
  await picker()
  await press('New Workspace')
  fireEvent.change(field(), { target: { value: 'beta' } })
  await screen.findByRole('option', { name: 'Version First cut' })
  fireEvent.change(screen.getByRole('combobox', { name: 'From' }), { target: { value: 'v-1' } })
  await confirm('Create')
  expect(calls.find((c) => c.method === 'POST' && c.url === '/documents/d/workspaces')!.body).toEqual({ name: 'beta', from: { version: 'v-1' } })
  expect(baseWorkspace('d')).toBe('beta')
})

it('New Workspace from the current state posts the open head', async () => {
  const { calls } = await mount()
  await picker()
  await press('New Workspace')
  fireEvent.change(field(), { target: { value: 'beta' } })
  await confirm('Create')
  expect(calls.find((c) => c.method === 'POST' && c.url === '/documents/d/workspaces')!.body).toEqual({ name: 'beta', from: { microversion: 'm5' } })
})

it('explains a name the server would refuse, and a taken one', async () => {
  await mount(
    'edit',
    server((c, path) => (c.method === 'POST' && path === '/documents/d/workspaces' ? { status: 409, json: { error: 'a Workspace with that name exists' } } : undefined)),
  )
  await picker()
  await press('New Workspace')
  fireEvent.change(field(), { target: { value: 'my branch' } })
  expect(dialog().getByRole('alert').textContent).toContain('no spaces')
  expect((dialog().getByRole('button', { name: 'Create' }) as HTMLButtonElement).disabled).toBe(true)
  fireEvent.change(field(), { target: { value: 'alt' } })
  await confirm('Create')
  expect(dialog().getByRole('alert').textContent).toContain('already a Workspace called "alt"')
})

it('Rename and Delete act on another Workspace, and show the refusal when someone has it open', async () => {
  const { calls } = await mount(
    'edit',
    server((c) => (c.method === 'DELETE' ? { status: 409, json: { error: 'the Workspace is open; close it first' } } : undefined)),
  )
  await picker()
  await press('Rename spare')
  fireEvent.change(field(), { target: { value: 'old' } })
  await confirm('Rename')
  expect(calls.find((c) => c.method === 'PATCH')).toMatchObject({ url: '/documents/d/workspaces/w2', body: { name: 'old' } })

  await screen.findAllByTestId('workspace-row')
  await press('Delete alt')
  await confirm('Delete')
  expect(calls.find((c) => c.method === 'DELETE')!.url).toBe('/documents/d/workspaces/w1')
  expect((await dialog().findByRole('alert')).textContent).toContain('the Workspace is open')
})

it('Branch from here on a Version starts the dialog on that Version', async () => {
  await mount()
  await press('Versions')
  await screen.findByTestId('version-row')
  await press(/^Branch from here/)
  await screen.findByRole('option', { name: 'Version First cut' })
  expect((screen.getByRole('combobox', { name: 'From' }) as HTMLSelectElement).value).toBe('v-1')
})

it('a view-only person may open a Workspace and nothing else', async () => {
  await mount('view')
  await picker()
  expect(screen.queryByRole('button', { name: 'New Workspace' })).toBeNull()
  expect(screen.queryByRole('button', { name: /^(Rename|Delete) / })).toBeNull()
})

function app(answer = server()) {
  const calls = stubFetch(answer)
  const { store, sock } = makeStore()
  render(<App store={store} />)
  return { calls, sock }
}

it('starting with ?doc=…&w=… opens that Workspace, and switching writes w into the URL', async () => {
  window.history.replaceState(null, '', '/?doc=d&w=alt')
  const { calls, sock } = app()
  await screen.findByRole('button', { name: 'Workspace alt' })
  expect(calls.some((c) => c.url === '/documents/d/open?workspace=alt')).toBe(true)
  expect(sock.sent).toContainEqual({ type: 'subscribe', document: 'd', workspace: 'alt' })
  expect(window.location.search).toBe('?doc=d&w=alt')

  await picker()
  await act(async () => within(row('spare')).getByText('spare').click())
  expect(window.location.search).toBe('?doc=d&w=spare')
  await picker()
  await act(async () => within(row('main')).getByText('main').click())
  expect(window.location.search).toBe('?doc=d')
})

it('an unknown Workspace in the URL goes home with a message', async () => {
  window.history.replaceState(null, '', '/?doc=d&w=gone')
  app(server((_, path) => (path === '/documents/d/open' ? { status: 404, json: { error: 'not found' } } : undefined)))
  expect(await screen.findByText(/There is no such Document or Workspace/)).toBeTruthy()
  expect(window.location.search).toBe('')
})

it('ids that are not ids are not sent', async () => {
  window.history.replaceState(null, '', '/?doc=..&w=%40m1')
  const { calls } = app()
  expect(await screen.findByText(/There is no such Document or Workspace/)).toBeTruthy()
  expect(calls.some((c) => c.url.includes('/open'))).toBe(false)
})
