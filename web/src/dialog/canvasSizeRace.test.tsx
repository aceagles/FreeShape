import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { Shell } from '../shell/Shell'
import { MODE_KEY } from '../shell/mode'
import { fixture } from '../test/fixtures'
import { makeStore, stubFetch, tab } from '../test/fakes'
import { displayReply } from '../test/displayServer'
import type { Call } from '../test/fakes'
import type { Description, FieldSpec, FieldValue, OpenReply } from './dialogApi'

// FS-78: Desktop mode's Canvas dialog with Keep aspect ratio on. Width is typed and Tab moves into Height before the server's
// answer arrives; the answer then changes Height (it follows Width). Leaving Height must send nothing: Height was never typed in.
// Before the fix the field took its text as a draft on focus, so leaving it sent the old Height and the old size came back.
// The server's answer is held until the test lets it go, so the order of events is fixed.
vi.mock('three', async (orig) => {
  const three = await orig<typeof import('three')>()
  class FakeRenderer {
    setClearColor() {}
    setPixelRatio() {}
    setSize() {}
    render() {}
    dispose() {}
  }
  return { ...three, WebGLRenderer: FakeRenderer }
})

beforeEach(() => {
  vi.stubGlobal('ResizeObserver', class { observe() {} disconnect() {} })
  window.localStorage.clear()
  window.localStorage.setItem(MODE_KEY, 'desktop')
})
afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
  window.localStorage.clear()
})

const fields: FieldSpec[] = [
  { key: 'width', kind: 'num', standard: true, visible: true, label: 'Width', unit: 'mm', min: 0, signed: false },
  { key: 'height', kind: 'num', standard: true, visible: true, label: 'Height', unit: 'mm', min: 0, signed: false },
  { key: 'keep_aspect', kind: 'check', standard: true, visible: true, label: 'Keep aspect ratio' },
]
const num = (v: number): FieldValue => ({ value: v, text: String(v) })
const open = (): OpenReply => ({
  dialog: 'did1',
  document: 'd',
  tab: 'T1',
  feature: 'F2',
  name: 'Extrude 1',
  revision: 1,
  description: { type: 'canvas', fields, custom: [] } as Description,
  values: { width: num(40), height: num(20), keep_aspect: { value: true } },
  fields: {},
  active: null,
})

/** The scripted server keeps the 2:1 ratio as freeshape/dialog_schema.py `canvas_partner` does; `/update` answers wait for `release`. */
async function setup() {
  const { bytes } = fixture('bracket')
  const base = open()
  let values: Record<string, FieldValue> = { ...base.values }
  const calls = stubFetch((c) => {
    {
      const shown = displayReply(c, bytes, 'T1')
      if (shown) return shown
    }
    if (c.url.endsWith('/features/F2/dialog')) return { status: 201, json: base }
    if (c.url.endsWith('/update')) {
      const sent = (c.body as { values: Record<string, unknown> }).values
      for (const [k, v] of Object.entries(sent)) {
        const n = Number(v)
        if (k === 'width') values = { ...values, width: num(n), height: num(n / 2) }
        else if (k === 'height') values = { ...values, height: num(n), width: num(n * 2) }
        else values = { ...values, [k]: { value: v } }
      }
      return { json: { ...base, values, errors: {}, preview: null } }
    }
    if (c.url.endsWith('/cancel')) return { json: { cancelled: true } }
    return undefined
  })
  const answer = globalThis.fetch
  let held: (() => void)[] = []
  let holding = false
  vi.stubGlobal('fetch', async (url: string, init?: RequestInit) => {
    const reply = answer(url, init) // the call is recorded (and the server's state moves) now; the answer waits
    if (holding && url.endsWith('/update')) await new Promise<void>((r) => held.push(r))
    return reply
  })
  const release = async () => {
    const go = held
    held = []
    await act(async () => {
      for (const r of go) r()
    })
  }
  const { store, sock } = makeStore()
  store.watch('d')
  render(<Shell store={store} documentId="d" onLeave={() => {}} />)
  sock.say({ type: 'hello', client: 'abcdefgh', document: { id: 'd', name: 'Bracket' }, tabs: [tab('T1', 'studio', 'Part Studio 1')], read_only: false, holder: null })
  await screen.findByRole('list', { name: 'Features' })
  await waitFor(() => expect(window.__freeshapeViewport?.revision).toBe(fixture('bracket').outputs.revision))
  const el = screen.getByRole('button', { name: 'Extrude 1' })
  fireEvent.click(el)
  fireEvent.click(el)
  await screen.findByTestId('dialog-form')
  const updates = () => calls.filter((c: Call) => c.method === 'POST' && c.url.endsWith('/update'))
  await waitFor(() => expect(updates().length).toBe(1)) // a Canvas sends its first number back on open, for its preview
  holding = true
  return { updates: () => updates().slice(1).map((c) => (c.body as { values: unknown }).values), release, held: () => held.length }
}

const box = (name: string) => within(screen.getByTestId('dialog-form')).getByRole('textbox', { name }) as HTMLInputElement

it('Width typed, Tab into Height before the answer, then leaving Height: Height follows Width and the old size does not come back', async () => {
  const { updates, release, held } = await setup()
  const width = box('Width')
  fireEvent.pointerDown(width, { pointerId: 1, pointerType: 'mouse', button: 0 })
  act(() => width.focus())
  fireEvent.change(width, { target: { value: '100' } })
  fireEvent.keyDown(width, { key: 'Tab' })
  await waitFor(() => expect(updates()).toEqual([{ width: '100' }]))
  expect(document.activeElement).toBe(box('Height')) // Tab moved on while the answer is still on its way
  expect(held()).toBe(1)
  await release()
  await waitFor(() => expect(box('Width').value).toBe('100')) // the answer is in
  const shownWhileFocused = box('Height').value
  act(() => box('Height').blur())
  await act(async () => {}) // anything leaving Height would send is sent now
  expect(updates()).toEqual([{ width: '100' }]) // before the fix: [{ width: '100' }, { height: '20' }]
  expect([box('Width').value, box('Height').value]).toEqual(['100', '50'])
  expect(shownWhileFocused).toBe('50') // the focused, untouched field shows the answer too (before the fix: the stale 20)
})

it('a Height typed after the answer still goes: only an untouched field gives way to the server', async () => {
  const { updates, release } = await setup()
  const width = box('Width')
  act(() => width.focus())
  fireEvent.change(width, { target: { value: '100' } })
  fireEvent.keyDown(width, { key: 'Tab' })
  await waitFor(() => expect(updates()).toEqual([{ width: '100' }]))
  await release()
  await waitFor(() => expect(box('Width').value).toBe('100'))
  fireEvent.change(box('Height'), { target: { value: '30' } })
  act(() => box('Height').blur())
  await waitFor(() => expect(updates()).toEqual([{ width: '100' }, { height: '30' }]))
  await release()
  await waitFor(() => expect([box('Width').value, box('Height').value]).toEqual(['60', '30']))
})
