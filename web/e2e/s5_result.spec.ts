import type { Locator, Page } from '@playwright/test'
import { expect, test } from '@playwright/test'
import { openApp } from './support/app.ts'
import { closeAll, idOf, measureTab } from './support/docs.ts'
import { featureMenu, featureRow } from './support/features.ts'
import { desktopMode } from './support/mode.ts'
import { readViewport } from './support/viewport.ts'

// FS-78: Result on an Extrude of a solid, in the real client against `freeshape serve`. The Bracket's Slot cut is an
// Extrude that removes. Set to Add and accepted, the slot is filled; set back to Remove, the dialog shows no error, the
// preview follows, Accept cuts the slot again and the feature reopens as Remove. The server once refused Remove and
// Intersect here ("values.op: not one of the options"), which the dialog showed as a red banner.

test.afterEach(async ({ page }) => closeAll(page.request))

const SLOT = 'Slot cut'
const revisionOnServer = async (page: Page): Promise<number> => {
  const id = await idOf(page.request, 'Bracket')
  return ((await (await page.request.get(`/documents/${id}/tabs`)).json()).tabs as Array<{ revision: number }>)[0]!.revision
}
const volume = async (page: Page): Promise<number> => (await measureTab(page.request, 'Bracket')).reduce((sum, p) => sum + p.volume, 0)
const dialog = (page: Page): Locator => page.getByRole('dialog', { name: SLOT })
const result = (page: Page, option: string): Locator => dialog(page).getByRole('radio', { name: option, exact: true })

/** Tap a Result option: it is taken (no banner, no message on the row), the preview follows, and nothing is committed. */
async function choose(page: Page, option: string): Promise<void> {
  const before = (await readViewport(page)).preview ?? 0
  const rev = await revisionOnServer(page)
  await result(page, option).click()
  await expect(result(page, option)).toHaveAttribute('aria-checked', 'true')
  await page.waitForFunction((n) => (window.__freeshapeViewport?.preview ?? 0) > n, before)
  await expect(result(page, option)).toHaveAttribute('aria-checked', 'true')
  await expect(page.getByTestId('dialog-problem')).toHaveCount(0)
  await expect(page.getByTestId('preview-error')).toHaveCount(0)
  await expect(dialog(page).getByRole('alert')).toHaveCount(0)
  await expect(dialog(page).locator('.dlg-message')).toHaveCount(0)
  expect(await revisionOnServer(page)).toBe(rev)
}

async function accept(page: Page): Promise<void> {
  const rev = await revisionOnServer(page)
  await page.locator('.dialog-header').getByRole('button', { name: 'Accept', exact: true }).click()
  await expect(page.getByRole('dialog')).toHaveCount(0)
  await page.waitForFunction((r) => (window.__freeshapeViewport?.revision ?? 0) > r && window.__freeshapeViewport?.preview === null, rev)
  expect(await revisionOnServer(page)).toBeGreaterThan(rev)
}

async function removeCutsTheSlotAgain(page: Page, edit: () => Promise<void>): Promise<void> {
  await openApp(page)
  const cut = await volume(page)
  await edit()
  await expect(result(page, 'Remove')).toHaveAttribute('aria-checked', 'true')
  await expect(dialog(page).getByRole('radiogroup', { name: 'Result' }).getByRole('radio')).toHaveText(['New', 'Add', 'Remove', 'Intersect'])
  await choose(page, 'Add')
  await accept(page)
  const filled = await volume(page)
  expect(filled).toBeGreaterThan(cut + 1)

  await edit()
  await expect(result(page, 'Add')).toHaveAttribute('aria-checked', 'true')
  await choose(page, 'Remove')
  await accept(page)
  expect(await volume(page)).toBeCloseTo(cut, 3)

  await edit()
  await expect(result(page, 'Remove')).toHaveAttribute('aria-checked', 'true')
  await choose(page, 'Intersect')
  await page.locator('.dialog-header').getByRole('button', { name: 'Cancel', exact: true }).click()
  await expect(page.getByRole('dialog')).toHaveCount(0)
}

test('Tablet: Remove on an Extrude of a solid shows no error, previews, and Accept cuts the part', async ({ page }) => {
  await removeCutsTheSlotAgain(page, async () => {
    await featureMenu(page, SLOT, 'Edit')
    await expect(dialog(page)).toBeVisible()
  })
})

test.describe('Desktop mode', () => {
  test.use({ ...desktopMode, viewport: { width: 1440, height: 900 } })

  test('Remove on an Extrude of a solid shows no error, previews, and Accept cuts the part', async ({ page }) => {
    await removeCutsTheSlotAgain(page, async () => {
      await featureRow(page, SLOT).dblclick()
      await expect(dialog(page)).toBeVisible()
    })
  })
})
