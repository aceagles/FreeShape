import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import { setWorkspace } from '../net/workspace'
import { makeStore, stubFetch, tab } from '../test/fakes'
import type { Call } from '../test/fakes'
import { useConnection } from '../net/react'
import type { ConnectionStore } from '../net/connection'
import { LinkUpdates, useLinkUpdates } from './LinkUpdates'
import type { LinkEntry } from './LinkUpdates'

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
  setWorkspace('d', 'main')
})

const entry = (more: Partial<LinkEntry>): LinkEntry => ({ document: 'd2', name: 'Flanges', pinned: 'v1', latest: 'v2', update_available: true, error: null, tabs: ['T1'], sources: [{ tab: 'T1', id: 'F1', pinned: 'v1', update_available: true }], ...more })

function Harness({ store, enabled, canUpdate }: { store: ConnectionStore; enabled: boolean; canUpdate: boolean }) {
  const api = useLinkUpdates(store, 'd', enabled)
  const { tabs } = useConnection(store)
  return (
    <>
      <LinkUpdates api={api} tabs={tabs} canUpdate={canUpdate} />
      <output data-testid="outdated">{[...(api.outdated('T1') ?? [])].join()}</output>
    </>
  )
}

function setup(links: LinkEntry[], { enabled = true, canUpdate = true } = {}) {
  let now = links
  const calls = stubFetch((c) => {
    if (!c.url.startsWith('/documents/d/link-updates')) return undefined
    if (c.method === 'GET') return { json: { links: now } }
    now = now.map((l) => ({ ...l, update_available: false, sources: l.sources.map((s) => ({ ...s, update_available: false })) }))
    return { json: { rebuilt: ['T1'], updated: 1, latest: 'v2' } }
  })
  const { store, sock } = makeStore()
  store.watch('d')
  render(<Harness store={store} enabled={enabled} canUpdate={canUpdate} />)
  const hello = () => sock.say({ type: 'hello', client: 'abcdefgh', document: { id: 'd', name: 'Bracket' }, tabs: [tab('T1', 'studio', 'Part Studio 1')], read_only: false, holder: null })
  hello()
  const sent = (method: string) => calls.filter((c: Call) => c.method === method)
  return { sock, sent }
}
const openNotice = async () => fireEvent.click(await screen.findByRole('button', { name: /^Linked Documents/ }))

it('shows an entry with an update, posts Update in the open Workspace and clears', async () => {
  setWorkspace('d', 'alt')
  const { sent } = setup([entry({})])
  await openNotice()
  const panel = screen.getByRole('dialog', { name: 'Linked Documents' })
  expect(panel.textContent).toContain('Version v1 → v2')
  expect(panel.textContent).toContain('Used in Part Studio 1')
  expect(screen.getByTestId('outdated').textContent).toBe('F1')
  fireEvent.click(within(panel).getByRole('button', { name: 'Update Flanges' }))
  await waitFor(() => expect(screen.queryByRole('button', { name: /^Linked Documents/ })).toBeNull())
  expect(sent('POST').map((c) => [c.url, c.body])).toEqual([['/documents/d/link-updates?workspace=alt', { document: 'd2' }]])
  expect(sent('GET').every((c) => c.url.endsWith('?workspace=alt'))).toBe(true)
  expect(screen.getByTestId('outdated').textContent).toBe('')
})

it('an entry with an error shows it and has no Update; a link that is current is not listed', async () => {
  setup([entry({ document: 'd3', name: null, latest: null, update_available: false, error: 'you cannot view this Document' }), entry({ update_available: false })])
  await openNotice()
  const panel = screen.getByRole('dialog', { name: 'Linked Documents' })
  expect(within(panel).getAllByRole('listitem')).toHaveLength(1)
  expect(panel.textContent).toContain('A Document you cannot view')
  expect(panel.textContent).toContain('you cannot view this Document')
  expect(within(panel).queryByRole('button')).toBeNull()
})

it('read-only: the notice without Update', async () => {
  setup([entry({})], { canUpdate: false })
  await openNotice()
  expect(within(screen.getByRole('dialog', { name: 'Linked Documents' })).queryByRole('button')).toBeNull()
})

it('asks again after an edit and on window focus', async () => {
  const { sock, sent } = setup([entry({})])
  await waitFor(() => expect(sent('GET')).toHaveLength(1))
  sock.say({ type: 'changed', document: 'd', revisions: { T1: 2 } })
  await waitFor(() => expect(sent('GET')).toHaveLength(2))
  fireEvent.focus(window)
  await waitFor(() => expect(sent('GET')).toHaveLength(3))
})

it('folder mode asks nothing', async () => {
  const { sent } = setup([entry({})], { enabled: false })
  fireEvent.focus(window)
  await new Promise((r) => setTimeout(r, 20))
  expect(sent('GET')).toHaveLength(0)
})
