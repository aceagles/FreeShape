import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { ConnectionStore, defaultBackoff, type SocketLike } from './connection'

class FakeSocket implements SocketLike {
  static all: FakeSocket[] = []
  readyState = 0
  sent: string[] = []
  onopen: SocketLike['onopen'] = null
  onmessage: SocketLike['onmessage'] = null
  onclose: SocketLike['onclose'] = null
  onerror: SocketLike['onerror'] = null
  constructor(readonly url: string) {
    FakeSocket.all.push(this)
  }
  send(data: string) {
    this.sent.push(data)
  }
  close() {
    this.readyState = 3
  }
  open() {
    this.readyState = 1
    this.onopen?.({})
  }
  say(msg: object) {
    this.onmessage?.({ data: JSON.stringify(msg) })
  }
  drop() {
    this.readyState = 3
    this.onclose?.({})
  }
}

const tab = (revision: number | null) => ({
  id: 'T1', kind: 'studio', name: 'bracket', state: 'ok', error: null, dirty: false, revision,
})
const hello = (revision = 3) => ({ type: 'hello', client: 'c', document: { id: 'd', name: 'Bracket' }, tabs: [tab(revision)] })

function make(extra: Partial<ConstructorParameters<typeof ConnectionStore>[0]> = {}) {
  let now = 1000
  const store = new ConnectionStore({
    url: 'ws://test/ws?client=abcdefgh',
    clientId: 'abcdefgh',
    createSocket: (url) => new FakeSocket(url),
    backoff: (n) => 100 * (n + 1),
    now: () => now,
    visible: () => true,
    ...extra,
  })
  return { store, tick: (ms: number) => (now += ms) }
}

beforeEach(() => {
  FakeSocket.all = []
  vi.useFakeTimers()
})
afterEach(() => vi.useRealTimers())

it('connects to /ws with the client id and is connected after hello', () => {
  const { store } = make()
  store.start()
  const s = FakeSocket.all[0]!
  expect(s.url).toBe('ws://test/ws?client=abcdefgh')
  s.open()
  expect(store.getState().connected).toBe(false)
  s.say(hello())
  expect(store.getState()).toMatchObject({ connected: true, document: { id: 'd', name: 'Bracket' }, revisions: { T1: 3 } })
  expect(store.getState().tabs.map((t) => t.id)).toEqual(['T1'])
  store.stop()
})

it('delivers the preview of a new feature, whose feature is null on the wire, with an empty feature id', () => {
  const { store } = make()
  const got: Array<{ dialog: string; feature: string; preview: number }> = []
  store.onPreview((m) => got.push({ dialog: m.dialog, feature: m.feature, preview: m.preview }))
  store.start()
  const s = FakeSocket.all[0]!
  s.open()
  s.say(hello())
  const base = { type: 'preview', document: 'd', tab: 'T1', dialog: 'did1', revision: 3, ok: true, outputs: true, error: null }
  s.say({ ...base, feature: null, preview: 1 })
  s.say({ ...base, feature: 'F2', preview: 2 })
  s.say({ ...base, feature: 7, preview: 3 })
  expect(got).toEqual([
    { dialog: 'did1', feature: '', preview: 1 },
    { dialog: 'did1', feature: 'F2', preview: 2 },
  ])
  store.stop()
})

it('reconnects after the socket closes and reports connected false in between', () => {
  const { store } = make()
  store.start()
  FakeSocket.all[0]!.open()
  FakeSocket.all[0]!.say(hello())
  expect(store.getState().connected).toBe(true)
  FakeSocket.all[0]!.drop()
  expect(store.getState().connected).toBe(false)
  expect(FakeSocket.all.length).toBe(1)
  vi.advanceTimersByTime(99)
  expect(FakeSocket.all.length).toBe(1)
  vi.advanceTimersByTime(1)
  expect(FakeSocket.all.length).toBe(2)
  expect(store.getState().connected).toBe(false)
  FakeSocket.all[1]!.open()
  FakeSocket.all[1]!.say(hello())
  expect(store.getState().connected).toBe(true)
  store.stop()
})

it('backs off while the server stays away and starts over after a connect', () => {
  const { store } = make()
  store.start()
  FakeSocket.all[0]!.drop()
  vi.advanceTimersByTime(100)
  FakeSocket.all[1]!.drop()
  vi.advanceTimersByTime(199)
  expect(FakeSocket.all.length).toBe(2)
  vi.advanceTimersByTime(1)
  expect(FakeSocket.all.length).toBe(3)
  FakeSocket.all[2]!.open()
  FakeSocket.all[2]!.drop()
  vi.advanceTimersByTime(100)
  expect(FakeSocket.all.length).toBe(4)
  store.stop()
})

it('keeps the newest revision per tab and tells the listeners of a tab that moved', () => {
  const { store } = make()
  const seen: number[] = []
  store.onRevision('T1', (r) => seen.push(r))
  store.start()
  const s = FakeSocket.all[0]!
  s.open()
  s.say(hello(3))
  expect(seen).toEqual([])
  s.say({ type: 'changed', client: 'other', rebuilt: ['T1'], revisions: { T1: 4 } })
  s.say({ type: 'changed', client: 'other', rebuilt: ['T1'], revisions: { T1: 2 } })
  expect(seen).toEqual([4])
  expect(store.getState().revisions.T1).toBe(4)
  s.drop()
  vi.advanceTimersByTime(100)
  FakeSocket.all[1]!.open()
  FakeSocket.all[1]!.say(hello(6))                 // edits made while the socket was down
  expect(seen).toEqual([4, 6])
  store.stop()
})

it('pings every 250 ms while visible and records the round trip of each pong', () => {
  const { store, tick } = make()
  store.start()
  const s = FakeSocket.all[0]!
  s.open()
  vi.advanceTimersByTime(250)
  expect(s.sent).toEqual([])                       // no hello yet
  s.say(hello())
  tick(0)
  vi.advanceTimersByTime(250)
  expect(s.sent.length).toBe(1)
  const ping = JSON.parse(s.sent[0]!) as { type: string; t: number }
  expect(ping.type).toBe('ping')
  tick(12)
  s.say({ type: 'pong', t: ping.t })
  expect(store.rttSummary()).toEqual({ count: 1, median: 12, worst: 12 })
  vi.advanceTimersByTime(500)
  expect(s.sent.length).toBe(3)
  store.stop()
})

it('does not ping while the page is hidden', () => {
  let visible = false
  const { store } = make({ visible: () => visible })
  store.start()
  FakeSocket.all[0]!.open()
  FakeSocket.all[0]!.say(hello())
  vi.advanceTimersByTime(1000)
  expect(FakeSocket.all[0]!.sent).toEqual([])
  visible = true
  vi.advanceTimersByTime(250)
  expect(FakeSocket.all[0]!.sent.length).toBe(1)
  store.stop()
})

it('keeps only the last 200 round trips', () => {
  const { store } = make()
  store.start()
  const s = FakeSocket.all[0]!
  s.open()
  s.say(hello())
  for (let i = 0; i < 230; i++) s.say({ type: 'pong', t: 1000 - i })
  expect(store.rttSummary().count).toBe(200)
  store.stop()
})

it('ignores messages that are not JSON objects and stops cleanly', () => {
  const { store } = make()
  store.start()
  const s = FakeSocket.all[0]!
  s.open()
  s.onmessage?.({ data: 'nope' })
  s.onmessage?.({ data: '[1]' })
  s.onmessage?.({ data: new ArrayBuffer(2) })
  expect(store.getState().connected).toBe(false)
  store.stop()
  s.drop()
  vi.advanceTimersByTime(60_000)
  expect(FakeSocket.all.length).toBe(1)
})

it('sends the id kept for this tab on every connect, including after a reload', () => {
  window.sessionStorage.clear()
  const urls: string[] = []
  const create = (url: string) => {
    urls.push(url)
    return new FakeSocket(url)
  }
  const first = new ConnectionStore({ createSocket: create, visible: () => true })
  first.start()
  FakeSocket.all[0]!.drop()
  vi.advanceTimersByTime(1000)
  first.stop()
  const reloaded = new ConnectionStore({ createSocket: create, visible: () => true })    // a new page, same tab
  reloaded.start()
  reloaded.stop()
  expect(urls.length).toBe(3)
  const ids = urls.map((u) => new URL(u).searchParams.get('client'))
  expect(ids[0]).toMatch(/^[0-9a-f]{32}$/)
  expect(new Set(ids).size).toBe(1)
  expect(urls[0]).toMatch(/^ws:\/\/[^/]+\/ws\?client=/)
})

// I7.5: recover from a host restart
const reply = (revision: number) => ({ document: { id: 'd', name: 'Bracket' }, tabs: [tab(revision)], read_only: false, holder: null })
const flush = async () => {
  for (let i = 0; i < 10; i++) await Promise.resolve()
}

function makeRestart() {
  const health = { up: false, calls: 0 }
  const reopen = vi.fn((id: string) => Promise.resolve(reply(id === '' ? 0 : 1)))
  const fetchTabs = vi.fn((id: string) => Promise.resolve(reply(id === '' ? 0 : 1)))
  const post = vi.fn()
  const m = make({
    backoff: (n) => Math.min(1000 * 2 ** n, 15000),
    checkHealth: async () => {
      health.calls++
      return health.up
    },
    reopen,
    fetchTabs,
    post,
  })
  return { ...m, health, reopen, fetchTabs, post }
}

it('backs off from 1 s doubling to 15 s by default', () => {
  expect([0, 1, 2, 3, 4, 5, 9].map(defaultBackoff)).toEqual([1000, 2000, 4000, 8000, 15000, 15000, 15000])
})

it('shows Reconnecting when the socket closes and /health fails, and keeps asking /health until it answers', async () => {
  const { store, health } = makeRestart()
  store.watch('d')
  store.start()
  FakeSocket.all[0]!.open()
  FakeSocket.all[0]!.say(hello(3))
  expect(store.getState().reconnecting).toBe(false)
  FakeSocket.all[0]!.drop()
  await flush()
  expect(store.getState()).toMatchObject({ connected: false, reconnecting: true })
  await vi.advanceTimersByTimeAsync(1000)
  await vi.advanceTimersByTimeAsync(2000)
  await vi.advanceTimersByTimeAsync(4000)
  expect(FakeSocket.all.length).toBe(1)          // the socket is not retried while /health fails
  expect(health.calls).toBeGreaterThanOrEqual(4)
  health.up = true
  await vi.advanceTimersByTimeAsync(8000)
  expect(FakeSocket.all.length).toBe(2)
  store.stop()
})

it('reopens the Document, refetches the tab list and the outputs, and re-sends an unacknowledged edit once with its base', async () => {
  const { store, health, reopen, fetchTabs, post } = makeRestart()
  const { ApiError } = await import('./api')
  post.mockRejectedValueOnce(new ApiError(0, 'down')).mockResolvedValue({ rebuilt: ['T1'] })
  store.watch('d')
  store.start()
  FakeSocket.all[0]!.open()
  FakeSocket.all[0]!.say(hello(3))
  const epoch = store.getState().epoch
  const done = store.edit('T1', { op: 'set_param', value: 13 })
  await flush()
  FakeSocket.all[0]!.drop()
  await flush()
  expect(store.getState().reconnecting).toBe(true)
  expect(post).toHaveBeenCalledTimes(1)
  health.up = true
  await vi.advanceTimersByTimeAsync(1000)
  FakeSocket.all[1]!.open()
  FakeSocket.all[1]!.say({ type: 'hello', client: 'c', document: null, tabs: [] })
  await flush()
  expect(reopen).toHaveBeenCalledWith('d')
  expect(fetchTabs).toHaveBeenCalledWith('d')
  expect(store.getState()).toMatchObject({ connected: true, reconnecting: false, tabs: [{ id: 'T1' }] })
  expect(store.getState().epoch).toBeGreaterThan(epoch)       // the panels fetch their outputs again
  await expect(done).resolves.toEqual({ rebuilt: ['T1'] })
  expect(post).toHaveBeenCalledTimes(2)
  expect(post.mock.calls[1]).toEqual(post.mock.calls[0])       // same Document, tab, edit, client and original base 3
  expect(post.mock.calls[1]![4]).toBe(3)
  // a later hello does not send it a third time
  FakeSocket.all[1]!.say(hello(1))
  await flush()
  expect(post).toHaveBeenCalledTimes(2)
  store.stop()
})

it('does not re-send an edit a second time when the re-send fails too', async () => {
  const { store, health, post } = makeRestart()
  const { ApiError } = await import('./api')
  post.mockRejectedValue(new ApiError(0, 'down'))
  store.watch('d')
  store.start()
  FakeSocket.all[0]!.open()
  FakeSocket.all[0]!.say(hello(3))
  const done = store.edit('T1', { op: 'x' })
  const outcome = done.then(() => 'ok', (e: unknown) => e)
  await flush()
  FakeSocket.all[0]!.drop()
  await flush()
  health.up = true
  await vi.advanceTimersByTimeAsync(1000)
  FakeSocket.all[1]!.open()
  FakeSocket.all[1]!.say(hello(1))
  await flush()
  expect(await outcome).toBeInstanceOf(ApiError)
  expect(post).toHaveBeenCalledTimes(2)
  store.stop()
})

it('a Document closed on the server ends the watch, but one this client is leaving (closing itself) does not', () => {
  const { store } = make()
  store.watch('d')
  store.start()
  const s = FakeSocket.all[0]!
  s.open()
  s.say(hello())
  store.leaving('d')
  s.say({ type: 'closed', document: 'd' })
  expect(store.getState().ended).toBeNull() // the leave goes home itself once the close is answered
  store.watch('d')
  s.say(hello())
  s.say({ type: 'closed', document: 'd' }) // watching again clears the mark: a later close by someone else is news
  expect(store.getState().ended).toBe('closed')
  store.stop()
})

it('reads the model again when a tab still loading at the open reply is first numbered by the greeting', () => {
  const { store } = make()
  const loading = { ...hello(), read_only: false, holder: null, tabs: [{ ...tab(null), state: 'loading' as const }] }
  store.watch('d', loading)
  store.start()
  FakeSocket.all[0]!.open()
  const epoch = store.getState().epoch
  FakeSocket.all[0]!.say(hello(5)) // what was read meanwhile may predate it: nobody was told of the change
  expect(store.getState().epoch).toBeGreaterThan(epoch)
})
