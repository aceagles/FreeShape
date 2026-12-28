import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { MODE_KEY } from '../shell/mode'
import { Shell } from '../shell/Shell'
import { holderOf, makeStore, tab } from '../test/fakes'
import { displayResponse } from '../test/displayServer'
import { viewOnScreen } from '../viewport/viewCommands'
import type { AssemblyController } from './controller'

// FS-78: a Drag handle pressed again before the server has answered the drag before it. The whole Shell with the real
// AssemblyController, gizmo, drag sender and store.edit; only the renderer and fetch are stand-ins, and every answer to an
// edit waits until the test lets it go, as a slow link holds it.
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
  window.localStorage.clear()
  vi.stubGlobal('ResizeObserver', class { observe() {} disconnect() {} })
})
afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
  window.localStorage.clear()
})

const fixture = (name: string): ArrayBuffer => {
  const b = readFileSync(resolve(process.cwd(), 'fixtures', name))
  return b.buffer.slice(b.byteOffset, b.byteOffset + b.byteLength) as ArrayBuffer
}
const TABS = [tab('T1', 'studio', 'hinge_parts'), tab('T2', 'assembly', 'hinge')]
type M = number[][]
const mul = (A: M, B: M): M => [0, 1, 2, 3].map((i) => [0, 1, 2, 3].map((j) => [0, 1, 2, 3].reduce((s, k) => s + A[i]![k]! * B[k]![j]!, 0)))
const far = (A: M, B: M) => Math.max(...A.flatMap((r, i) => r.map((v, j) => Math.abs(v - B[i]![j]!))))

/** The hinge's Assembly on screen with its leaf (I2) selected; edits wait in `held` until `answer` lets the oldest go. */
async function rig() {
  window.localStorage.setItem(MODE_KEY, 'tablet')
  const held: { edit: { op: string; T?: M; instance?: string }; go: (r: Response) => void }[] = []
  const posted: string[] = []
  vi.stubGlobal('fetch', async (url: string, init?: RequestInit) => {
    const method = init?.method ?? 'GET'
    const studio = displayResponse(url, init, fixture('hinge.studio.fsw'), 'T1')
    if (studio) return studio
    const assembly = displayResponse(url, init, fixture('hinge.assembly.fsw'))
    if (assembly) return assembly
    if (url.endsWith('/assembly/types')) return new Response(JSON.stringify({ document: 'd', tab: 'T2', mates: [{ id: 'fastened', label: 'Fastened', help: 'h', freedoms: [] }], relations: [{ id: 'linear', label: 'Linear', help: 'h' }] }))
    if (method === 'POST' && url.endsWith('/tabs/T2/edit')) {
      const edit = JSON.parse(init!.body as string) as { op: string; T?: M }
      posted.push(edit.op)
      return new Promise<Response>((go) => held.push({ edit, go }))
    }
    return new Response('{}', { status: method === 'POST' ? 200 : 404 })
  })
  const { store, sock } = makeStore()
  store.watch('d')
  render(<Shell store={store} documentId="d" onLeave={() => {}} />)
  sock.say({ type: 'hello', client: 'abcdefgh', document: { id: 'd', name: 'Hinge' }, tabs: TABS, read_only: false, holder: holderOf('x') })
  fireEvent.click(await screen.findByRole('button', { name: 'hinge' }))
  await screen.findByTestId('instance-list')
  await waitFor(() => expect(Object.keys(window.__freeshapeAssembly?.placements ?? {}).length).toBeGreaterThan(0))
  const c = viewOnScreen() as AssemblyController
  act(() => c.resize(800, 600))
  fireEvent.click(document.querySelector('[data-instance="I2"]')!)
  await waitFor(() => expect(window.__freeshapeAssembly?.gizmo?.instance).toBe('I2'))
  const drawn = (): M => window.__freeshapeAssembly!.placements['I2']!
  const start = drawn()
  // the server as a mate that lets the leaf go wherever it is asked: move_to is absolute against where its drag began
  let served = start
  let base = start
  const answer = async () => {
    await waitFor(() => expect(held.length).toBeGreaterThan(0))
    const h = held.shift()!
    let body: Record<string, unknown> = { rebuilt: ['T2'] }
    if (h.edit.op === 'move_begin') base = served
    // a move is a move_to, or the move_begin that carries the drag's first position
    if (h.edit.T) {
      served = mul(h.edit.T!, base)
      body = { rebuilt: ['T2'], placements: { I2: served } }
    }
    await act(async () => {
      h.go(new Response(JSON.stringify(body)))
      for (let i = 0; i < 20; i++) await Promise.resolve()
    })
    return { op: h.edit.op, T: h.edit.T ?? null, served }
  }
  /** A pointer on the X arrow, `mm` along it from where the handle is drawn now. */
  const along = () => {
    const a = window.__freeshapeAssembly!.gizmo!.axes.find((x) => x.move && x.dir)!
    const perMm = 1 / c.view.scale
    return { at: (mm: number) => ({ x: a.move!.x + a.dir!.x * mm * perMm, y: a.move!.y + a.dir!.y * mm * perMm, pressure: 1, pointerId: 1 }) }
  }
  return { store, c, posted, held, answer, along, drawn, start }
}

it('a handle pressed again before the last drag was answered still sends its moves and draws what the server solved', async () => {
  const r = await rig()
  // a quick flick of 4 mm, released before anything has been answered
  const first = r.along()
  act(() => {
    expect(r.c.gizmo.press(first.at(0), 'touch')).toBe(true)
    r.c.gizmo.move(first.at(4))
    r.c.gizmo.release(first.at(4))
  })
  // the leaf is held by a mate: nothing is drawn before the server has solved it
  expect(far(r.drawn(), r.start)).toBe(0)
  // pressed again at once, and dragged 6 mm, while the first drag's move_begin is still on its way
  const second = r.along()
  act(() => {
    expect(r.c.gizmo.press(second.at(0), 'touch')).toBe(true)
    r.c.gizmo.move(second.at(6))
  })
  expect(r.posted).toEqual(['move_begin'])
  // the first drag is answered in full before the second begins: its flick, sent with its move_begin, is not lost
  const flick = await r.answer()
  expect(flick.op).toBe('move_begin')
  const flicked = mul(flick.T!, r.start)
  expect(far(flicked, r.start)).toBeGreaterThan(1)
  expect(far(r.drawn(), flicked)).toBeLessThan(1e-9)
  // (the release sent where the pointer lifted once more)
  expect((await r.answer()).op).toBe('move_to')
  expect((await r.answer()).op).toBe('move_end')
  // the second drag: its move is sent, and the leaf is drawn where the server put it, 6 mm on from the flick
  const dragged = await r.answer()
  expect(dragged.op).toBe('move_begin')
  const ended = mul(dragged.T!, flicked)
  expect(far(ended, flicked)).toBeGreaterThan(1)
  expect(far(r.drawn(), ended)).toBeLessThan(1e-9)
  expect(window.__freeshapeAssembly!.gizmo!.active).not.toBeNull()
  act(() => r.c.gizmo.release(second.at(6)))
  // the release sends where the pointer lifted, then closes the drag
  expect((await r.answer()).op).toBe('move_to')
  expect((await r.answer()).op).toBe('move_end')
  await waitFor(() => expect(window.__freeshapeAssembly!.gizmo!.active).toBeNull())
  expect(r.posted).toEqual(['move_begin', 'move_to', 'move_end', 'move_begin', 'move_to', 'move_end'])
  expect(far(r.drawn(), ended)).toBeLessThan(1e-9)
  r.store.stop()
})
