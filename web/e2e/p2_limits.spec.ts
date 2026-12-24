import { expect, test } from '@playwright/test'
import type { Page } from '@playwright/test'
import { gizmoOf, readAssembly, settledAssembly } from './support/assembly.ts'
import { closeAll } from './support/docs.ts'
import { hingeWithoutMates, mateDialog, mateRows, pickBothHoles } from './support/mates.ts'
import { sendPointer } from './support/pointer.ts'

// Browser Parity P2, card I2.2: mate limits in the mate dialog. Tablet mode, 1024 x 768, touch. On the hinge Assembly (its two mates deleted
// through the server, nothing saved: closeAll discards) a Revolute is made between the pin holes, Limits is switched on, and 0 and 90 are
// set on the pad. After Accept, the leaf (the Arm) is turned past 90 degrees by its gizmo's ring: it stops at the limit, and the mate's
// dialog shows the Mate value 90. Every check polls the page: the server answers each edit.
test.afterEach(async ({ page }) => closeAll(page.request))

type M4 = number[][]
/** The rigid motion that takes placement `a` to placement `b`: b * a^-1 (the placements are rotations and shifts). */
function motion(a: M4, b: M4): M4 {
  const R = [0, 1, 2].map((r) => [0, 1, 2].map((c) => a[c]![r]!))
  const t = [0, 1, 2].map((r) => -(R[r]![0]! * a[0]![3]! + R[r]![1]! * a[1]![3]! + R[r]![2]! * a[2]![3]!))
  const inv = [...R.map((row, r) => [...row, t[r]!]), [0, 0, 0, 1]]
  return [0, 1, 2, 3].map((r) => [0, 1, 2, 3].map((c) => [0, 1, 2, 3].reduce((s, k) => s + b[r]![k]! * inv[k]![c]!, 0)))
}
const turnedBy = (m: M4): number => (Math.acos(Math.max(-1, Math.min(1, (m[0]![0]! + m[1]![1]! + m[2]![2]! - 1) / 2))) * 180) / Math.PI

const pad = (page: Page) => page.getByTestId('pad')
/** The keys of the pad pressed in turn ("Enter" commits). */
async function keys(page: Page, names: string[]): Promise<void> {
  await expect(pad(page)).toBeVisible()
  for (const n of names) await pad(page).getByRole('button', { name: new RegExp(`^${n}$`) }).click()
}
/** One end of a limit set on the pad. */
async function setOnPad(page: Page, label: string, digits: string[]): Promise<void> {
  await mateDialog(page).getByRole('button', { name: new RegExp(`^${label}, .*Tap to edit on the pad`) }).click()
  await keys(page, [...digits, 'Enter'])
  await expect(pad(page)).toHaveCount(0)
}

/** The Mate value of the stored mate, read from the dialog its row opens (a double-click), which is then cancelled. */
async function mateValue(page: Page): Promise<{ value: number }> {
  await mateRows(page).first().dblclick()
  await expect(mateDialog(page)).toBeVisible()
  const values = mateDialog(page).getByTestId('mate-values')
  await expect(values).toContainText('Value')
  const value = Number((await values.locator('.mate-value-number').innerText()).trim())
  return { value }
}

test('a Revolute limited to 0 and 90 on the pad: after Accept the leaf cannot be turned past 90', async ({ page }) => {
  await hingeWithoutMates(page, 'edit')
  await page.locator('[data-group="mate"]').click({ position: { x: 20, y: 20 } })
  await page.getByRole('menuitem', { name: /Revolute/ }).click()
  await expect(mateDialog(page)).toBeVisible()
  await pickBothHoles(page)

  // Limits is a live switch now (no "Desktop only" note); on, it has a min and a max row for the one free freedom, Rotation, both empty
  const limits = mateDialog(page).getByTestId('mate-limits')
  await expect(limits).toBeEnabled()
  await expect(limits).toHaveAttribute('aria-checked', 'false')
  await expect(mateDialog(page)).not.toContainText('Desktop only for now')
  await limits.click()
  await expect(limits).toHaveAttribute('aria-checked', 'true')
  await expect(mateDialog(page).locator('[data-limit]')).toHaveCount(2)
  await setOnPad(page, 'Rotation min', ['0'])
  await setOnPad(page, 'Rotation max', ['9', '0'])
  await expect(mateDialog(page).getByRole('button', { name: /^Rotation min, 0 °/ })).toBeVisible()
  await expect(mateDialog(page).getByRole('button', { name: /^Rotation max, 90 °/ })).toBeVisible()
  await expect(mateDialog(page).getByTestId('dialog-problem')).toHaveCount(0)

  await mateDialog(page).getByRole('button', { name: 'Accept', exact: true }).click()
  await expect(mateDialog(page)).toHaveCount(0)
  await expect(mateRows(page)).toHaveCount(1)

  // the Arm's ring dragged round past a quarter turn (about 137 degrees of sweep), one way and then the other: the rings that do nothing
  // are skipped; the one about the pin turns the Arm to the limit and no further
  await page.locator('button[data-instance="I2"]').click()
  await expect(page.getByTestId('gizmo')).toBeVisible()
  const before = (await settledAssembly(page)).placements['I2']!
  let turned = 0
  search: for (const sign of [1, -1]) {
    for (const axis of [2, 0, 1]) {
      const g = await gizmoOf(page)
      const ring = g.axes[axis]?.turn
      if (!ring) continue
      const dx = ring.x - g.origin.x
      const dy = ring.y - g.origin.y
      const steps = []
      const n = 24
      for (let k = 0; k <= n; k++) {
        const ang = sign * 2.4 * (k / n)
        steps.push({ phase: k === 0 ? ('down' as const) : ('move' as const), kind: 'touch' as const, id: 5, x: g.origin.x + dx * Math.cos(ang) - dy * Math.sin(ang), y: g.origin.y + dx * Math.sin(ang) + dy * Math.cos(ang) })
      }
      steps.push({ phase: 'up' as const, kind: 'touch' as const, id: 5, x: steps[n]!.x, y: steps[n]!.y })
      await sendPointer(page, steps)
      await expect.poll(async () => (await readAssembly(page)).gizmo?.active ?? null).toBeNull()
      const now = (await settledAssembly(page)).placements['I2']!
      turned = turnedBy(motion(before, now))
      if (turned > 5) break search
    }
  }
  // the leaf turned to the bound: 90 degrees, not the 137 the ring was dragged through
  expect(turned).toBeGreaterThan(85)
  expect(turned).toBeLessThan(91)

  // the stored mate's dialog: the Mate value is 90 and both bounds are shown (a stored mate at its bound has no violation to hold, so no mark)
  const got = await mateValue(page)
  expect(got.value).toBeCloseTo(90, 1)
  await expect(mateDialog(page).getByTestId('mate-limits')).toHaveAttribute('aria-checked', 'true')
  await expect(mateDialog(page).getByRole('button', { name: /^Rotation min, 0 °/ })).toBeVisible()
  await expect(mateDialog(page).getByRole('button', { name: /^Rotation max, 90 °/ })).toBeVisible()

  // Limits off sends nulls: both rows go and the held mark with them
  await mateDialog(page).getByTestId('mate-limits').click()
  await expect(mateDialog(page).locator('[data-limit]')).toHaveCount(0)
  await mateDialog(page).getByRole('button', { name: 'Cancel', exact: true }).click()
  await expect(mateDialog(page)).toHaveCount(0)
})
