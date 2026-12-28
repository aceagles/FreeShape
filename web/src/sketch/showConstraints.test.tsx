import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { Shell } from '../shell/Shell'
import { MODE_KEY } from '../shell/mode'
import { viewMenu } from '../shell/menus'
import { holderOf, makeStore, stubFetch, tab } from '../test/fakes'
import { displayReply } from '../test/displayServer'
import { fixture } from '../test/fixtures'
import { drawSketch } from './draw'
import { layoutSketch } from './layout'
import { pickSketch } from './pick'
import { SHOW_CONSTRAINTS_KEY, SketchStore, statusText } from './store'
import type { SketchTransport } from './store'
import { sketchMarkup } from './svg'
import { openedMessage, rectAndCircle, statusOf } from './testFixture'

// Show constraints (card F41): the desktop sketch dialog's checkbox. Off, the constraint glyphs are neither drawn nor picked;
// the dimensions stay. The choice is this client's, kept on the device, and never sent to the server.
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

beforeEach(() => vi.stubGlobal('ResizeObserver', class { observe() {} disconnect() {} }))
afterEach(() => {
  cleanup()
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
  window.localStorage.clear()
})

const toView = (uv: readonly [number, number]) => ({ x: 100 + uv[0] * 4, y: 400 - uv[1] * 4 })

describe('the layout without constraint glyphs', () => {
  const data = rectAndCircle()
  const d = drawSketch(data, statusOf(data))
  const shown = layoutSketch(d, toView)
  const hidden = layoutSketch(d, toView, { glyphs: false })
  const dom = (markup: string) => {
    const host = document.createElement('div')
    host.innerHTML = markup
    return host
  }

  it('draws no constraint glyph and every dimension, where the default draws both', () => {
    const on = dom(sketchMarkup(shown, { selected: [], aimed: null }, 800, 600))
    expect(on.querySelectorAll('g[data-kind="constraint"]')).toHaveLength(2)
    const off = dom(sketchMarkup(hidden, { selected: [], aimed: null }, 800, 600))
    expect(off.querySelectorAll('g[data-kind="constraint"]')).toHaveLength(0)
    expect([...off.querySelectorAll('g[data-kind="dimension"] text')].map((t) => t.textContent)).toEqual(['60 mm'])
    // the geometry and the dimension lie where they did
    expect(hidden.dims).toEqual(shown.dims)
    expect(hidden.strokes).toEqual(shown.strokes)
    expect(hidden.points).toEqual(shown.points)
  })

  it('a tap where a glyph was reaches the line under it, and the dimension label is still picked', () => {
    const g = shown.glyphs.find((x) => x.id === 'k1')!
    expect(pickSketch(shown, g.x, g.y)).toEqual({ kind: 'constraint', id: 'k1' })
    expect(pickSketch(hidden, g.x, g.y)).toEqual({ kind: 'entity', id: 'e1' })
    for (const pointer of ['pen', 'touch', 'mouse'] as const) for (const q of shown.glyphs) expect(pickSketch(hidden, q.x, q.y, pointer)?.kind).not.toBe('constraint')
    const l = hidden.dims[0]!.label
    expect(pickSketch(hidden, l.x + l.w / 2, l.y + l.h / 2)).toEqual({ kind: 'dimension', id: 'k3' })
  })
})

describe('the store', () => {
  function rig() {
    const sent: Record<string, unknown>[] = []
    let say: (m: Record<string, unknown>) => void = () => {}
    const transport: SketchTransport = { send: (m) => (sent.push(m), true), onSketch: (l) => ((say = l), () => {}), onHello: () => () => {} }
    const store = new SketchStore(transport)
    return { store, sent, say: (m: Record<string, unknown>) => say(m) }
  }

  it('shows constraints unless told otherwise, and hiding them sends nothing to the server', () => {
    const r = rig()
    expect(r.store.getState().showConstraints).toBe(true)
    r.say(openedMessage())
    r.store.setShowConstraints(false)
    expect(r.store.getState().showConstraints).toBe(false)
    expect(r.sent).toEqual([])
    // the chip's count of free items reads the solve, not the glyphs
    expect(statusText(r.store.getState().view!).text).toBe('6 items free')
  })

  it('hiding drops a selected and an aimed constraint and keeps the rest of the selection', () => {
    const r = rig()
    r.say(openedMessage())
    r.store.setSelection([{ kind: 'entity', id: 'e1' }, { kind: 'constraint', id: 'k1' }, { kind: 'dimension', id: 'k3' }])
    r.store.aim({ kind: 'constraint', id: 'k2' })
    r.store.setShowConstraints(false)
    expect(r.store.getState().selected).toEqual([{ kind: 'entity', id: 'e1' }, { kind: 'dimension', id: 'k3' }])
    expect(r.store.getState().aimed).toBeNull()
    // showing them again selects nothing by itself
    r.store.setShowConstraints(true)
    expect(r.store.getState().selected).toEqual([{ kind: 'entity', id: 'e1' }, { kind: 'dimension', id: 'k3' }])
  })

  it('an aimed point is left alone', () => {
    const r = rig()
    r.say(openedMessage())
    r.store.aim({ kind: 'point', id: 'p1' })
    r.store.setShowConstraints(false)
    expect(r.store.getState().aimed).toEqual({ kind: 'point', id: 'p1' })
  })

  it('the choice outlives the sketch: Done, Cancel and the next sketch keep it', () => {
    const r = rig()
    r.say(openedMessage())
    r.store.setShowConstraints(false)
    r.say({ type: 'sketch.committed', document: 'd1', tab: 't1', feature: 'F9', revision: 4 })
    expect(r.store.getState().open).toBe(false)
    expect(r.store.getState().showConstraints).toBe(false)
    r.say(openedMessage())
    expect(r.store.getState().showConstraints).toBe(false)
    r.say({ type: 'sketch.cancelled', document: 'd1', tab: 't1', feature: null })
    expect(r.store.getState().showConstraints).toBe(false)
  })

  it('is remembered on the device: a new store starts as the last one was left', () => {
    rig().store.setShowConstraints(false)
    expect(window.localStorage.getItem(SHOW_CONSTRAINTS_KEY)).toBe('0')
    expect(rig().store.getState().showConstraints).toBe(false)
    rig().store.setShowConstraints(true)
    expect(rig().store.getState().showConstraints).toBe(true)
  })

  it('a storage that throws is ignored: constraints show at the start and the toggle still works', () => {
    vi.spyOn(Storage.prototype, 'getItem').mockImplementation(() => {
      throw new Error('blocked')
    })
    vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => {
      throw new Error('blocked')
    })
    const r = rig()
    expect(r.store.getState().showConstraints).toBe(true)
    r.store.setShowConstraints(false)
    expect(r.store.getState().showConstraints).toBe(false)
  })
})

describe('in the shell', () => {
  async function mountSketch(mode: 'tablet' | 'desktop') {
    window.localStorage.setItem(MODE_KEY, mode)
    const { bytes } = fixture('bracket')
    stubFetch((c) => {
      {
        const shown = displayReply(c, bytes, 'T1')
        if (shown) return shown
      }
      if (c.url.includes('/features/types')) return { json: { document: 'd', tab: 'T1', revision: 1, types: [] } }
      return undefined
    })
    const { store, sock } = makeStore()
    store.watch('d')
    render(<Shell store={store} documentId="d" onLeave={() => {}} />)
    sock.say({ type: 'hello', client: 'abcdefgh', document: { id: 'd', name: 'Bracket' }, tabs: [tab('T1', 'studio', 'Part Studio 1')], read_only: false, holder: holderOf('x') })
    await screen.findByRole('list', { name: 'Features' })
    await waitFor(() => expect(window.__freeshapeViewport?.revision).toBe(fixture('bracket').outputs.revision))
    act(() => window.__freeshape!.openSketch({ plane: { kind: 'std', name: 'Front' } }))
    sock.say({ ...openedMessage(), document: 'd', tab: 'T1' })
    await waitFor(() => expect(document.querySelector('[data-strip="sketch"]')).not.toBeNull())
    await waitFor(() => expect(glyphs()).toBe(2))
    return { store, sock }
  }
  const glyphs = () => document.querySelectorAll('.sketch-layer g[data-kind="constraint"]').length
  const labels = () => [...document.querySelectorAll('.sketch-layer g[data-kind="dimension"] text')].map((t) => t.textContent)
  const sketchSent = (sock: { sent: unknown[] }) => sock.sent.filter((m) => (m as { type?: string }).type?.startsWith('sketch.')).map((m) => (m as { type: string }).type)

  it('Tablet mode: the Constraints button under the view cube hides the glyphs and shows them again; the dimension stays', async () => {
    const { store, sock } = await mountSketch('tablet')
    const button = screen.getByTestId('show-constraints')
    expect(button.getAttribute('aria-pressed')).toBe('true')
    expect(button.textContent).toBe('Constraints')
    // its own slot over the view: the chip row is as it was
    expect(button.closest('[data-testid="chip-slot"]')).toBeNull()
    expect(button.closest('[data-testid="shell-viewport"]')).not.toBeNull()
    const before = sketchSent(sock)
    fireEvent.click(button)
    await waitFor(() => expect(glyphs()).toBe(0))
    expect(button.getAttribute('aria-pressed')).toBe('false')
    expect(labels()).toEqual(['60 mm'])
    expect(screen.getByTestId('sketch-status').textContent).toContain('6 items free')
    // the view's own report picks no glyph either
    expect(window.__freeshapeViewport?.sketch?.screenOf('constraint', 'k1')).toBeNull()
    fireEvent.click(button)
    await waitFor(() => expect(glyphs()).toBe(2))
    expect(labels()).toEqual(['60 mm'])
    // a view option: the server heard nothing of it
    expect(sketchSent(sock)).toEqual(before)
    store.stop()
  })

  it('Tablet mode: a sketch opened with the choice stored off draws no glyph', async () => {
    window.localStorage.setItem(SHOW_CONSTRAINTS_KEY, '0')
    window.localStorage.setItem(MODE_KEY, 'tablet')
    const { bytes } = fixture('bracket')
    stubFetch((c) => (displayReply(c, bytes, 'T1') ?? (c.url.includes('/features/types') ? { json: { document: 'd', tab: 'T1', revision: 1, types: [] } } : undefined)))
    const { store, sock } = makeStore()
    store.watch('d')
    render(<Shell store={store} documentId="d" onLeave={() => {}} />)
    sock.say({ type: 'hello', client: 'abcdefgh', document: { id: 'd', name: 'Bracket' }, tabs: [tab('T1', 'studio', 'Part Studio 1')], read_only: false, holder: holderOf('x') })
    await screen.findByRole('list', { name: 'Features' })
    await waitFor(() => expect(window.__freeshapeViewport?.revision).toBe(fixture('bracket').outputs.revision))
    act(() => window.__freeshape!.openSketch({ plane: { kind: 'std', name: 'Front' } }))
    sock.say({ ...openedMessage(), document: 'd', tab: 'T1' })
    await waitFor(() => expect(labels()).toEqual(['60 mm']))
    expect(glyphs()).toBe(0)
    expect(screen.getByTestId('show-constraints').getAttribute('aria-pressed')).toBe('false')
    store.stop()
  })

  it('Desktop mode: View > Show constraints is ticked, and choosing it hides the glyphs; the button follows', async () => {
    const { store } = await mountSketch('desktop')
    fireEvent.click(screen.getByRole('button', { name: 'View' }))
    const item = screen.getByRole('menuitemcheckbox', { name: /Show constraints/ }) as HTMLButtonElement
    expect(item.getAttribute('aria-checked')).toBe('true')
    expect(item.disabled).toBe(false)
    fireEvent.click(item)
    await waitFor(() => expect(glyphs()).toBe(0))
    expect(labels()).toEqual(['60 mm'])
    expect(screen.getByTestId('show-constraints').getAttribute('aria-pressed')).toBe('false')
    if (screen.queryByRole('menuitemcheckbox', { name: /Show constraints/ }) === null) fireEvent.click(screen.getByRole('button', { name: 'View' }))
    expect(screen.getByRole('menuitemcheckbox', { name: /Show constraints/ }).getAttribute('aria-checked')).toBe('false')
    fireEvent.click(screen.getByRole('menuitemcheckbox', { name: /Show constraints/ }))
    await waitFor(() => expect(glyphs()).toBe(2))
    store.stop()
  })

  it('the View item is off with no sketch open and has no key, as the desktop checkbox has none', () => {
    const item = viewMenu.find((e) => e.kind !== 'separator' && e.command === 'view.constraints')
    expect(item).toBeDefined()
    if (item === undefined || item.kind === 'separator') return
    expect(item.chord).toBeUndefined()
    expect(item.enabled?.({ readOnly: false, tabKind: 'studio', sketchOpen: false })).toBe(false)
    expect(item.enabled?.({ readOnly: false, tabKind: 'studio', sketchOpen: true })).toBe(true)
  })
})
