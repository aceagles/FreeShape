import { expect, test } from '@playwright/test'
import type { Page } from '@playwright/test'
import { openApp } from './support/app.ts'
import { closeAll, idOf } from './support/docs.ts'
import { openAssemblyTab, readAssembly, settledAssembly } from './support/assembly.ts'
import { viewCanvas } from './support/viewport.ts'

// FS-78: a part of an Assembly is dragged by its body, as in Onshape. A pen or mouse press on a part that moves past a
// small threshold drags that part by the point pressed, the mates solved as it goes: the hinge's leaf (I2) swings about
// its pin so the point pressed stays as near the pointer as the pin allows. A tap still selects, a finger on a part still
// orbits, a fixed part and empty space are as before, and a part no mate holds follows the pointer in the view's plane.

test.afterEach(async ({ page }) => closeAll(page.request))

const LEAF = 'I2'
const BASE = 'I1'
const PIN = [15, 20, 10] // the pin's connector on the base, along Z
type M = number[][]
type V = number[]
type Kind = 'pen' | 'mouse' | 'touch'

const carried = (T: M, p: V): V => [0, 1, 2].map((i) => T[i]![0]! * p[0]! + T[i]![1]! * p[1]! + T[i]![2]! * p[2]! + T[i]![3]!)
const local = (T: M, w: V): V => {
  const d = [0, 1, 2].map((i) => w[i]! - T[i]![3]!)
  return [0, 1, 2].map((j) => T[0]![j]! * d[0]! + T[1]![j]! * d[1]! + T[2]![j]! * d[2]!)
}
const farthest = (A: M, B: M) => Math.max(...A.flatMap((r, i) => r.map((v, j) => Math.abs(v - B[i]![j]!))))
const turnedAbout = (T: M, deg: number): M => {
  const a = (deg * Math.PI) / 180
  const [c, s] = [Math.cos(a), Math.sin(a)]
  const R = [
    [c, -s, 0, PIN[0]! - c * PIN[0]! + s * PIN[1]!],
    [s, c, 0, PIN[1]! - s * PIN[0]! - c * PIN[1]!],
    [0, 0, 1, 0],
    [0, 0, 0, 1],
  ]
  return [0, 1, 2, 3].map((i) => [0, 1, 2, 3].map((j) => [0, 1, 2, 3].reduce((sum, k) => sum + R[i]![k]! * T[k]![j]!, 0)))
}

/** Where the view draws a world point (CSS pixels from the view's top left), from the camera the hook reports. */
async function projector(page: Page) {
  const c = (await readAssembly(page)).camera
  const right = [c.up[1]! * c.back[2]! - c.up[2]! * c.back[1]!, c.up[2]! * c.back[0]! - c.up[0]! * c.back[2]!, c.up[0]! * c.back[1]! - c.up[1]! * c.back[0]!]
  return (p: V) => {
    const d = [0, 1, 2].map((i) => p[i]! - c.target[i]!)
    return { x: c.width / 2 + (d[0]! * right[0]! + d[1]! * right[1]! + d[2]! * right[2]!) / c.scale, y: c.height / 2 - (d[0]! * c.up[0]! + d[1]! * c.up[1]! + d[2]! * c.up[2]!) / c.scale, right, up: [...c.up] as V, scale: c.scale }
  }
}

/** A point of the view where the pen picks a face of `instance`, and the world point there. */
async function pointOn(page: Page, instance: string): Promise<{ x: number; y: number; world: V }> {
  const hit = await page.evaluate((id) => {
    const h = window.__freeshapeAssembly!
    const b = h.screenBoxOf(id)!
    // from the far end of the box inwards: the leaf's free end, clear of the base
    for (let i = 11; i > 0; i--)
      for (let j = 1; j < 12; j++) {
        const x = b.left + ((b.right - b.left) * i) / 12
        const y = b.top + ((b.bottom - b.top) * j) / 12
        const p = h.pickAt(x, y, 'pen')
        if (p && p.kind === 'face' && p.instance === id) return { x, y, world: [...p.point] }
      }
    return null
  }, instance)
  if (!hit) throw new Error(`no point of the view picks ${instance}`)
  return hit
}

/** Edits of the Assembly as the page posts them, each answer held back `latency` ms. */
async function watchEdits(page: Page, latency = 0): Promise<{ op: string; point?: unknown }[]> {
  const ops: { op: string; point?: unknown }[] = []
  await page.route('**/tabs/T2/edit', async (route) => {
    ops.push(route.request().postDataJSON() as { op: string })
    if (latency) await new Promise((r) => setTimeout(r, latency))
    await route.fulfill({ response: await route.fetch() })
  })
  return ops
}

/**
 * A real-time drag in the page: down at path[0], a move every `gap` ms, then `wait` ms held still, then up. Returns
 * whether the leaf had moved while the pointer was still down.
 */
async function drag(page: Page, kind: Kind, path: { x: number; y: number }[], opts: { gap?: number; wait?: number } = {}): Promise<{ movedWhileDown: boolean }> {
  const box = (await viewCanvas(page).boundingBox())!
  return page.evaluate(
    async ({ path, left, top, kind, gap, wait }) => {
      const canvas = document.querySelector('[data-region="viewport"] canvas') as HTMLCanvasElement
      const send = (type: string, p: { x: number; y: number }, down: boolean) =>
        canvas.dispatchEvent(new PointerEvent(type, { bubbles: true, cancelable: true, composed: true, pointerId: 7, pointerType: kind, isPrimary: true, clientX: left + p.x, clientY: top + p.y, button: type === 'pointermove' ? -1 : 0, buttons: down ? 1 : 0, pressure: down ? 0.5 : 0 }))
      const flat = () => window.__freeshapeAssembly!.placements['I2']!.flat()
      const start = flat()
      const pause = (ms: number) => new Promise((r) => setTimeout(r, ms))
      send('pointerdown', path[0]!, true)
      for (const p of path.slice(1)) {
        await pause(gap)
        send('pointermove', p, true)
      }
      await pause(wait)
      const movedWhileDown = flat().some((v, i) => Math.abs(v - start[i]!) > 1e-6)
      send('pointerup', path[path.length - 1]!, false)
      return { movedWhileDown }
    },
    { path, left: box.x, top: box.y, kind, gap: opts.gap ?? 60, wait: opts.wait ?? 600 },
  )
}

const line = (from: { x: number; y: number }, dx: number, dy: number, n = 6) => Array.from({ length: n + 1 }, (_, k) => ({ x: from.x + (dx * k) / n, y: from.y + (dy * k) / n }))

async function open(page: Page, latency = 0) {
  await openApp(page, { document: 'Hinge', model: false })
  const ops = await watchEdits(page, latency)
  await openAssemblyTab(page, 3)
  await settledAssembly(page)
  return ops
}

for (const latency of [0, 300, 1000]) {
  test(`a pen drag on the leaf's body swings it about the pin after the pen, with ${latency} ms on every answer`, async ({ page }) => {
    test.setTimeout(180_000)
    const ops = await open(page, latency)
    const before = (await readAssembly(page)).placements[LEAF]!
    const base = (await readAssembly(page)).placements[BASE]!
    const at = await pointOn(page, LEAF)
    const project = await projector(page)
    // the camera read from the hook draws the picked point where it was picked
    expect(Math.hypot(project(at.world).x - at.x, project(at.world).y - at.y)).toBeLessThan(1)
    const path = line(at, -70, 45)
    const end = path[path.length - 1]!
    const seen = await drag(page, 'pen', path, { wait: 3 * latency + 800 })
    // the leaf followed while the pen was down
    expect(seen.movedWhileDown).toBe(true)
    await expect.poll(() => ops.at(-1)?.op, { timeout: 30_000 }).toBe('move_end')
    await expect.poll(async () => (await readAssembly(page)).bodyDrag, { timeout: 30_000 }).toBeNull()
    await settledAssembly(page)
    // one drag: the press went with its first goal, a point's; nothing else was edited
    expect(ops[0]!.op).toBe('move_begin')
    expect(ops[0]!.point).toBeTruthy()
    expect(ops.every((o) => ['move_begin', 'move_to', 'move_end'].includes(o.op))).toBe(true)
    const after = (await readAssembly(page)).placements[LEAF]!
    expect(farthest(after, before)).toBeGreaterThan(1)
    // still on the pin, and the base where it was
    carried(after, local(before, PIN)).forEach((v, i) => expect(v).toBeCloseTo(PIN[i]!, 4))
    expect(farthest((await readAssembly(page)).placements[BASE]!, base)).toBe(0)
    // the point pressed is as near the pen as the pin allows: nearer than it was, and no small turn either way brings it nearer
    const grabbed = local(before, at.world)
    const miss = (T: M) => Math.hypot(project(carried(T, grabbed)).x - end.x, project(carried(T, grabbed)).y - end.y)
    expect(miss(after)).toBeLessThan(miss(before) - 20)
    expect(miss(after)).toBeLessThan(miss(turnedAbout(after, 1)) + 0.05)
    expect(miss(after)).toBeLessThan(miss(turnedAbout(after, -1)) + 0.05)
    // the selection did not change: nothing was selected, nothing is
    await expect(page.locator('[data-instance][aria-selected="true"], [data-instance].selected')).toHaveCount(0)
    // one undo: back where it started
    const doc = await idOf(page.request, 'Hinge')
    expect((await page.request.post(`/documents/${doc}/tabs/T2/edit`, { data: { op: 'undo' } })).ok()).toBe(true)
    await expect.poll(async () => farthest((await readAssembly(page)).placements[LEAF]!, before), { timeout: 15_000 }).toBeLessThan(1e-6)
  })
}

test('a mouse drag on the leaf\'s body swings it, and draws no selection box', async ({ page }) => {
  const ops = await open(page)
  const before = (await readAssembly(page)).placements[LEAF]!
  const at = await pointOn(page, LEAF)
  const seen = await drag(page, 'mouse', line(at, -60, 40))
  expect(seen.movedWhileDown).toBe(true)
  await expect.poll(() => ops.at(-1)?.op, { timeout: 30_000 }).toBe('move_end')
  await settledAssembly(page)
  const after = (await readAssembly(page)).placements[LEAF]!
  expect(farthest(after, before)).toBeGreaterThan(1)
  carried(after, local(before, PIN)).forEach((v, i) => expect(v).toBeCloseTo(PIN[i]!, 4))
})

test('a pen tap on the leaf still selects it and moves nothing', async ({ page }) => {
  const ops = await open(page)
  const before = (await readAssembly(page)).placements[LEAF]!
  const at = await pointOn(page, LEAF)
  // the tip slips as it taps, as far as a finger's tap may (10 px in a straight line): still a tap
  await drag(page, 'pen', [at, { x: at.x + 4, y: at.y + 3 }, { x: at.x + 7, y: at.y + 6 }], { wait: 50 })
  // selected: its gizmo is shown
  await expect.poll(async () => (await readAssembly(page)).gizmo?.instance ?? null).toBe(LEAF)
  expect(ops).toEqual([])
  expect(farthest((await readAssembly(page)).placements[LEAF]!, before)).toBe(0)
})

test('a finger drag that starts on the leaf orbits the view, as before, and moves no part', async ({ page }) => {
  const ops = await open(page)
  const before = (await readAssembly(page)).placements[LEAF]!
  const camera = (await readAssembly(page)).camera
  const at = await pointOn(page, LEAF)
  await drag(page, 'touch', line(at, -70, 45), { wait: 200 })
  expect((await readAssembly(page)).camera.back).not.toEqual(camera.back)
  expect(ops).toEqual([])
  expect(farthest((await readAssembly(page)).placements[LEAF]!, before)).toBe(0)
})

test('a pen drag that starts on empty space or on the fixed base moves no part', async ({ page }) => {
  const ops = await open(page)
  const before = (await readAssembly(page)).placements
  // a corner of the view, where nothing is
  expect(await page.evaluate(() => window.__freeshapeAssembly!.pickAt(6, 6, 'pen'))).toBeNull()
  await drag(page, 'pen', line({ x: 6, y: 6 }, 60, 40), { wait: 200 })
  const base = await pointOn(page, BASE)
  await drag(page, 'pen', line(base, 60, 20), { wait: 200 })
  expect(ops.filter((o) => o.op.startsWith('move_'))).toEqual([])
  const after = (await readAssembly(page)).placements
  for (const id of [BASE, LEAF]) expect(farthest(after[id]!, before[id]!)).toBe(0)
  expect((await readAssembly(page)).bodyDrag).toBeNull()
})

test('a leaf no mate holds follows the pen in the plane of the view', async ({ page }) => {
  await openApp(page, { document: 'Hinge', model: false })
  const doc = await idOf(page.request, 'Hinge')
  expect((await page.request.post(`/documents/${doc}/tabs/T2/edit`, { data: { op: 'delete_mates', ids: ['M5'] } })).ok()).toBe(true)
  const ops = await watchEdits(page, 300)
  await openAssemblyTab(page, 3)
  await settledAssembly(page)
  const before = (await readAssembly(page)).placements[LEAF]!
  const at = await pointOn(page, LEAF)
  const project = await projector(page)
  const p = project(at.world)
  const [dx, dy] = [-80, 30]
  const seen = await drag(page, 'pen', line(at, dx, dy), { wait: 100 })
  // it went with the pen at once, before any answer could have come
  expect(seen.movedWhileDown).toBe(true)
  await expect.poll(() => ops.at(-1)?.op, { timeout: 30_000 }).toBe('move_end')
  await settledAssembly(page)
  const after = (await readAssembly(page)).placements[LEAF]!
  // moved by the pen's travel, in the view's plane, without turning
  const mm = [0, 1, 2].map((i) => (p.right[i]! * dx - p.up[i]! * dy) * p.scale)
  for (let i = 0; i < 3; i++) {
    expect(after[i]![3]! - before[i]![3]!).toBeCloseTo(mm[i]!, 4)
    for (let j = 0; j < 3; j++) expect(after[i]![j]!).toBeCloseTo(before[i]![j]!, 9)
  }
})

/** One pointer event on the view's canvas, at a point of the view. */
async function send(page: Page, kind: Kind, type: string, p: { x: number; y: number }, id = 7) {
  const box = (await viewCanvas(page).boundingBox())!
  await page.evaluate(
    ({ kind, type, x, y, id }) => {
      const canvas = document.querySelector('[data-region="viewport"] canvas') as HTMLCanvasElement
      const down = type !== 'pointerup' && type !== 'pointercancel'
      canvas.dispatchEvent(new PointerEvent(type, { bubbles: true, cancelable: true, composed: true, pointerId: id, pointerType: kind, isPrimary: id === 7, clientX: x, clientY: y, button: type === 'pointermove' ? -1 : 0, buttons: down ? 1 : 0, pressure: down ? 0.5 : 0 }))
    },
    { kind, type, x: box.x + p.x, y: box.y + p.y, id },
  )
}

for (const how of ['pointercancel', 'Escape'] as const) {
  test(`a body drag given up by ${how} puts the leaf back, and a finger that lands meanwhile does not turn the view`, async ({ page }) => {
    const ops = await open(page)
    const doc = await idOf(page.request, 'Hinge')
    const before = (await readAssembly(page)).placements[LEAF]!
    const at = await pointOn(page, LEAF)
    await send(page, 'pen', 'pointerdown', at)
    for (const p of line(at, -60, 40).slice(1)) await send(page, 'pen', 'pointermove', p)
    await expect.poll(async () => farthest((await readAssembly(page)).placements[LEAF]!, before), { timeout: 30_000 }).toBeGreaterThan(1)
    expect((await readAssembly(page)).bodyDrag).toBe(LEAF)
    // a finger (or the palm) lands and moves while the pen holds the part: the view stays as it is
    const camera = (await readAssembly(page)).camera
    await send(page, 'touch', 'pointerdown', { x: 300, y: 300 }, 21)
    for (const p of line({ x: 300, y: 300 }, 80, 50).slice(1)) await send(page, 'touch', 'pointermove', p, 21)
    await send(page, 'touch', 'pointerup', { x: 380, y: 350 }, 21)
    expect((await readAssembly(page)).camera).toEqual(camera)
    if (how === 'Escape') await page.keyboard.press('Escape')
    else await send(page, 'pen', 'pointercancel', { x: at.x - 60, y: at.y + 40 })
    await expect.poll(() => ops.at(-1), { timeout: 30_000 }).toMatchObject({ op: 'move_end', cancel: true })
    await expect.poll(async () => (await readAssembly(page)).bodyDrag).toBeNull()
    await expect.poll(async () => farthest((await readAssembly(page)).placements[LEAF]!, before), { timeout: 30_000 }).toBeLessThan(1e-9)
    if (how === 'Escape') {
      // the pen is still down: it moves nothing more, and lifting it sends nothing
      await send(page, 'pen', 'pointermove', { x: at.x - 90, y: at.y + 60 })
      await send(page, 'pen', 'pointerup', { x: at.x - 90, y: at.y + 60 })
    }
    await settledAssembly(page)
    const sent = ops.length
    // no undo step was left: the Document says there is nothing to undo
    const out = await page.request.post(`/documents/${doc}/tabs/T2/edit`, { data: { op: 'undo' } })
    expect(out.ok()).toBe(true)
    await settledAssembly(page)
    expect(farthest((await readAssembly(page)).placements[LEAF]!, before)).toBeLessThan(1e-9)
    expect(ops.length).toBe(sent)
  })
}

test('a pen drag from empty space in an Assembly draws the selection box and selects the instances in it; no part moves', async ({ page }) => {
  const ops = await open(page)
  const before = (await readAssembly(page)).placements
  const cam = (await readAssembly(page)).camera
  const from = { x: 6, y: 6 }
  const to = { x: cam.width - 6, y: cam.height - 6 }
  expect(await page.evaluate(() => window.__freeshapeAssembly!.pickAt(6, 6, 'pen'))).toBeNull()
  await expect(page.getByTestId('selection-count')).toHaveText('Nothing selected')
  await send(page, 'pen', 'pointerdown', from)
  for (const p of line(from, to.x - from.x, to.y - from.y, 4).slice(1)) await send(page, 'pen', 'pointermove', p)
  // the box is on screen while the pen is down, and no part is being dragged
  await expect(page.getByTestId('select-box')).toBeVisible()
  expect((await readAssembly(page)).bodyDrag).toBeNull()
  await send(page, 'pen', 'pointerup', to)
  await expect(page.getByTestId('select-box')).toBeHidden()
  // left to right over the whole view: everything is wholly inside, and is selected
  await expect(page.getByTestId('selection-count')).not.toHaveText('Nothing selected')
  expect(ops.filter((o) => o.op.startsWith('move_'))).toEqual([])
  const after = (await readAssembly(page)).placements
  for (const id of [BASE, LEAF]) expect(farthest(after[id]!, before[id]!)).toBe(0)
})
