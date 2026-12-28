import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { act, cleanup, render, screen, waitFor } from '@testing-library/react'
import { useEffect, useRef } from 'react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { makeStore } from '../test/fakes'
import { PlacedParts } from '../viewport/placedParts'
import { decodeDisplay } from '../wire'
import type { StudioDisplay } from '../wire'
import { PartsLoading } from './PartsLoading'
import { fetchDisplay, noteDrawn, PartsFeed, partsCountText, resetLoadTimings, useStudioOutputs } from './studioOutputs'
import type { StudioLoad, StudioLoadOptions } from './studioOutputs'

// the real requests and decoders (setup.ts stands full outputs in for the manifest for the shell's other tests)

// The golden display of tests/fixtures/repeated_parts.py (I2.1): 8 parts, 2 shapes of 4 copies, one mesh key per shape.
// vitest runs from web/ (the jsdom environment's own URL class cannot make file URLs)
const dir = resolve(process.cwd(), 'src/wire/fixtures')
const read = (name: string): Uint8Array => new Uint8Array(readFileSync(resolve(dir, name)))
const DISPLAY = read('studio.display.fsw')
const studio = (): StudioDisplay => decodeDisplay(DISPLAY) as StudioDisplay
const KEYS = [...new Set(studio().parts.map((p) => p.mesh))]

beforeEach(() => {
  delete window.__fsLoadTimings
})
afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
})

/** A mesh request the test answers when it chooses. */
interface MeshCall {
  key: string
  resolve: () => void
}

/**
 * A fake server: GET .../display answers the manifest with ETag "v1" (304 to If-None-Match "v1" when `unchanged`), and
 * each GET .../meshes/<key> waits until the test resolves it (or answers at once with `instant`).
 */
function server(opts: { instant?: boolean; unchanged?: boolean } = {}) {
  const meshes: MeshCall[] = []
  const displays: { etag: string | null }[] = []
  vi.stubGlobal('fetch', async (url: string, init?: RequestInit) => {
    const headers = (init?.headers ?? {}) as Record<string, string>
    if (url.endsWith('/display')) {
      const etag = headers['If-None-Match'] ?? null
      displays.push({ etag })
      if (opts.unchanged && etag === '"v1"') return new Response(null, { status: 304 })
      return new Response(DISPLAY.slice(), { status: 200, headers: { ETag: '"v1"' } })
    }
    const m = /\/meshes\/([^/]+)$/.exec(url)
    if (m) {
      const key = decodeURIComponent(m[1]!)
      const bytes = read(`${KEYS.includes(key) ? key : KEYS[1]}.fsm1`)
      if (opts.instant) return new Response(bytes.slice())
      return new Promise<Response>((done) => meshes.push({ key, resolve: () => done(new Response(bytes.slice())) }))
    }
    return new Response('', { status: 404 })
  })
  return { meshes, displays }
}

/**
 * The hook, and the viewport's half of the work as the controller does it (controller.ts syncParts): each manifest and
 * each mesh that arrives brings a PlacedParts layer to the manifest. `drawn` records the parts drawn after each step.
 */
function Harness({ store, outRef, layer, options }: { store: ReturnType<typeof makeStore>['store']; outRef: { current: StudioLoad | null }; layer: PlacedParts; options?: StudioLoadOptions }) {
  const load = useStudioOutputs(store, 'T1', options)
  useEffect(() => {
    outRef.current = load
  })
  const shown = useRef<StudioDisplay | null>(null)
  useEffect(() => {
    shown.current = load.outputs
    if (load.outputs) layer.sync(load.outputs.parts, load.meshes)
  }, [load.outputs, load.meshes, layer])
  useEffect(() => load.meshes.subscribe(() => shown.current && layer.sync(shown.current.parts, load.meshes)), [load.meshes, layer])
  return <PartsLoading feed={load.meshes} />
}

/** A watched Document whose tab T1 the socket says is at `revision` (the fixture's manifest is revision 1). */
function open(revision = 1) {
  const { store, sock } = makeStore()
  store.watch('d')
  sock.say({ type: 'hello', client: 'abcdefgh', document: { id: 'd', name: 'R' }, tabs: [{ id: 'T1', kind: 'studio', name: 'R', state: 'ok', error: null, dirty: false, revision }], read_only: false, holder: null })
  return { store, sock }
}

it('publishes the manifest before any mesh arrives, then draws the parts as their meshes resolve: 0, 4, 8', async () => {
  const fake = server()
  const { store } = open()
  const out: { current: StudioLoad | null } = { current: null }
  const layer = new PlacedParts()
  render(<Harness store={store} outRef={out} layer={layer} />)
  // the manifest is here (feature panel, parts list) while every mesh request is still open
  await waitFor(() => expect(fake.meshes.length).toBe(2))
  expect(out.current!.outputs?.parts).toHaveLength(8)
  expect(layer.stats.parts).toBe(0)
  expect(screen.getByTestId('parts-count').textContent).toBe('0 of 8 parts')
  // largest first: the request for the key with the most triangles goes first
  const tris = new Map(studio().parts.map((p) => [p.mesh, p.tris]))
  expect(tris.get(fake.meshes[0]!.key)!).toBeGreaterThanOrEqual(tris.get(fake.meshes[1]!.key)!)

  const drawn = [layer.stats.parts]
  await act(async () => fake.meshes[0]!.resolve())
  await waitFor(() => expect(layer.stats.parts).toBe(4))
  drawn.push(layer.stats.parts)
  expect(screen.getByTestId('parts-count').textContent).toBe('4 of 8 parts')

  await act(async () => fake.meshes[1]!.resolve())
  await waitFor(() => expect(layer.stats.parts).toBe(8))
  drawn.push(layer.stats.parts)
  expect(drawn).toEqual([0, 4, 8])
  // done: the count goes away
  expect(screen.queryByTestId('parts-loading')).toBeNull()
  const t = window.__fsLoadTimings!
  expect(t.parts).toBe(8)
  expect(t.firstPart).not.toBeNull()
  expect(t.lastPart!).toBeGreaterThanOrEqual(t.firstPart!)
})

it('after an edit that changes one of the two shapes, fetches one mesh and never removes the other shape\'s parts', async () => {
  server({ instant: true })
  const v1 = studio()
  const shapeA = v1.parts[0]!.mesh
  // the edit: shape B's four parts get new geometry (a new hash and mesh key); shape A's are as they were
  const v2: StudioDisplay = { ...v1, revision: v1.revision + 1, parts: v1.parts.map((p) => (p.mesh === shapeA ? p : { ...p, hash: `${p.hash}-2`, mesh: 'edited-key' })) }
  let answer: StudioDisplay = v1
  const fetchSpy = vi.fn<typeof fetchDisplay>(async () => ({ display: answer, etag: `"${answer.revision}"` }))
  const { store, sock } = open()
  const out: { current: StudioLoad | null } = { current: null }
  const layer = new PlacedParts()
  render(<Harness store={store} outRef={out} layer={layer} options={{ fetchDisplay: fetchSpy }} />)
  await waitFor(() => expect(layer.stats.parts).toBe(8))
  const calls: string[] = []
  vi.stubGlobal('fetch', async (url: string) => {
    calls.push(url)
    return new Response(read(`${KEYS.find((k) => k !== shapeA)}.fsm1`).slice())
  })
  const aIds = new Set(v1.parts.filter((p) => p.mesh === shapeA).map((p) => p.id))
  const aObjects = v1.parts.filter((p) => aIds.has(p.id)).map((p) => layer.objectOf(p.id))
  const removed: string[] = []
  const remove = layer.root.remove.bind(layer.root)
  vi.spyOn(layer.root, 'remove').mockImplementation((...objects) => {
    for (const o of objects) removed.push(String(o.userData['partId'] ?? o.name))
    return remove(...objects)
  })

  answer = v2
  act(() => sock.say({ type: 'changed', client: 'x', rebuilt: ['T1'], revisions: { T1: v2.revision } }))
  await waitFor(() => expect(out.current!.outputs?.revision).toBe(v2.revision))
  await waitFor(() => expect(layer.complete(v2.parts)).toBe(true))
  // exactly one mesh request: the edited key; the held key is not asked for again
  expect(calls).toHaveLength(1)
  expect(calls[0]).toMatch(/\/meshes\/edited-key$/)
  // the parts of shape A were never taken off the scene, and are the same objects as before
  expect(removed.filter((id) => aIds.has(id))).toEqual([])
  expect(v1.parts.filter((p) => aIds.has(p.id)).map((p) => layer.objectOf(p.id))).toEqual(aObjects)
  // the reload sent the ETag of the manifest held
  expect(fetchSpy.mock.calls[1]![2]).toBe(`"${v1.revision}"`)
  expect(layer.stats.parts).toBe(8)
})

it('a 304 to a revision rise makes no mesh request and changes nothing on screen', async () => {
  const fake = server({ instant: true, unchanged: true })
  // a rise to the revision of the manifest held (as a reconnect or a stale socket can announce): the server says 304
  const { store, sock } = open(0)
  const out: { current: StudioLoad | null } = { current: null }
  const layer = new PlacedParts()
  render(<Harness store={store} outRef={out} layer={layer} />)
  await waitFor(() => expect(layer.stats.parts).toBe(8))
  const before = out.current!.outputs
  const meshRequests = vi.fn()
  const real = globalThis.fetch
  vi.stubGlobal('fetch', async (url: string, init?: RequestInit) => {
    if (url.includes('/meshes/')) meshRequests(url)
    return real(url, init)
  })
  const sync = vi.spyOn(layer, 'addPart')
  const removeSpy = vi.spyOn(layer.root, 'remove')
  act(() => sock.say({ type: 'changed', client: 'x', rebuilt: ['T1'], revisions: { T1: 1 } }))
  await waitFor(() => expect(fake.displays).toHaveLength(2))
  expect(fake.displays[1]!.etag).toBe('"v1"')
  // let the 304 land
  await act(async () => new Promise((r) => setTimeout(r, 20)))
  expect(out.current!.outputs).toBe(before)
  expect(meshRequests).not.toHaveBeenCalled()
  expect(sync).not.toHaveBeenCalled()
  expect(removeSpy).not.toHaveBeenCalled()
  expect(out.current!.error).toBeNull()
})

it('a slower, older manifest never replaces a newer one', async () => {
  server({ instant: true })
  const v1 = studio()
  const v2: StudioDisplay = { ...v1, revision: v1.revision + 1 }
  const gates: ((d: StudioDisplay) => void)[] = []
  const fetchDisplayStub = vi.fn((): Promise<{ display: StudioDisplay; etag: string | null }> => new Promise((done) => gates.push((display) => done({ display, etag: null }))))
  const { store, sock } = open()
  const out: { current: StudioLoad | null } = { current: null }
  render(<Harness store={store} outRef={out} layer={new PlacedParts()} options={{ fetchDisplay: fetchDisplayStub }} />)
  await waitFor(() => expect(gates).toHaveLength(1))
  act(() => sock.say({ type: 'changed', client: 'x', rebuilt: ['T1'], revisions: { T1: 5 } }))
  await waitFor(() => expect(gates).toHaveLength(2))
  await act(async () => gates[1]!(v2))
  await act(async () => gates[0]!(v1))
  expect(out.current!.outputs?.revision).toBe(v2.revision)
})

it('a mesh that fails its retries is said with Retry, which asks for it again', async () => {
  let fail = true
  vi.stubGlobal('fetch', async (url: string) => {
    if (url.endsWith('/display')) return new Response(DISPLAY.slice(), { headers: { ETag: '"v1"' } })
    const key = decodeURIComponent(/\/meshes\/([^/]+)$/.exec(url)![1]!)
    if (fail && key === KEYS[1]) return new Response('', { status: 500 })
    return new Response(read(`${key}.fsm1`).slice())
  })
  const { store } = open()
  const out: { current: StudioLoad | null } = { current: null }
  const layer = new PlacedParts()
  render(<Harness store={store} outRef={out} layer={layer} options={{ meshes: { backoffMs: [] } }} />)
  await waitFor(() => expect(screen.getByRole('alert').textContent).toContain('4 parts did not load.'))
  expect(layer.stats.parts).toBe(4)
  fail = false
  act(() => screen.getByRole('button', { name: 'Retry the parts' }).click())
  await waitFor(() => expect(layer.stats.parts).toBe(8))
  expect(screen.queryByTestId('parts-loading')).toBeNull()
})

it('fetchDisplay sends If-None-Match and reads a 304 as null', async () => {
  const fake = server({ unchanged: true })
  const first = await fetchDisplay('d', 'T1', null)
  expect(first?.etag).toBe('"v1"')
  expect(first?.display.kind).toBe('studio')
  expect(await fetchDisplay('d', 'T1', '"v1"')).toBeNull()
  expect(fake.displays.map((d) => d.etag)).toEqual([null, '"v1"'])
})

it('writes the count as "412 of 1,223 parts"', () => {
  expect(partsCountText({ loaded: 412, total: 1223 })).toBe('412 of 1,223 parts')
})

it('keeps the first time and moves the last as parts are drawn in steps', () => {
  resetLoadTimings()
  noteDrawn(3)
  const first = window.__fsLoadTimings!.firstPart
  act(() => noteDrawn(10))
  expect(window.__fsLoadTimings!.parts).toBe(10)
  expect(window.__fsLoadTimings!.firstPart).toBe(first)
  noteDrawn(0)
  expect(window.__fsLoadTimings!.parts).toBe(10)
})

it('tells its listeners of the first mesh at once, then once for the meshes that arrive together (I2.8)', async () => {
  // each mesh arriving used to mean a pass over every part and a count line drawn; meshes that come in one burst now
  // share one, after the first, which is drawn as soon as it is here. The mesh listeners hear before the count.
  const parts = studio().parts.map((p, i) => ({ ...p, mesh: `k${i}` }))
  const keys = parts.map((p) => p.mesh)
  const feed = new PartsFeed({ fetchBytes: (_doc, key) => Promise.resolve(read(`${KEYS[Number(key.slice(1)) % 2]}.fsm1`).slice().buffer) })
  const told: string[] = []
  feed.subscribe(() => told.push(`meshes ${keys.filter((k) => feed.get(k) !== undefined).length}`))
  feed.subscribeProgress(() => told.push(`count ${feed.getProgress().loaded}`))
  resetLoadTimings()
  feed.load('d', parts)
  expect(told).toEqual([])
  await waitFor(() => expect(feed.getProgress().loaded).toBe(8))
  expect(told).toEqual(['meshes 1', 'count 1', 'meshes 8', 'count 8'])
  expect(window.__fsLoadTimings!.parts).toBe(8)
})

it('after a server restart: meshes that failed are asked for again when the reconnect\'s refetch answers 304', async () => {
  // the page held manifest "v1"; the server went down and came back, and until it has built the tab's display again
  // every mesh key is unknown to it (404). The reconnect refetches the manifest: the same one, so a 304.
  let served = false
  const asked: string[] = []
  const fetchBytes = vi.fn(async (_doc: string, key: string) => {
    asked.push(key)
    if (!served) throw Object.assign(new Error('not found'), { status: 404 })
    return read(`${key}.fsm1`).buffer.slice(0) as ArrayBuffer
  })
  const fake = server({ unchanged: true })
  const { store } = open()
  const out: { current: StudioLoad | null } = { current: null }
  const layer = new PlacedParts()
  render(<Harness store={store} outRef={out} layer={layer} options={{ meshes: { fetchBytes, backoffMs: [] } }} />)
  await waitFor(() => expect(KEYS.every((k) => out.current!.meshes.failed(k))).toBe(true))
  expect(layer.stats.parts).toBe(0)
  expect(out.current!.meshes.getProgress().failed).toBe(8)

  served = true                                                       // the new server has built the display
  act(() => store.reload())                                           // what the reconnect does (epoch + 1)
  await waitFor(() => expect(fake.displays).toHaveLength(2))
  expect(fake.displays[1]!.etag).toBe('"v1"')
  await waitFor(() => expect(layer.stats.parts).toBe(8))
  expect(KEYS.some((k) => out.current!.meshes.failed(k))).toBe(false)
  expect(asked).toHaveLength(4)                                       // each key twice: the failure and the retry
})

it('a key the server still does not know after the 304 ends failed, and is not asked for in a loop', async () => {
  const asked: string[] = []
  const fetchBytes = vi.fn(async (_doc: string, key: string) => {
    asked.push(key)
    throw Object.assign(new Error('not found'), { status: 404 })
  })
  const fake = server({ unchanged: true })
  const { store } = open()
  const out: { current: StudioLoad | null } = { current: null }
  const layer = new PlacedParts()
  render(<Harness store={store} outRef={out} layer={layer} options={{ meshes: { fetchBytes, backoffMs: [] } }} />)
  await waitFor(() => expect(KEYS.every((k) => out.current!.meshes.failed(k))).toBe(true))
  act(() => store.reload())
  await waitFor(() => expect(fake.displays).toHaveLength(2))
  await waitFor(() => expect(asked).toHaveLength(4))
  await act(async () => new Promise((r) => setTimeout(r, 50)))
  expect(asked).toHaveLength(4)
  expect(KEYS.every((k) => out.current!.meshes.failed(k))).toBe(true)
  expect(out.current!.meshes.getProgress().failed).toBe(8)
})

it('PartsFeed.retryFailed asks again only when a key has failed', async () => {
  const fetchBytes = vi.fn(async () => new ArrayBuffer(0))
  const feed = new PartsFeed({ fetchBytes, backoffMs: [] })
  feed.retryFailed()                                                   // nothing loaded: nothing to do
  expect(fetchBytes).not.toHaveBeenCalled()
})
