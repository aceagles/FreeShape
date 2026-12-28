import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { LONG_PRESS_MS } from '../shell/longPress'
import { Shell } from '../shell/Shell'
import { holderOf, makeStore, stubFetch, tab } from '../test/fakes'
import { displayReply } from '../test/displayServer'
import type { Call } from '../test/fakes'
import { fixture } from '../test/fixtures'
import { toolIds, FEATURE_STRIP } from '../tools/defs'
import { FRONT, openedMessage } from './testFixture'
import { SKETCH_PLANE_KEY } from './plane'
import { sketchSite } from './start'

// Starting a sketch, editing one and leaving it (card I7.13): the Sketch tool in the feature strip, Edit on a sketch
// feature, Done and Cancel. The session itself is the server's; these check what the client sends and how the screen follows.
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
  // the plane the last new sketch was on is kept on the device: each test starts with none kept
  window.localStorage.clear()
})
afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
})

const typeRow = (type: string) => ({ type, label: type, standard: true, can_start: true })

async function shell(extra: (c: Call) => { status?: number; json?: unknown } | undefined = () => undefined) {
  const { bytes } = fixture('bracket')
  const calls = stubFetch((c) => {
    {
      const shown = displayReply(c, bytes, 'T1')
      if (shown) return shown
    }
    if (c.url.includes('/features/types')) return { json: { document: 'd', tab: 'T1', revision: 1, types: toolIds(FEATURE_STRIP).map(typeRow) } }
    return extra(c)
  })
  const { store, sock } = makeStore()
  store.watch('d')
  render(<Shell store={store} documentId="d" onLeave={() => {}} />)
  sock.say({ type: 'hello', client: 'abcdefgh', document: { id: 'd', name: 'Bracket' }, tabs: [tab('T1', 'studio', 'Part Studio 1')], read_only: false, holder: holderOf('x') })
  await screen.findByRole('list', { name: 'Features' })
  await waitFor(() => expect(window.__freeshapeViewport?.revision).toBe(fixture('bracket').outputs.revision))
  return { store, sock, calls }
}

const sketchTool = () => document.querySelector<HTMLElement>('[data-tool="sketch"]')!
const planeItem = (key: string) => ({ id: `plane|${key}`, kind: 'plane' as const, part: null, index: -1, name: null, key })
const opened = (sock: Awaited<ReturnType<typeof shell>>['sock'], extra: Record<string, unknown> = {}) => {
  sock.say({ ...openedMessage(), document: 'd', tab: 'T1', ...extra })
  return waitFor(() => expect(document.querySelector('[data-strip="sketch"]')).not.toBeNull())
}

it('with the Top plane selected, the Sketch tool opens a new sketch on that plane', async () => {
  const { store, sock } = await shell()
  act(() => window.__freeshape!.shell.selection.set([planeItem('Top')]))
  fireEvent.click(sketchTool())
  expect(sock.sent.at(-1)).toEqual({ type: 'sketch.open', document: 'd', tab: 'T1', plane: { kind: 'std', name: 'Top' } })
  // the selection went with it, and the sketch strip replaces the feature strip once the session answers
  await waitFor(() => expect(window.__freeshape!.shell.selection.getState().items).toEqual([]))
  await opened(sock, { plane: { kind: 'std', name: 'Top' } })
  expect(document.querySelector('[data-strip="feature"]')).toBeNull()
  store.stop()
})

const TOP_FRAME = { origin: [0, 0, 0], xdir: [1, 0, 0], ydir: [0, 1, 0], normal: [0, 0, 1] }
const std = (name: string) => ({ kind: 'std', name })
const planeRadio = (name: string) => screen.getByRole('radio', { name })
const checked = () => screen.getAllByRole('radio').filter((r) => r.getAttribute('aria-checked') === 'true').map((r) => r.textContent)

it('with nothing selected, the Sketch tool opens a sketch on Top straight away and asks nothing (FS-78)', async () => {
  const { store, sock } = await shell()
  fireEvent.click(sketchTool())
  await waitFor(() => expect(sock.sent.at(-1)).toEqual({ type: 'sketch.open', document: 'd', tab: 'T1', plane: std('Top') }))
  expect(screen.queryByRole('dialog')).toBeNull()
  await opened(sock, { plane: std('Top'), frame: TOP_FRAME })
  // the plane selector says which plane it is on, and offers the other two
  expect(screen.getByRole('radiogroup', { name: 'Sketch plane' })).toBeTruthy()
  expect(screen.getAllByRole('radio').map((r) => r.textContent)).toEqual(['Top', 'Front', 'Right'])
  expect(checked()).toEqual(['Top'])
  store.stop()
})

it('the plane selector moves the open sketch to another plane, and the view turns to face it (FS-78)', async () => {
  const { store, sock } = await shell()
  fireEvent.click(sketchTool())
  await opened(sock, { plane: std('Top'), frame: TOP_FRAME })
  await waitFor(() => expect(window.__freeshapeViewport?.sketch?.tilt).toBeLessThan(1e-6))
  const onTop = window.__freeshapeViewport!.camera.back
  // the plane it is on already: nothing to send
  const before = sock.sent.length
  fireEvent.click(planeRadio('Top'))
  expect(sock.sent.length).toBe(before)
  fireEvent.click(planeRadio('Front'))
  expect(sock.sent.at(-1)).toEqual({ type: 'sketch.plane', plane: std('Front') })
  // not pressed until the server says so
  expect(checked()).toEqual(['Top'])
  sock.say({ ...openedMessage(), type: 'sketch.state', document: 'd', tab: 'T1', plane: std('Front'), frame: FRONT })
  await waitFor(() => expect(checked()).toEqual(['Front']))
  await waitFor(() => expect(window.__freeshapeViewport!.camera.back).not.toEqual(onTop))
  expect(window.__freeshapeViewport?.sketch?.tilt).toBeLessThan(1e-6)
  // the sketch is still open with its strip, and what was drawn came with it
  expect(document.querySelector('[data-strip="sketch"]')).not.toBeNull()
  expect(window.__freeshapeViewport!.sketch!.screenOf('entity', 'e5')).not.toBeNull()
  store.stop()
})

it('the next new sketch starts on the plane the last one was moved to (FS-78)', async () => {
  const { store, sock } = await shell()
  fireEvent.click(sketchTool())
  await opened(sock, { plane: std('Top'), frame: TOP_FRAME })
  expect(window.localStorage.getItem(SKETCH_PLANE_KEY)).toBe('Top')
  fireEvent.click(planeRadio('Right'))
  sock.say({ ...openedMessage(), type: 'sketch.state', document: 'd', tab: 'T1', plane: std('Right') })
  await waitFor(() => expect(checked()).toEqual(['Right']))
  fireEvent.click(screen.getByTestId('sketch-cancel'))
  sock.say({ type: 'sketch.cancelled', document: 'd', tab: 'T1', feature: null })
  await waitFor(() => expect(document.querySelector('[data-strip="feature"]')).not.toBeNull())
  fireEvent.click(sketchTool())
  await waitFor(() => expect(sock.sent.at(-1)).toEqual({ type: 'sketch.open', document: 'd', tab: 'T1', plane: std('Right') }))
  store.stop()
})

it('a stored sketch opened for an edit does not change where new sketches start, and one on a face has no plane pressed', async () => {
  const { store, sock } = await shell()
  longPress(screen.getByRole('button', { name: /Bracket profile/ }))
  fireEvent.click(screen.getByRole('menuitem', { name: 'Edit' }))
  await opened(sock, { feature: 'F1', name: 'Bracket profile', plane: std('Front') })
  expect(checked()).toEqual(['Front'])
  expect(window.localStorage.getItem(SKETCH_PLANE_KEY)).toBeNull()
  sock.say({ ...openedMessage(), type: 'sketch.state', document: 'd', tab: 'T1', feature: 'F1', plane: { kind: 'face', face: { part: 'F2/1', kind: 'face', name: 'Face4' } } })
  await waitFor(() => expect(checked()).toEqual([]))
  store.stop()
})

it('Cancel after only a plane change asks before it drops it: the change is a step of the sketch (FS-78)', async () => {
  const { store, sock } = await shell()
  fireEvent.click(sketchTool())
  await opened(sock, { plane: std('Top'), frame: TOP_FRAME })
  fireEvent.click(planeRadio('Front'))
  // the server's answer to sketch.plane: the plane moved and there is a step to undo
  sock.say({ ...openedMessage(), type: 'sketch.state', document: 'd', tab: 'T1', plane: std('Front'), frame: FRONT, can_undo: true })
  await waitFor(() => expect(checked()).toEqual(['Front']))
  const before = sock.sent.length
  fireEvent.click(screen.getByTestId('sketch-cancel'))
  await screen.findByRole('dialog', { name: 'Discard this sketch?' })
  expect(sock.sent.length).toBe(before)
  // Undo takes the plane change back: the server answers with the whole state, on Top again
  fireEvent.click(screen.getByRole('button', { name: 'Keep sketching' }))
  fireEvent.click(screen.getByRole('button', { name: 'Undo' }))
  expect(sock.sent.at(-1)).toEqual({ type: 'sketch.undo' })
  sock.say({ ...openedMessage(), type: 'sketch.state', document: 'd', tab: 'T1', plane: std('Top'), frame: TOP_FRAME, can_undo: false, can_redo: true })
  await waitFor(() => expect(checked()).toEqual(['Top']))
  await waitFor(() => expect(window.__freeshapeViewport?.sketch?.tilt).toBeLessThan(1e-6))
  store.stop()
})

it('a plane change the server refuses is said in the sketch, and the plane stays (FS-78)', async () => {
  const { store, sock } = await shell()
  fireEvent.click(sketchTool())
  await opened(sock, { plane: std('Top'), frame: TOP_FRAME })
  fireEvent.click(planeRadio('Front'))
  sock.say({ type: 'error', id: null, for: 'sketch.plane', message: 'plane: this sketch uses edges of the model' })
  expect((await screen.findByTestId('sketch-error')).textContent).toContain('uses edges of the model')
  expect(checked()).toEqual(['Top'])
  store.stop()
})

it('with a face selected, the Sketch tool asks the refs route for its plane and opens the sketch on it', async () => {
  const face = { part: 'F2/1', kind: 'face', index: 4, want: ['plane'] }
  // the refs route's "plane" item for a planar face, as freeshape/picking.py makes it: already a whole plane reference
  const ref = { kind: 'face', face: { part: 'F2/1', kind: 'face', name: 'Face4', type: 0 }, origin: [6, 0, 27], xdir: [0, 1, 0] }
  const { store, sock, calls } = await shell((c) => (c.url.endsWith('/tabs/T1/refs') ? { json: { items: [{ ok: true, kind: 'plane', ref, name: 'Face4' }] } } : undefined))
  act(() => window.__freeshape!.shell.selection.set([{ id: 'face|F2/1|Face4', kind: 'face', part: 'F2/1', index: 3, name: 'Face4', key: null }]))
  fireEvent.click(sketchTool())
  // F12: the plane is that reference as it came, not wrapped in a second {kind: 'face', face: ...}
  await waitFor(() => expect(sock.sent.at(-1)).toEqual({ type: 'sketch.open', document: 'd', tab: 'T1', plane: ref }))
  expect(calls.find((c) => c.url.endsWith('/tabs/T1/refs'))?.body).toEqual({ picks: [face] })
  store.stop()
})

it('a sketch.open the server refuses is said on screen, not dropped (F12)', async () => {
  const { store, sock } = await shell()
  act(() => window.__freeshape!.shell.selection.set([planeItem('Top')]))
  fireEvent.click(sketchTool())
  expect(sock.sent.at(-1)).toMatchObject({ type: 'sketch.open' })
  sock.say({ type: 'error', id: null, for: 'sketch.open', message: "tab 'T1': plane: 'type'" })
  const box = await screen.findByRole('dialog', { name: 'Could not start the sketch' })
  expect(box.textContent).toContain("plane: 'type'")
  expect(document.querySelector('[data-strip="sketch"]')).toBeNull()
  store.stop()
})

it('a face that is not flat is refused with the server\'s reason and no sketch opens', async () => {
  const { store, sock } = await shell((c) =>
    c.url.endsWith('/tabs/T1/refs') ? { json: { items: [{ ok: false, code: 'not_flat', reason: 'That face is curved, so a sketch cannot lie on it.' }] } } : undefined,
  )
  act(() => window.__freeshape!.shell.selection.set([{ id: 'face|F2/1|Face4', kind: 'face', part: 'F2/1', index: 3, name: 'Face4', key: null }]))
  fireEvent.click(sketchTool())
  await screen.findByText('That face is curved, so a sketch cannot lie on it.')
  expect(sock.sent.filter((m) => m['type'] === 'sketch.open')).toEqual([])
  store.stop()
})

it('picks of a studio plane and of a face become the sketch\'s plane reference; anything else is not a place', () => {
  const item = (o: object) => ({ id: 'x', kind: 'face', part: null, index: -1, name: null, key: null, ...o }) as never
  expect(sketchSite([item({ kind: 'plane', key: 'Right' })])).toEqual({ plane: { kind: 'std', name: 'Right' } })
  expect(sketchSite([item({ kind: 'plane', key: 'F7' })])).toEqual({ plane: { kind: 'plane', fid: 'F7' } })
  expect(sketchSite([item({ kind: 'face', part: 'F2/1', index: 0 })])).toEqual({ face: { part: 'F2/1', kind: 'face', index: 1, want: ['plane'] } })
  expect(sketchSite([])).toBeNull()
  expect(sketchSite([item({ kind: 'edge', part: 'F2/1', index: 0 }), item({ kind: 'plane', key: 'Top' })])).toBeNull()
  expect(sketchSite([item({ kind: 'axis', key: 'A1' })])).toBeNull()
})

/** Hold a row for 500 ms and release (as a finger does); its menu opens. */
function longPress(el: HTMLElement) {
  vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
  const at = { pointerId: 1, pointerType: 'touch', button: 0, clientX: 10, clientY: 10 }
  fireEvent.pointerDown(el, at)
  act(() => {
    vi.advanceTimersByTime(LONG_PRESS_MS)
  })
  fireEvent.pointerUp(el, at)
  fireEvent.click(el)
  vi.useRealTimers()
}

it('Edit on a sketch feature opens that sketch with its feature id', async () => {
  const { store, sock } = await shell()
  longPress(screen.getByRole('button', { name: /Bracket profile/ }))
  fireEvent.click(screen.getByRole('menuitem', { name: 'Edit' }))
  expect(sock.sent.at(-1)).toEqual({ type: 'sketch.open', document: 'd', tab: 'T1', feature: 'F1' })
  await opened(sock, { feature: 'F1', name: 'Bracket profile' })
  store.stop()
})

it('Done sends sketch.commit and leaves sketch mode for the Part Studio', async () => {
  const { store, sock } = await shell()
  fireEvent.click(sketchTool())
  await opened(sock)
  fireEvent.click(screen.getByTestId('sketch-done'))
  expect(sock.sent.at(-1)).toEqual({ type: 'sketch.commit' })
  sock.say({ type: 'sketch.committed', document: 'd', tab: 'T1', feature: 'F9', rebuilt: [], revision: 2 })
  await waitFor(() => expect(document.querySelector('[data-strip="feature"]')).not.toBeNull())
  expect(document.querySelector('[data-strip="sketch"]')).toBeNull()
  expect(window.__freeshapeViewport?.sketch).toBeNull()
  store.stop()
})

it('Cancel on a sketch with changes asks first; Keep sketching stays, Discard sends sketch.cancel', async () => {
  const { store, sock } = await shell()
  fireEvent.click(sketchTool())
  await opened(sock)
  // nothing drawn yet: Cancel goes straight through
  fireEvent.click(screen.getByTestId('sketch-cancel'))
  expect(sock.sent.at(-1)).toEqual({ type: 'sketch.cancel' })
  sock.say({ type: 'sketch.cancelled', document: 'd', tab: 'T1', feature: null })
  await waitFor(() => expect(document.querySelector('[data-strip="feature"]')).not.toBeNull())

  fireEvent.click(sketchTool())
  await opened(sock)
  // a step was made: the session has something to undo
  sock.say({ ...openedMessage(), type: 'sketch.changed', document: 'd', tab: 'T1', can_undo: true })
  await waitFor(() => expect(window.__freeshapeViewport?.sketch).not.toBeNull())
  const before = sock.sent.length
  fireEvent.click(screen.getByTestId('sketch-cancel'))
  await screen.findByRole('dialog', { name: 'Discard this sketch?' })
  expect(sock.sent.length).toBe(before)
  fireEvent.click(screen.getByRole('button', { name: 'Keep sketching' }))
  expect(screen.queryByRole('dialog', { name: 'Discard this sketch?' })).toBeNull()
  expect(document.querySelector('[data-strip="sketch"]')).not.toBeNull()
  fireEvent.click(screen.getByTestId('sketch-cancel'))
  fireEvent.click(await screen.findByRole('button', { name: 'Discard' }))
  expect(sock.sent.at(-1)).toEqual({ type: 'sketch.cancel' })
  sock.say({ type: 'sketch.cancelled', document: 'd', tab: 'T1', feature: null })
  await waitFor(() => expect(document.querySelector('[data-strip="feature"]')).not.toBeNull())
  store.stop()
})

it('after Done or Cancel the view is as it was before the sketch opened, not square to the sketch plane and fitted to it', async () => {
  const { store, sock } = await shell()
  const before = window.__freeshapeViewport!.camera
  for (const end of ['done', 'cancel'] as const) {
    fireEvent.click(sketchTool())
    await opened(sock)
    await waitFor(() => expect(window.__freeshapeViewport?.sketch?.tilt).toBeLessThan(1e-6))
    expect(window.__freeshapeViewport!.camera.back).not.toEqual(before.back)
    if (end === 'done') {
      fireEvent.click(screen.getByTestId('sketch-done'))
      sock.say({ type: 'sketch.committed', document: 'd', tab: 'T1', feature: 'F9', rebuilt: [], revision: 2 })
    } else {
      fireEvent.click(screen.getByTestId('sketch-cancel'))
      sock.say({ type: 'sketch.cancelled', document: 'd', tab: 'T1', feature: null })
    }
    await waitFor(() => expect(document.querySelector('[data-strip="feature"]')).not.toBeNull())
    const now = window.__freeshapeViewport!.camera
    expect(now.back).toEqual(before.back)
    expect(now.target).toEqual(before.target)
    expect(now.scale).toBe(before.scale)
  }
  store.stop()
})
