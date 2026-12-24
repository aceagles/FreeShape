import type { Page } from '@playwright/test'
import { expect, test } from '@playwright/test'
import { openApp } from './support/app.ts'
import { closeAll } from './support/docs.ts'
import { featureRow } from './support/features.ts'
import { desktopMode } from './support/mode.ts'
import { readViewport } from './support/viewport.ts'

// Slice S5, FS-78: a feature that takes material away is drawn while its dialog is open as the desktop draws a cut (#57): the
// server's preview carries the material it removes (StudioOutputs.removed), the view draws that as a red ghost, the base part
// it cuts see-through, and the result solid (picking the base is covered by src/viewport/cutGhost.test.ts). On the bracket: its Slot cut (Extrude Remove,
// Through all) and its Hole 1. Cancel takes the ghost away. Both modes; every check polls the page.

test.afterEach(async ({ page }) => closeAll(page.request))

const cutLook = async (page: Page) => {
  const v = await readViewport(page)
  return { cut: v.cutParts, removed: v.removedTriangles > 0, ghost: v.ghostParts }
}

async function previewOf(page: Page, name: string): Promise<void> {
  await openApp(page)
  await featureRow(page, name).dblclick()
  await expect(page.getByRole('dialog', { name })).toBeVisible()
  await expect.poll(() => cutLook(page), { timeout: 20_000 }).toEqual({ cut: 1, removed: true, ghost: 1 })
  await page.locator('.dialog-header').getByRole('button', { name: 'Cancel', exact: true }).click()
  await expect(page.getByRole('dialog')).toHaveCount(0)
  await expect.poll(() => cutLook(page)).toEqual({ cut: 0, removed: false, ghost: 0 })
}

for (const mode of ['tablet', 'desktop'] as const) {
  test.describe(mode, () => {
    if (mode === 'desktop') test.use(desktopMode)
    test('the Slot cut (Extrude Remove) shows the slot it removes in red over its see-through part', async ({ page }) => {
      await previewOf(page, 'Slot cut')
    })
    test('Hole 1 shows the holes it removes in red over its see-through part', async ({ page }) => {
      await previewOf(page, 'Hole 1')
    })
  })
}

test('an Extrude that adds material draws no red ghost and fades nothing', async ({ page }) => {
  await openApp(page)
  await featureRow(page, 'Extrude 1').dblclick()
  await expect(page.getByRole('dialog', { name: 'Extrude 1' })).toBeVisible()
  await page.getByTestId('pad').getByRole('button', { name: '5', exact: true }).click()
  await page.getByTestId('pad').getByRole('button', { name: '0', exact: true }).click()
  await page.getByTestId('pad').getByRole('button', { name: 'Enter', exact: true }).click()
  await expect.poll(async () => (await readViewport(page)).ghostParts).toBeGreaterThan(0)
  expect(await cutLook(page)).toMatchObject({ cut: 0, removed: false })
})
