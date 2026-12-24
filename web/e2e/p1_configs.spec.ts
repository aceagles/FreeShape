import { expect, test } from '@playwright/test'
import type { Page } from '@playwright/test'
import { openApp } from './support/app.ts'
import { CONFIG_FIXTURE, CONFIG_TABLE_FIXTURE, dropConfigFixture, dropConfigTableFixture, makeConfigFixture, makeConfigTableFixture } from './support/configs.ts'
import { measureTab } from './support/docs.ts'
import { desktopMode } from './support/mode.ts'
import { settledAssembly } from './support/assembly.ts'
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

// Card I1.7: the Configurations table dialog (Desktop toolbar). From a Part Studio with Variable w and a Fillet, the dialog makes
// A (w = 10) and B (w = 30, Fillet 1 suppressed); after Accept the picker lists both, A's part has the fillet face and B's does not.
test.describe('the Configurations table', () => {
  test.use({ ...desktopMode, viewport: { width: 1440, height: 900 } })
  test.beforeEach(async ({ request }) => makeConfigTableFixture(request))
  test.afterEach(async ({ request }) => dropConfigTableFixture(request))

  const faces = async (request: Parameters<typeof measureTab>[0]) => (await measureTab(request, CONFIG_TABLE_FIXTURE))[0]!.faces

  test('A (w = 10) and B (w = 30, Fillet 1 suppressed) from the table; B has no fillet face', async ({ page, request }) => {
    await openApp(page, { document: CONFIG_TABLE_FIXTURE })
    await expect(page.getByTestId('config-picker')).toHaveCount(0)
    await page.locator('[data-tool="configs"]').click()
    const table = page.getByTestId('config-table')
    await expect(table).toBeVisible()

    await page.getByTestId('config-add-row').click()
    await page.getByTestId('config-name-0').fill('A')
    await page.getByTestId('config-add-column').click()
    await expect(page.getByTestId('config-column-0')).toHaveValue('w')
    await page.getByTestId('config-cell-0-w').click()
    await page.getByTestId('config-pad').waitFor()
    await page.keyboard.type('10')
    await page.keyboard.press('Enter')
    await expect(page.getByTestId('config-cell-0-w')).toHaveText('10')

    await page.getByTestId('config-add-row').click()
    await page.getByTestId('config-name-1').fill('B')
    await page.getByTestId('config-cell-1-w').click()
    await page.keyboard.type('30')
    await page.keyboard.press('Enter')
    await expect(page.getByTestId('config-cell-1-w')).toHaveText('30')
    await page.getByRole('checkbox', { name: 'Suppress Fillet 1 in B' }).check()
    await page.getByRole('button', { name: 'Accept' }).click()
    await expect(table).toHaveCount(0)

    const picker = page.getByTestId('config-picker')
    await expect(picker).toHaveAttribute('aria-label', 'Configuration: A')
    await picker.click()
    await expect(page.getByRole('menuitemradio')).toHaveText(['A', 'B'])
    await expect.poll(() => faces(request)).toBe(7)

    await page.getByRole('menuitemradio', { name: 'B' }).click()
    await expect(picker).toHaveAttribute('aria-label', 'Configuration: B')
    await expect.poll(() => faces(request), 'B suppresses the Fillet: a plain box, 6 faces').toBe(6)
    await expect.poll(() => height(page)).toBeCloseTo(30, 3)
  })

  test('Cancel sends nothing', async ({ page }) => {
    await openApp(page, { document: CONFIG_TABLE_FIXTURE })
    await page.locator('[data-tool="configs"]').click()
    await page.getByTestId('config-add-row').click()
    await page.getByRole('button', { name: 'Cancel' }).click()
    await expect(page.getByTestId('config-table')).toHaveCount(0)
    await expect(page.getByTestId('config-picker')).toHaveCount(0)
  })
})

// The same dialog through the Tablet strip (1024 x 768, touch): Create group > Configurations; the pad keys are clicked (a key takes its press on pointer down), and the
// pad and the Accept / Cancel buttons stay on screen with the pad open.
test.describe('the Configurations table in Tablet mode', () => {
  test.beforeEach(async ({ request }) => makeConfigTableFixture(request))
  test.afterEach(async ({ request }) => dropConfigTableFixture(request))

  test('the Create group opens it; a cell is typed on the pad keys; Accept saves one configuration', async ({ page }) => {
    await openApp(page, { document: CONFIG_TABLE_FIXTURE })
    await page.locator('.tool-strip').getByRole('button', { name: /^Create/ }).click()
    await page.getByRole('menuitem', { name: /^Configurations/ }).click()
    await expect(page.getByTestId('config-table')).toBeVisible()
    await page.getByTestId('config-add-row').tap()
    await page.getByTestId('config-add-column').tap()
    await page.getByTestId('config-cell-0-w').tap()
    const pad = page.getByTestId('config-pad')
    await expect(pad).toBeVisible()
    await pad.getByRole('button', { name: '2', exact: true }).click()
    await pad.getByRole('button', { name: '5', exact: true }).click()
    // with the pad open, the Accept and Cancel buttons are still on screen
    await expect(page.getByRole('button', { name: 'Accept' })).toBeInViewport()
    await expect(page.getByRole('button', { name: 'Cancel', exact: true }).last()).toBeInViewport()
    await pad.getByRole('button', { name: 'Enter' }).click()
    await expect(page.getByTestId('config-cell-0-w')).toHaveText('25')
    await page.getByRole('button', { name: 'Accept' }).tap()
    await expect(page.getByTestId('config-table')).toHaveCount(0)
    await expect(page.getByTestId('config-picker')).toHaveAttribute('aria-label', 'Configuration: Config 1')
  })
})
