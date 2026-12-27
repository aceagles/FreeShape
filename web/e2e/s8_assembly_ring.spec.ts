import { readFileSync } from 'node:fs'
import { expect, test } from '@playwright/test'
import type { Page } from '@playwright/test'
import { openApp } from './support/app.ts'
import { closeAll, idOf } from './support/docs.ts'
import { gizmoOf, openAssemblyTab, readAssembly, settledAssembly } from './support/assembly.ts'
import { sendPointer } from './support/pointer.ts'
import type { PointerKind, PointerStep } from './support/pointer.ts'

// FS-78: the gizmo of an instance its mates hold is laid out by what the mates leave it free to do. The hinge's leaf (I2)
// turns about the pin: its one handle sits on a circle drawn about the pin, and dragging the handle round that circle
// turns the leaf by the angle dragged. The same with the leaf pinned through its middle, where no arrow of the old
// gizmo could move it and the old ring was the only handle of six that did.

test.afterEach(async ({ page }) => closeAll(page.request))

const LEAF = 'I2'
type M = number[][]

async function open(page: Page, pinnedThroughMiddle: boolean) {
  await openApp(page, { document: 'Hinge', model: false })
  if (pinnedThroughMiddle) {
    const doc = await idOf(page.request, 'Hinge')
    const fasm = JSON.parse(readFileSync(new URL('../../examples/documents/hinge/hinge.fasm', import.meta.url), 'utf8')) as { mates: { id: string; b: { frame: { o: number[] } } }[] }
    const mate = fasm.mates.find((m) => m.id === 'M5')!
    mate.b.frame.o = [25, 66, 3] // the middle of the leaf, in its own coordinates
    expect((await page.request.post(`/documents/${doc}/tabs/T2/edit`, { data: { op: 'replace_mate', mate } })).ok()).toBe(true)
  }
  await openAssemblyTab(page, 3)
  await page.locator(`[data-instance="${LEAF}"]`).click()
  await page.getByTestId('gizmo').waitFor()
  await settledAssembly(page)
}

/** The point the placement `T` carries the leaf's own point `p` to. */
const carried = (T: M, p: number[]) => [0, 1, 2].map((i) => T[i]![0]! * p[0]! + T[i]![1]! * p[1]! + T[i]![2]! * p[2]! + T[i]![3]!)

for (const [name, middle, pinLocal] of [
  ['the hinge leaf', false, [6, 66, 0]],
  ['a leaf pinned through its middle', true, [25, 66, 3]],
] as [string, boolean, number[]][]) {
  for (const kind of ['touch', 'pen'] as PointerKind[]) {
    test(`${name}: a ${kind} drag round the circle about the pin turns it by the angle dragged`, async ({ page }) => {
      await open(page, middle)
      const before = (await readAssembly(page)).placements[LEAF]!
      const g = await gizmoOf(page)
      // one handle: the circle about the pin; no arrows that the mate would refuse
      const handles = g.axes.filter((a) => a.move || a.turn)
      expect(handles.length).toBe(1)
      const ring = handles[0]!
      expect(ring.axis).toBe(2)
      expect(ring.move).toBeNull()
      const sweep = ring.sweep!
      expect(sweep.length).toBe(49)
      // the circle is drawn on screen
      await expect(page.locator('[data-testid="gizmo"] [data-sweep="Z"]')).toHaveCount(1)
      // sweep[i] is the circle's point i / 48 of a turn on from the handle: drag the handle 6 of them on, 45 degrees
      const steps: PointerStep[] = [{ phase: 'down', kind, id: 5, x: sweep[0]!.x, y: sweep[0]!.y }]
      // a drag is measured from where the pointer leaves a tap's reach of the press: straight out from the circle's centre
      // first (the middle of two opposite points), which keeps the angle pressed, so the turn is counted from the handle
      const centre = { x: (sweep[0]!.x + sweep[24]!.x) / 2, y: (sweep[0]!.y + sweep[24]!.y) / 2 }
      const out = 12 / Math.hypot(sweep[0]!.x - centre.x, sweep[0]!.y - centre.y)
      steps.push({ phase: 'move', kind, id: 5, x: sweep[0]!.x + (sweep[0]!.x - centre.x) * out, y: sweep[0]!.y + (sweep[0]!.y - centre.y) * out })
      for (let i = 1; i <= 6; i++) steps.push({ phase: 'move', kind, id: 5, x: sweep[i]!.x, y: sweep[i]!.y })
      steps.push({ phase: 'up', kind, id: 5, x: sweep[6]!.x, y: sweep[6]!.y })
      await sendPointer(page, steps)
      await expect.poll(async () => (await readAssembly(page)).gizmo?.active ?? null).toBeNull()
      await expect(page.getByTestId('gizmo-label')).toHaveText('45°', { timeout: 20_000 })
      await settledAssembly(page)
      const after = (await readAssembly(page)).placements[LEAF]!
      // turned 45 degrees about the pin's direction (the leaf's own Z, upright in the world)...
      const c = Math.SQRT1_2
      const turn = [
        [c, -c, 0],
        [c, c, 0],
        [0, 0, 1],
      ]
      for (let i = 0; i < 3; i++)
        for (let j = 0; j < 3; j++) expect(after[i]![j]!).toBeCloseTo([0, 1, 2].reduce((s, k) => s + turn[i]![k]! * before[k]![j]!, 0), 4)
      // ...and the point of the leaf on the pin has not moved
      carried(after, pinLocal).forEach((v, i) => expect(v).toBeCloseTo(carried(before, pinLocal)[i]!, 4))
      // the gizmo stayed on the pin
      const g2 = await gizmoOf(page)
      expect(g2.origin.x).toBeCloseTo(g.origin.x, 1)
      expect(g2.origin.y).toBeCloseTo(g.origin.y, 1)
    })
  }
}
