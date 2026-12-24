import { cleanup, render, screen, within } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import { App } from '../App'
import { Home } from '../home/Home'
import { MeContext } from '../net/me'
import { makeStore } from '../test/fakes'

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
})

const row = (id: string, name: string, extra: object = {}) => ({ id, name, modified: 1_700_000_000, holder: null, open: false, missing: false, ...extra })
const bob = { id: 'p1', email: 'bob@example.test', name: 'Bob', admin: false }

/** A server: /me answers `me` (a 404 when null: folder mode), GET /documents the rows. */
function server(me: object | null, rows: object[]) {
  vi.stubGlobal('fetch', async (url: string) => {
    if (url === '/me') return me === null ? new Response('', { status: 404 }) : new Response(JSON.stringify(me))
    if (url === '/documents') return new Response(JSON.stringify({ documents: rows }))
    if (url === '/health') return new Response(JSON.stringify({ ok: true, version: '1' }))
    return new Response('', { status: 404 })
  })
}

it('with /me answering 404 no hosted control renders', async () => {
  server(null, [row('a', 'Bracket', { role: 'owner', owner: { name: 'Olive', email: 'o@example.test' } }), row('b', 'Hinge')])
  render(<App store={makeStore().store} />)
  await screen.findByRole('list', { name: 'Documents' })
  expect(screen.queryByTestId('person-chip')).toBeNull()
  expect(screen.queryByTestId('doc-owner')).toBeNull()
  expect(screen.queryByTestId('doc-role')).toBeNull()
})

it('with a person the top bar shows the name, and the list shows each owner and the role', async () => {
  server(bob, [row('a', 'Bracket', { role: 'view', owner: { name: 'Olive', email: 'o@example.test' } }), row('b', 'Hinge', { role: 'owner', owner: { name: 'Bob', email: bob.email } })])
  render(<App store={makeStore().store} />)
  expect((await screen.findByTestId('person-chip')).textContent).toBe('Bob')
  const items = within(await screen.findByRole('list', { name: 'Documents' })).getAllByRole('listitem')
  const text = (name: string) => items.find((i) => i.textContent!.includes(name))!
  expect(within(text('Bracket')).getByTestId('doc-owner').textContent).toBe('Olive')
  expect(within(text('Bracket')).getByTestId('doc-role').textContent).toBe('View only')
  expect(within(text('Hinge')).getByTestId('doc-role').textContent).toBe('Owner')
})

it('Share is in the row menu of a Document the person owns, and not of one they may only view', async () => {
  server(bob, [row('a', 'Bracket', { role: 'view' }), row('b', 'Hinge', { role: 'owner' })])
  render(
    <MeContext.Provider value={bob}>
      <Home store={makeStore().store} onOpened={() => {}} />
    </MeContext.Provider>,
  )
  const menus = await screen.findAllByRole('button', { name: 'Document menu' })
  expect(menus).toHaveLength(2)
  menus[0]!.click()
  expect(await screen.findByRole('menuitem', { name: /Download/ })).toBeTruthy()
  expect(screen.queryByRole('menuitem', { name: /Share/ })).toBeNull()
})
