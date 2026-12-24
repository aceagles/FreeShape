import { expect, test } from '@playwright/test'
import type { Page } from '@playwright/test'
import { openApp } from './support/app.ts'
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
