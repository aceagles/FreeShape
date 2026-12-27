// @vitest-environment jsdom
import { cleanup, render, renderHook, screen, within } from '@testing-library/react'
import type { ReactNode } from 'react'
import { afterEach, describe, expect, it } from 'vitest'
import { MeContext } from '../net/me'
import type { Me } from '../net/me'
import { makeStore, tab } from '../test/fakes'
import { TabBar } from '../shell/TabBar'
import { PresenceStrip } from './PresenceStrip'
import { initials, othersOnTab, parsePeople } from './presence'
import { usePresenceSender } from './usePresence'

afterEach(cleanup)

const me: Me = { id: '7', email: 'ann@example.com', name: 'Ann Lee', admin: false }
const sam = { person: '9', name: 'Sam Brown', colour: '#4363d8', clients: 1, tab: 'T1', selection: [{ kind: 'face', part: 'p1', index: 2, key: null }] }
const ann = { person: '7', name: 'Ann Lee', colour: '#e6194b', clients: 2, tab: 'T1', selection: [] }

const hello = { type: 'hello', client: 'abcdefgh', document: { id: 'doc-1', name: 'D' }, tabs: [tab('T1', 'studio', 'Part Studio 1'), tab('T2', 'studio', 'Other')], read_only: false, holder: null }
const wrap = (who: Me | null) => ({ children }: { children: ReactNode }) => <MeContext.Provider value={who}>{children}</MeContext.Provider>

function open() {
  const r = makeStore()
  r.store.watch('doc-1')
  r.sock.say(hello)
  return r
}

describe('the avatar strip', () => {
  it('shows one avatar per person in their colour, and oneself once', () => {
    const { store, sock } = open()
    render(<PresenceStrip store={store} />, { wrapper: wrap(me) })
    sock.say({ type: 'presence', document: 'doc-1', workspace: 'w', people: [ann, sam] })
    const avatars = screen.getAllByTestId('presence-avatar')
    expect(avatars).toHaveLength(2)
    expect(avatars.map((a) => a.textContent)).toEqual(['AL', 'SB'])
    expect(avatars.map((a) => a.style.background)).toEqual(['rgb(230, 25, 75)', 'rgb(67, 99, 216)'])
    expect(avatars[0]!.hasAttribute('data-self')).toBe(true)
    expect(within(screen.getByRole('group', { name: 'People present' })).getAllByTestId('presence-avatar')).toHaveLength(2)
    store.stop()
  })

  it('folds a crowd into +N, and follows the next message', () => {
    const { store, sock } = open()
    render(<PresenceStrip store={store} />, { wrapper: wrap(me) })
    const many = Array.from({ length: 7 }, (_, i) => ({ ...sam, person: `p${i}`, name: `Person ${i}` }))
    sock.say({ type: 'presence', document: 'doc-1', people: [ann, ...many] })
    expect(screen.getAllByTestId('presence-avatar')).toHaveLength(4) // four people, then the +N
    expect(screen.getByTestId('presence-more').textContent).toBe('+4')
    sock.say({ type: 'presence', document: 'doc-1', people: [ann] })
    expect(screen.getAllByTestId('presence-avatar')).toHaveLength(1)
    store.stop()
  })

  it('shows nothing in folder mode', () => {
    const { store, sock } = open()
    render(<PresenceStrip store={store} />, { wrapper: wrap(null) })
    sock.say({ type: 'presence', document: 'doc-1', people: [ann, sam] })
    expect(screen.queryByTestId('presence-strip')).toBeNull()
    store.stop()
  })

  it('ignores a message about another Document', () => {
    const { store, sock } = open()
    render(<PresenceStrip store={store} />, { wrapper: wrap(me) })
    sock.say({ type: 'presence', document: 'other', people: [ann, sam] })
    expect(screen.queryByTestId('presence-strip')).toBeNull()
    store.stop()
  })
})

describe('the tab bar', () => {
  it('marks a tab where someone else is, in their colour', () => {
    const { store, sock } = open()
    const people = [ann, { ...sam, tab: 'T2' }]
    sock.say({ type: 'presence', document: 'doc-1', people })
    const noop = () => undefined
    render(<TabBar tabs={store.getState().tabs} currentTab="T1" readOnly={false} onSelect={noop} onAdd={noop} onRename={noop} onDelete={noop} marks={new Map([['T2', parsePeople(people).filter((p) => p.person !== '7')]])} />)
    const dots = screen.getAllByTestId('tab-presence')
    expect(dots).toHaveLength(1)
    expect(dots[0]!.closest('button')!.textContent).toContain('Other')
    expect((dots[0]!.firstElementChild as HTMLElement).style.background).toBe('rgb(67, 99, 216)')
    store.stop()
  })
})

describe('what others selected', () => {
  it("hands another person's selection to the viewport with their colour, and not one's own or another tab's", () => {
    const people = parsePeople([ann, { ...sam, selection: [...sam.selection] }, { ...sam, person: '11', colour: '#3cb44b', tab: 'T2' }, { ...ann, selection: [{ kind: 'edge', part: 'p1', index: 1, key: null }] }])
    expect(othersOnTab(people, '7', 'T1')).toEqual([{ colour: '#4363d8', items: [{ kind: 'face', part: 'p1', index: 2, key: null }] }])
    expect(othersOnTab(people, '7', null)).toEqual([])
  })

  it('drops a pick the client does not know', () => {
    expect(parsePeople([{ ...sam, selection: [{ kind: 'bogus', part: null, index: 0 }, { kind: 'part', part: 'p', index: -1 }] }])[0]!.selection).toHaveLength(1)
  })
})

describe('sending presence', () => {
  const item = { kind: 'face' as const, part: 'p1', index: 2, key: null }
  it('sends the tab and the selection, and again when the socket is greeted anew', () => {
    const { store, sock } = open()
    const { rerender } = renderHook(({ t, items }) => usePresenceSender(store, t, items), { wrapper: wrap(me), initialProps: { t: 'T1' as string | null, items: [] as (typeof item)[] } })
    expect(sock.sent.at(-1)).toEqual({ type: 'presence', document: 'doc-1', tab: 'T1', selection: [] })
    rerender({ t: 'T1', items: [item] })
    expect(sock.sent.at(-1)).toEqual({ type: 'presence', document: 'doc-1', tab: 'T1', selection: [item] })
    rerender({ t: 'T2', items: [item] })
    expect(sock.sent.at(-1)).toMatchObject({ tab: 'T2' })
    const n = sock.sent.length
    sock.say(hello)
    expect(sock.sent.length).toBe(n + 1)
    store.stop()
  })

  it('sends nothing in folder mode', () => {
    const { store, sock } = open()
    const before = sock.sent.length
    renderHook(() => usePresenceSender(store, 'T1', [item]), { wrapper: wrap(null) })
    expect(sock.sent.length).toBe(before)
    store.stop()
  })
})

it('takes initials from a name or an email', () => {
  expect(initials('Ann Lee')).toBe('AL')
  expect(initials('sam')).toBe('SA')
  expect(initials('sam.brown@example.com')).toBe('SB')
  expect(initials('')).toBe('?')
})
