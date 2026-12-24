import { act, cleanup, render, screen } from '@testing-library/react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { ConnectionStore, type SocketLike } from '../net/connection'
import { MODE_KEY } from './mode'
import type { Mode } from './mode'
import { Shell } from './Shell'

// FS-78: on a phone held upright (Tablet mode) the left column is a drawer over the view, shut until the top bar's
// Feature panel button opens it. What it looks like is s9_phone_upright.spec.ts; this is the state.
class Sock implements SocketLike {
  readyState = 1
  onopen: SocketLike['onopen'] = null
  onmessage: SocketLike['onmessage'] = null
  onclose: SocketLike['onclose'] = null
  onerror: SocketLike['onerror'] = null
  send() {}
  close() {}
}

function setup(width: number, height: number, mode: Mode = 'tablet') {
  window.localStorage.setItem(MODE_KEY, mode)
  vi.stubGlobal('fetch', async () => new Response('', { status: 404 }))
  vi.stubGlobal('innerWidth', width)
  vi.stubGlobal('innerHeight', height)
  const store = new ConnectionStore({ clientId: 'abcdefgh', url: 'ws://t/ws', createSocket: () => new Sock(), visible: () => true, pingMs: 3_600_000, backoff: () => 3_600_000 })
  store.start()
  render(<Shell store={store} documentId="d" onLeave={() => {}} />)
  return store
}
const resize = (width: number, height: number) =>
  act(() => {
    vi.stubGlobal('innerWidth', width)
    vi.stubGlobal('innerHeight', height)
    window.dispatchEvent(new Event('resize'))
  })

beforeEach(() => window.localStorage.clear())
afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
  window.localStorage.clear()
})

const column = () => screen.getByTestId('left-column')
const toggle = () => screen.getByRole('button', { name: 'Feature panel' })

it('the drawer starts shut; the top bar button opens it over the view, and a tap beside it shuts it', () => {
  const store = setup(402, 874)
  expect(screen.getByTestId('shell').dataset.phone).toBe('upright')
  expect(column().hidden).toBe(true)
  expect(column().dataset.drawer).toBe('closed')
  expect(toggle().getAttribute('aria-expanded')).toBe('false')
  expect(screen.queryByTestId('drawer-scrim')).toBeNull()
  // shut, the panel is not there to a screen reader, and there is no rail
  expect(screen.queryByRole('button', { name: 'Collapse feature panel' })).toBeNull()
  expect(screen.queryByTestId('panel-rail')).toBeNull()

  act(() => toggle().click())
  expect(column().hidden).toBe(false)
  expect(column().dataset.drawer).toBe('open')
  expect(column().style.width).toBe('280px')
  expect(toggle().getAttribute('aria-expanded')).toBe('true')
  expect(screen.getByTestId('feature-panel')).toBeTruthy()

  act(() => screen.getByTestId('drawer-scrim').click())
  expect(column().hidden).toBe(true)
  expect(toggle().getAttribute('aria-expanded')).toBe('false')
  store.stop()
})

it("the button shuts an open drawer, and so does the panel's own Collapse button", () => {
  const store = setup(390, 844)
  act(() => toggle().click())
  act(() => toggle().click())
  expect(column().hidden).toBe(true)
  act(() => toggle().click())
  act(() => screen.getByRole('button', { name: 'Collapse feature panel' }).click())
  expect(column().hidden).toBe(true)
  expect(screen.queryByTestId('drawer-scrim')).toBeNull()
  store.stop()
})

it('a dialog puts the column back in the row, open, and leaves the drawer shut when it closes', () => {
  const store = setup(402, 874)
  act(() => toggle().click())
  act(() => window.__freeshape?.shell.openDialog('Extrude 1'))
  expect(column().hidden).toBe(false)
  expect(column().dataset.drawer).toBeUndefined()
  expect(column().style.width).toBe('280px')
  expect(screen.queryByTestId('drawer-scrim')).toBeNull()
  expect(column().contains(screen.getByRole('dialog', { name: 'Extrude 1' }))).toBe(true)
  expect(toggle().hasAttribute('disabled')).toBe(true)

  act(() => screen.getByRole('button', { name: 'Close dialog' }).click())
  expect(column().hidden).toBe(true)
  expect(column().dataset.drawer).toBe('closed')
  expect(toggle().hasAttribute('disabled')).toBe(false)
  store.stop()
})

it('the phone on its side, a tablet and Desktop mode have no drawer and no button for it', () => {
  for (const [w, h, mode] of [[874, 402, 'tablet'], [1024, 768, 'tablet'], [768, 1024, 'tablet'], [402, 874, 'desktop']] as const) {
    cleanup()
    const store = setup(w, h, mode)
    expect(screen.getByTestId('shell').dataset.phone).toBeUndefined()
    expect(column().hidden).toBe(false)
    expect(column().dataset.drawer).toBeUndefined()
    expect(screen.queryByRole('button', { name: 'Feature panel' })).toBeNull()
    store.stop()
  }
})

it('turning the phone keeps each way up as it was left: the column collapsed on its side, the drawer shut upright', () => {
  const store = setup(874, 402)
  act(() => screen.getByRole('button', { name: 'Collapse feature panel' }).click())
  expect(column().style.width).toBe('56px')
  resize(402, 874)
  expect(column().hidden).toBe(true)
  act(() => toggle().click())
  expect(screen.getByTestId('feature-panel')).toBeTruthy()
  resize(874, 402)
  expect(column().hidden).toBe(false)
  expect(column().dataset.drawer).toBeUndefined()
  expect(column().style.width).toBe('56px')
  expect(screen.getByTestId('panel-rail')).toBeTruthy()
  store.stop()
})
