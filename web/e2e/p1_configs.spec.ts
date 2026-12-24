import { expect, test } from '@playwright/test'
import type { Page } from '@playwright/test'
import { openApp } from './support/app.ts'
import { measureTab } from './support/docs.ts'
import { settledAssembly } from './support/assembly.ts'
import { CONFIG_FIXTURE, dropConfigFixture, makeConfigFixture } from './support/configs.ts'
import { settled } from './support/viewport.ts'

// Browser Parity P1, card I1.6: the active-configuration picker in the top bar. The spec builds its own Document with a
// Variable w and an Extrude of depth #w, and configurations A (w = 10) and B (w = 30). Choosing B sends set_active_config; the
// part is then 30 mm tall, and the picker shows B after a reload, because it follows the outputs and keeps no copy.

test.beforeEach(async ({ request }) => makeConfigFixture(request))
test.afterEach(async ({ request }) => dropConfigFixture(request))

/** The height (z extent) of the drawn model, mm, from the test hook. */
async function height(page: Page): Promise<number> {
  await settled(page)
  const b = await page.evaluate(() => window.__freeshapeViewport!.modelBounds())
  return b === null ? NaN : b.hi[2]! - b.lo[2]!
}

test('choosing configuration B makes the part 30 mm tall and the picker shows B after a reload', async ({ page }) => {
  await openApp(page, { document: CONFIG_FIXTURE })
  const picker = page.getByTestId('config-picker')
  await expect(picker).toHaveAttribute('aria-label', 'Configuration: A')
  await expect.poll(() => height(page)).toBeCloseTo(10, 3)

  await picker.click()
  await page.getByRole('menuitemradio', { name: 'B' }).click()
  await expect(picker).toHaveAttribute('aria-label', 'Configuration: B')
  await expect.poll(() => height(page)).toBeCloseTo(30, 3)

  await page.reload()
  await expect(page.getByTestId('shell')).toBeVisible({ timeout: 30_000 })
  await expect(page.getByTestId('config-picker')).toHaveAttribute('aria-label', 'Configuration: B')
  await expect.poll(() => height(page)).toBeCloseTo(30, 3)
})

// Card I1.9: the Insert panel and the Derived dialog choose a configuration. B is 30 mm tall, A 10 mm.

test('inserting the configured part with configuration B puts B\'s box in the Assembly', async ({ page }) => {
  await openApp(page, { document: CONFIG_FIXTURE, model: false })
  await page.getByRole('button', { name: 'Add tab' }).click()
  await page.getByRole('menuitem', { name: /^Assembly$/ }).click()
  await expect(page.getByTestId('assembly-panel')).toBeVisible()
  await page.locator('[data-strip="assembly"] [data-tool="insert"]').click()
  await expect(page.getByTestId('insert-panel')).toBeVisible()
  await expect(page.getByTestId('insert-config')).toHaveCount(0) // no Part Studio chosen yet
  await page.locator('[data-picker-studio]').first().click()
  const choice = page.getByTestId('insert-config')
  await expect(choice).toBeVisible()
  await expect(choice.getByRole('radio', { name: 'Active (A)' })).toHaveAttribute('aria-checked', 'true')
  await choice.getByRole('radio', { name: 'B', exact: true }).click()
  await page.locator('[data-insert-go]').click()
  await expect(page.getByTestId('insert-said')).toContainText('(B)')
  await expect(page.locator('[data-instance-row]')).toHaveCount(1)
  await expect
    .poll(async () => {
      const a = await settledAssembly(page)
      const id = Object.keys(a.placements)[0]
      const b = id === undefined ? null : await page.evaluate((i) => window.__freeshapeAssembly!.boundsOf(i), id)
      return b === null ? NaN : b.hi[2]! - b.lo[2]!
    })
    .toBeCloseTo(30, 3)
})

test('a Derived with configuration B in another Part Studio builds B\'s shape', async ({ page, request }) => {
  await openApp(page, { document: CONFIG_FIXTURE })
  await page.getByRole('button', { name: 'Add tab' }).click()
  await page.getByRole('menuitem', { name: /^Part Studio$/ }).click()
  await expect(page.locator('.tab-button[data-kind="studio"]')).toHaveCount(2)
  await expect(page.locator('.tab-button[data-kind="studio"]').last()).toHaveAttribute('aria-current', 'page')
  await page.locator('.tool-strip').getByRole('button', { name: /^Create/ }).click()
  await page.getByRole('menuitem', { name: /^Derived/ }).click()
  const d = page.getByRole('dialog', { name: /^Derived/ })
  await expect(d).toBeVisible()
  await d.locator('[data-picker-studio="T1"]').click()
  const choice = d.getByRole('radiogroup', { name: 'Configuration' })
  await expect(choice.getByRole('radio', { name: 'Active configuration' })).toHaveAttribute('aria-checked', 'true')
  await choice.getByRole('radio', { name: 'B', exact: true }).click()
  await expect(choice.getByRole('radio', { name: 'B', exact: true })).toHaveAttribute('aria-checked', 'true')
  await d.getByRole('checkbox').first().click()
  await page.locator('.dialog-header').getByRole('button', { name: 'Accept', exact: true }).click()
  await expect(d).toHaveCount(0)
  await expect
    .poll(async () => {
      const tabs = await measureTab(request, CONFIG_FIXTURE, 'T2')
      return tabs[0]?.volume ?? 0
    })
    .toBeCloseTo(40 * 25 * 30, 1)
})
