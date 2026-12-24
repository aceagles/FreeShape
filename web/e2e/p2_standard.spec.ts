import { expect, test } from '@playwright/test'
import type { Page } from '@playwright/test'
import { openApp } from './support/app.ts'
import { closeAll } from './support/docs.ts'

// Browser Parity P2, card I2.7: the Insert panel's Standard parts pane on an Assembly of its own. A new Assembly tab in the
// Hinge Document (the spec builds its own; the edits stay in the server's memory and the next openApp throws them away), the
// pane's socket head cap screw at M5 x 16, quantity 1: the Assembly gains one instance whose name names the size.
test.afterEach(async ({ page }) => closeAll(page.request))

const rows = (page: Page) => page.locator('[data-instance-row]')

async function openPane(page: Page): Promise<void> {
  await openApp(page, { document: 'Hinge', model: false })
  await page.getByRole('button', { name: 'Add tab' }).click()
  await page.getByRole('menuitem', { name: /^Assembly$/ }).click()
  await expect(page.getByTestId('instance-list')).toBeAttached()
  await expect(rows(page)).toHaveCount(0)
  await page.locator('[data-strip="assembly"] [data-tool="insert"]').click()
  await expect(page.getByTestId('insert-panel')).toBeVisible()
  await page.locator('[data-insert-source="Standard parts"]').click()
  await expect(page.getByTestId('standard-pane')).toBeVisible()
}

test('Standard parts: a socket head cap screw M5 x 16, quantity 1, Insert gives one instance named for its size', async ({ page }) => {
  await openPane(page)
  await page.locator('[data-std-type="sp:fasteners/iso4762"]').click()
  await expect(page.locator('[data-std-type="sp:fasteners/iso4762"]')).toHaveAttribute('aria-current', 'true')
  await page.locator('[data-std-field="size"]').click()
  await page.locator('[data-std-option="M5"]').click()
  await expect(page.locator('[data-std-field="size"]')).toContainText('M5')
  await page.locator('[data-std-field="length"]').click()
  await page.locator('[data-std-option="16"]').click()
  await expect(page.locator('[data-std-field="length"]')).toContainText('16 mm')
  await expect(page.locator('[data-std-field="quantity"]')).toContainText('1')
  await page.locator('[data-std-insert]').click()
  await expect(page.getByTestId('insert-said')).toContainText('M5')
  await expect(rows(page)).toHaveCount(1)
  await expect(rows(page).first()).toContainText('M5')
})

test('the quantity comes from the pad: 3 gives three instances', async ({ page }) => {
  await openPane(page)
  await page.locator('[data-std-field="quantity"]').click()
  const pad = page.getByTestId('pad')
  await expect(pad).toBeVisible()
  await pad.getByRole('button', { name: '3', exact: true }).click()
  await pad.getByRole('button', { name: 'Enter', exact: true }).click()
  await expect(page.locator('[data-std-field="quantity"]')).toContainText('3')
  await page.locator('[data-std-insert]').click()
  await expect(rows(page)).toHaveCount(3)
})
