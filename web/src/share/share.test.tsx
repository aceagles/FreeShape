import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import { ShareDialog } from './ShareDialog'
import { MeContext } from '../net/me'
import type { Me } from '../net/me'
import { stubFetch } from '../test/fakes'

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
})

const owner = { id: 'o', name: 'Olive', email: 'olive@example.test' }
const bob = { kind: 'person', id: 'b', name: 'bob', email: 'bob@example.test', role: 'view' }
const shares = (grants: object[]) => ({ owner, grants })
const user: Me = { id: 'o', email: owner.email, name: 'Olive', admin: false }

function setup(me: Me = user) {
  render(
    <MeContext.Provider value={me}>
      <ShareDialog document={{ id: 'd1', name: 'Bracket' }} onClose={() => {}} />
    </MeContext.Provider>,
  )
}

it('lists the owner and the grants, then PUTs the edited list when a person is added', async () => {
  let list = [bob]
  const calls = stubFetch((c) => {
    if (c.url !== '/documents/d1/shares') return undefined
    if (c.method === 'PUT') {
      list = (c.body as { grants: { email: string; role: string }[] }).grants.map((g) => ({ kind: 'person', id: g.email, name: g.email.split('@')[0]!, email: g.email, role: g.role }))
    }
    return { json: shares(list) }
  })
  setup()
  expect((await screen.findByTestId('share-owner')).textContent).toContain('olive@example.test')
  expect(screen.getAllByTestId('share-grant')).toHaveLength(1)
  fireEvent.change(screen.getByRole('textbox', { name: 'Email' }), { target: { value: 'carol@example.test' } })
  fireEvent.change(screen.getByRole('combobox', { name: 'Access to give' }), { target: { value: 'edit' } })
  await act(async () => screen.getByRole('button', { name: 'Add' }).click())
  const put = calls.find((c) => c.method === 'PUT')!
  expect(put.body).toEqual({
    grants: [
      { kind: 'person', email: 'bob@example.test', role: 'view' },
      { kind: 'person', email: 'carol@example.test', role: 'edit' },
    ],
  })
  await waitFor(() => expect(screen.getAllByTestId('share-grant')).toHaveLength(2))
})

it('removes a grant by PUTting the list without it', async () => {
  const calls = stubFetch((c) => (c.url === '/documents/d1/shares' ? { json: shares(c.method === 'PUT' ? [] : [bob]) } : undefined))
  setup()
  const remove = await screen.findByRole('button', { name: 'Remove bob' })
  await act(async () => remove.click())
  expect(calls.find((c) => c.method === 'PUT')!.body).toEqual({ grants: [] })
  await waitFor(() => expect(screen.queryAllByTestId('share-grant')).toHaveLength(0))
})

it('shows a 403 as "Only the owner can share" and keeps the list', async () => {
  stubFetch((c) => (c.url === '/documents/d1/shares' ? (c.method === 'PUT' ? { status: 403, json: { error: 'you may not share this Document (your role is edit)' } } : { json: shares([bob]) }) : undefined))
  setup()
  await screen.findByTestId('share-owner')
  fireEvent.change(screen.getByRole('textbox', { name: 'Email' }), { target: { value: 'carol@example.test' } })
  await act(async () => screen.getByRole('button', { name: 'Add' }).click())
  expect((await screen.findByRole('alert')).textContent).toBe('Only the owner can share')
  expect(screen.getAllByTestId('share-grant')).toHaveLength(1)
})

it('a non-admin adds by email only; an admin can name a team', async () => {
  const calls = stubFetch((c) => {
    if (c.url === '/teams') return { json: { teams: [{ id: 't1', name: 'Makers', members: [] }] } }
    return c.url === '/documents/d1/shares' ? { json: shares([]) } : undefined
  })
  setup()
  await screen.findByTestId('share-owner')
  expect(calls.some((c) => c.url === '/teams')).toBe(false)
  fireEvent.change(screen.getByRole('textbox', { name: 'Email' }), { target: { value: 'Makers' } })
  await act(async () => screen.getByRole('button', { name: 'Add' }).click())
  expect((await screen.findByRole('alert')).textContent).toBe('Enter an email address.')
  cleanup()
  setup({ ...user, admin: true })
  await waitFor(() => expect(calls.some((c) => c.url === '/teams')).toBe(true))
  await screen.findByTestId('share-owner')
  fireEvent.change(screen.getByRole('textbox', { name: 'Email or team name' }), { target: { value: 'makers' } })
  await act(async () => screen.getByRole('button', { name: 'Add' }).click())
  expect(calls.filter((c) => c.method === 'PUT').at(-1)!.body).toEqual({ grants: [{ kind: 'team', id: 't1', role: 'view' }] })
})
