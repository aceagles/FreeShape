import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import type { SelectionStore } from '../selection/store'
import { MODE_KEY } from '../shell/mode'
import { Shell } from '../shell/Shell'
import { holderOf, makeStore, tab } from '../test/fakes'
import { viewOnScreen } from '../viewport/viewCommands'
import type { AssemblyController } from './controller'

// FS-78: a part dragged by its body. The whole Shell with the real AssemblyController, its picking, the gizmo controller,
// the drag sender and store.edit; only the renderer and fetch are stand-ins, and every answer to an edit waits until the
// test lets it go, as a slow link holds it. (The pointer module's side, which presses become such a drag, is in
// input/pointer.test.ts; real pen, mouse and finger events are in e2e/s8_assembly_body_drag.spec.ts.)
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

type V3 = [number, number, number]
interface Point { local: V3; target: V3; plane: [V3, V3] }
const carried = (T: M, p: readonly number[]): V3 => [0, 1, 2].map((i) => T[i]![0]! * p[0]! + T[i]![1]! * p[1]! + T[i]![2]! * p[2]! + T[i]![3]!) as V3
const PIN = [15, 20] // the hinge's pin, along Z

/** The hinge's Assembly on screen, nothing selected; edits wait in `held` until `answer` lets the oldest go. */
async function rig() {
  window.localStorage.setItem(MODE_KEY, 'tablet')
  const held: { edit: { op: string; point?: Point; instance?: string }; go: (r: Response) => void }[] = []
  const posted: { op: string; point?: Point; instance?: string; T?: M }[] = []
  vi.stubGlobal('fetch', async (url: string, init?: RequestInit) => {
    const method = init?.method ?? 'GET'
    if (method === 'GET' && url.endsWith('/tabs/T1/outputs')) return new Response(fixture('hinge.studio.fsw'))
    if (method === 'GET' && url.endsWith('/outputs')) return new Response(fixture('hinge.assembly.fsw'))
    if (url.endsWith('/assembly/types')) return new Response(JSON.stringify({ document: 'd', tab: 'T2', mates: [{ id: 'fastened', label: 'Fastened', help: 'h', freedoms: [] }], relations: [{ id: 'linear', label: 'Linear', help: 'h' }] }))
    if (method === 'POST' && url.endsWith('/tabs/T2/edit')) {
      const edit = JSON.parse(init!.body as string) as { op: string; point?: Point }
      posted.push(edit)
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
  const hook = () => window.__freeshapeAssembly!
  const drawn = (id = 'I2'): M => hook().placements[id]!
  const start = drawn()
  /** A point of the view where a pen picks instance `id`, with the world point picked there. */
  const on = (id: string) => {
    const b = hook().screenBoxOf(id)!
    for (let i = 1; i < 12; i++)
      for (let j = 1; j < 12; j++) {
        const x = b.left + ((b.right - b.left) * i) / 12
        const y = b.top + ((b.bottom - b.top) * j) / 12
        const hit = hook().pickAt(x, y, 'pen')
        if (hit && hit.kind === 'face' && hit.instance === id) return { x, y, world: [...hit.point] as V3 }
      }
    throw new Error(`no point of the view picks ${id}`)
  }
  // the server as the pin: the leaf turns about it so the grabbed point lies towards the target, seen along the pin
  let served = start
  const answer = async () => {
    await waitFor(() => expect(held.length).toBeGreaterThan(0))
    const h = held.shift()!
    let body: Record<string, unknown> = { rebuilt: ['T2'] }
    if (h.edit.point) {
      const now = carried(served, h.edit.point.local)
      const a = Math.atan2(h.edit.point.target[1] - PIN[1]!, h.edit.point.target[0] - PIN[0]!) - Math.atan2(now[1] - PIN[1]!, now[0] - PIN[0]!)
      const [co, si] = [Math.cos(a), Math.sin(a)]
      const R: M = [[co, -si, 0, PIN[0]! - co * PIN[0]! + si * PIN[1]!], [si, co, 0, PIN[1]! - si * PIN[0]! - co * PIN[1]!], [0, 0, 1, 0], [0, 0, 0, 1]]
      served = mul(R, served)
      body = { rebuilt: ['T2'], placements: { I2: served } }
    }
    await act(async () => {
      h.go(new Response(JSON.stringify(body)))
      for (let i = 0; i < 20; i++) await Promise.resolve()
    })
    return { ...h.edit, served }
  }
  const pt = (x: number, y: number) => ({ x, y, pressure: 0.5, pointerId: 9 })
  return { store, c, posted, held, answer, on, drawn, start, pt, hook }
}

it('a drag that starts on the leaf drags it by the point pressed: goals go to the server and the leaf is drawn where each was solved', async () => {
  const r = await rig()
  const at = r.on('I2')
  const { right, up } = r.c.view.axes()
  // nothing is selected and no gizmo is shown: the part is dragged all the same
  expect(r.hook().gizmo).toBeNull()
  act(() => {
    expect(r.c.gizmo.takeDrag(r.pt(at.x, at.y), r.pt(at.x + 20, at.y), 'pen')).toBe(true)
  })
  expect(r.hook().bodyDrag).toBe('I2')
  // the press goes with its first goal: the point pressed, in the leaf's own space, to go 20 px along the view's right
  expect(r.posted.map((e) => e.op)).toEqual(['move_begin'])
  const first = r.posted[0]!
  expect(first.instance).toBe('I2')
  expect(first.T).toBeUndefined()
  carried(r.start, first.point!.local).forEach((v, i) => expect(v).toBeCloseTo(at.world[i]!, 6))
  const mm = 20 * r.c.view.scale
  first.point!.target.forEach((v, i) => expect(v).toBeCloseTo(at.world[i]! + [right.x, right.y, right.z][i]! * mm, 6))
  first.point!.plane[0].forEach((v, i) => expect(v).toBeCloseTo([right.x, right.y, right.z][i]!, 12))
  first.point!.plane[1].forEach((v, i) => expect(v).toBeCloseTo([up.x, up.y, up.z][i]!, 12))
  // the leaf is held by its mate: it is drawn where it was until the server has solved the goal, never slid off the pin
  expect(far(r.drawn(), r.start)).toBe(0)
  act(() => r.c.gizmo.move(r.pt(at.x + 40, at.y - 10)))
  const solved = await r.answer()
  expect(far(solved.served, r.start)).toBeGreaterThan(0.1)
  // (the later goal went out as soon as the first was answered; the leaf is where the first was solved)
  expect(far(r.drawn(), solved.served)).toBeLessThan(1e-9)
  const second = await r.answer()
  expect(second.op).toBe('move_to')
  expect(far(r.drawn(), second.served)).toBeLessThan(1e-9)
  // the release sends where the pen lifted, then ends the drag: the leaf stays where that was solved
  act(() => r.c.gizmo.release(r.pt(at.x + 60, at.y - 20)))
  const last = await r.answer()
  expect(last.op).toBe('move_to')
  last.point!.target.forEach((v, i) => expect(v).toBeCloseTo(at.world[i]! + [right.x, right.y, right.z][i]! * 60 * r.c.view.scale + [up.x, up.y, up.z][i]! * 20 * r.c.view.scale, 6))
  expect((await r.answer()).op).toBe('move_end')
  await waitFor(() => expect(r.hook().bodyDrag).toBeNull())
  expect(r.posted.map((e) => e.op)).toEqual(['move_begin', 'move_to', 'move_to', 'move_end'])
  expect(far(r.drawn(), last.served)).toBeLessThan(1e-9)
  // the fixed base never moved
  expect(far(r.drawn('I1'), r.hook().placements['I1']!)).toBe(0)
  r.store.stop()
})

it('is refused on a fixed part, on empty space and while a dialog is open: nothing is sent', async () => {
  const r = await rig()
  const base = r.on('I1')
  const leaf = r.on('I2')
  act(() => {
    // the base is fixed
    expect(r.c.gizmo.takeDrag(r.pt(base.x, base.y), r.pt(base.x + 30, base.y), 'pen')).toBe(false)
    // nothing is under a corner of the view
    expect(r.hook().pickAt(3, 3, 'pen')).toBeNull()
    expect(r.c.gizmo.takeDrag(r.pt(3, 3), r.pt(33, 3), 'mouse')).toBe(false)
    // a dialog has the view: a press on the leaf is a pick for its field
    const selection = (r.c as unknown as { selection: SelectionStore }).selection
    selection.enterDialog()
    expect(r.c.gizmo.takeDrag(r.pt(leaf.x, leaf.y), r.pt(leaf.x + 30, leaf.y), 'pen')).toBe(false)
    selection.leaveDialog()
  })
  expect(r.posted).toEqual([])
  expect(r.hook().bodyDrag).toBeNull()
  // and with the dialog gone the leaf can be dragged
  act(() => {
    expect(r.c.gizmo.takeDrag(r.pt(leaf.x, leaf.y), r.pt(leaf.x + 30, leaf.y), 'pen')).toBe(true)
    r.c.gizmo.cancel()
  })
  r.store.stop()
})
