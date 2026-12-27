import { expect, test } from '@playwright/test'
import { openApp } from './support/app.ts'
import { closeAll, idOf } from './support/docs.ts'
import { gizmoOf, openAssemblyTab, readAssembly, settledAssembly } from './support/assembly.ts'
import { viewCanvas } from './support/viewport.ts'

// FS-78: a drag over a slow link (the owner's iPad reaches the server through a tunnel). Every answer to an edit of the
// Assembly is held back; the hinge's leaf (I2) is dragged 45 degrees round its circle about the pin with a finger, in
// real time. The leaf must turn while the finger is down, its first solved step must come one round trip after the
// first move (the first position goes with move_begin), the release must leave it exactly where it was dragged to, and
// one undo must put it back.

test.afterEach(async ({ page }) => closeAll(page.request))

const LEAF = 'I2'

for (const latency of [0, 300, 1000]) {
  test(`a finger drag round the ring with ${latency} ms on every answer follows, ends where dragged, and undoes`, async ({ page }) => {
    test.setTimeout(180_000)
    await openApp(page, { document: 'Hinge', model: false })
    const doc = await idOf(page.request, 'Hinge')
    const ops: string[] = []
    await page.route('**/tabs/T2/edit', async (route) => {
      ops.push((route.request().postDataJSON() as { op: string }).op)
      if (latency) await new Promise((r) => setTimeout(r, latency))
      await route.fulfill({ response: await route.fetch() })
    })
    await openAssemblyTab(page, 3)
    await page.locator(`[data-instance="${LEAF}"]`).click()
    await page.getByTestId('gizmo').waitFor()
    await settledAssembly(page)
    const before = (await readAssembly(page)).placements[LEAF]!
    const sweep = (await gizmoOf(page)).axes[2]!.sweep!
    const box = (await viewCanvas(page).boundingBox())!
    // the finger goes down on the handle, moves 6 steps of 7.5 degrees 120 ms apart, waits for the leaf, and lifts
    const seen = await page.evaluate(
      async ({ path, left, top, wait }) => {
        const canvas = document.querySelector('[data-region="viewport"] canvas') as HTMLCanvasElement
        const send = (type: string, p: { x: number; y: number }, down: boolean) =>
          canvas.dispatchEvent(new PointerEvent(type, { bubbles: true, cancelable: true, composed: true, pointerId: 7, pointerType: 'touch', isPrimary: true, clientX: left + p.x, clientY: top + p.y, button: type === 'pointermove' ? -1 : 0, buttons: down ? 1 : 0, pressure: down ? 0.5 : 0 }))
        const r00 = () => window.__freeshapeAssembly!.placements['I2']![0]![0]!
        const start = r00()
        const pause = (ms: number) => new Promise((r) => setTimeout(r, ms))
        send('pointerdown', path[0]!, true)
        let moved = 0
        let first = -1
        const watch = () => {
          if (first < 0 && Math.abs(r00() - start) > 1e-6) first = performance.now() - moved
        }
        for (const p of path.slice(1)) {
          await pause(120)
          send('pointermove', p, true)
          if (!moved) moved = performance.now()
          watch()
        }
        for (let t = 0; t < wait; t += 20) {
          await pause(20)
          watch()
        }
        const down = r00()
        send('pointerup', path[path.length - 1]!, false)
        return { start, down, first }
      },
      { path: sweep.slice(0, 7), left: box.x, top: box.y, wait: 3 * latency + 1500 },
    )
    // the finger went 45 degrees round from the press; the turn is counted from where it left a tap's reach of the press
    // (10 px along the circle), so the leaf turned somewhat less: by what the readout says
    await expect(page.getByTestId('gizmo-label')).toHaveText(/^\d+(\.\d+)?°$/, { timeout: 20_000 })
    const shown = parseFloat((await page.getByTestId('gizmo-label').textContent())!)
    expect(shown).toBeGreaterThan(30)
    expect(shown).toBeLessThan(45)
    const c = Math.cos((shown * Math.PI) / 180)
    const s = Math.sin((shown * Math.PI) / 180)
    // the leaf turned while the finger was down, all the way to where the finger stopped
    expect(seen.down).toBeCloseTo(seen.start * c, 3)
    // its first solved step came one answer after the first move, not two
    expect(seen.first).toBeGreaterThanOrEqual(0)
    expect(seen.first).toBeLessThan(latency + 700)
    await expect.poll(async () => (await readAssembly(page)).gizmo?.active ?? null, { timeout: 30_000 }).toBeNull()
    await expect.poll(() => ops.at(-1), { timeout: 30_000 }).toBe('move_end')
    await settledAssembly(page)
    // one press that moved: move_begin with its first position, never a bare move_to before it, one move_end
    expect(ops[0]).toBe('move_begin')
    expect(ops.filter((o) => o === 'move_begin').length).toBe(1)
    // released: that angle about the pin, the pose drawn at the last answer (the readout has two decimals)
    const after = (await readAssembly(page)).placements[LEAF]!
    const turn = [
      [c, -s, 0],
      [s, c, 0],
      [0, 0, 1],
    ]
    for (let i = 0; i < 3; i++)
      for (let j = 0; j < 3; j++) expect(after[i]![j]!).toBeCloseTo([0, 1, 2].reduce((sum, k) => sum + turn[i]![k]! * before[k]![j]!, 0), 3)
    // one undo: back where it started
    expect((await page.request.post(`/documents/${doc}/tabs/T2/edit`, { data: { op: 'undo' } })).ok()).toBe(true)
    await expect
      .poll(async () => Math.max(...(await readAssembly(page)).placements[LEAF]!.flatMap((r, i) => r.map((v, j) => Math.abs(v - before[i]![j]!)))), { timeout: 15_000 })
      .toBeLessThan(1e-6)
  })
}
