import { expect, test } from '@playwright/test'
import type { Page } from '@playwright/test'
import { openApp } from './support/app.ts'
import { closeAll } from './support/docs.ts'
import { dropStandardFixture, makeStandardFixture, openPlateAssembly, pickBothRims } from './support/standard.ts'

// Browser Parity P2, card I2.7: the Insert panel's Standard parts pane on an Assembly of its own. A new Assembly tab in the
// Hinge Document (the spec builds its own; the edits stay in the server's memory and the next openApp throws them away), the
// pane's socket head cap screw at M5 x 16, quantity 1: the Assembly gains one instance whose name names the size.
// Card I2.8: a plate with two 5.5 mm holes, made by the spec; Onto holes picks both rims, the summary says what was found, Insert
// adds a screw and a Mate to each; Edit on one screw sets its length to 20 and its Mates stay.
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

const mates = (page: Page) => page.getByTestId('mate-list').locator('li')
const longest = async (page: Page, instance: string): Promise<number> => {
  const b = await page.evaluate((id) => window.__freeshapeAssembly!.boundsOf(id), instance)
  if (b === null) throw new Error(`${instance} is not drawn`)
  return Math.max(...b.hi.map((h, i) => h - b.lo[i]!))
}

test.describe('the plate with two holes', () => {
  test.beforeAll(async ({ request }) => {
    await makeStandardFixture(request)
  })
  test.afterAll(async ({ request }) => dropStandardFixture(request))

  test('Onto holes: two rims picked say 2 holes, M5; Insert adds 2 instances and 2 Mates; Edit one to length 20 grows it 4 mm and keeps the Mates', async ({ page }) => {
    await openPlateAssembly(page)
    await page.locator('[data-strip="assembly"] [data-tool="insert"]').click()
    await page.locator('[data-insert-source="Standard parts"]').click()
    await expect(page.getByTestId('standard-pane')).toBeVisible()
    await page.locator('[data-std-type="sp:fasteners/iso4762"]').click()
    await page.locator('[data-std-onto]').click()
    await expect(page.locator('[data-std-onto]')).toHaveAttribute('aria-pressed', 'true')
    await expect(page.getByTestId('standard-summary')).toContainText('Pick hole')
    await expect(page.locator('[data-std-insert]')).toBeDisabled()

    await pickBothRims(page)
    await expect(page.getByTestId('standard-summary')).toHaveText('2 holes, M5')
    await page.locator('[data-std-field="length"]').click()
    await page.locator('[data-std-option="16"]').click()
    await expect(page.locator('[data-std-field="length"]')).toContainText('16 mm')
    await expect(page.locator('[data-std-insert]')).toBeEnabled()
    await page.locator('[data-std-insert]').click()
    await expect(rows(page)).toHaveCount(3)
    await expect(mates(page)).toHaveCount(2)
    await expect(page.getByTestId('insert-said')).toContainText('2 holes')
    await expect(page.getByTestId('standard-summary')).toContainText('Pick hole')      // the picks are spent

    // close the panel, select the first screw: Edit offers its size and length
    await page.locator('[data-strip="assembly"] [data-tool="insert"]').click()
    await expect(page.getByTestId('insert-panel')).toHaveCount(0)
    await expect(page.locator('[data-std-edit]')).toHaveCount(0)
    await page.locator('[data-instance="I2"]').click()
    const before = await longest(page, 'I2')
    await page.locator('[data-std-edit]').click()
    await expect(page.getByTestId('standard-edit')).toBeVisible()
    await expect(page.locator('[data-std-apply]')).toBeDisabled()
    await page.locator('[data-std-field="length"]').click()
    await page.locator('[data-std-option="20"]').click()
    await page.locator('[data-std-apply]').click()
    await expect(page.getByTestId('standard-edit')).toHaveCount(0)
    await expect.poll(async () => Math.round((await longest(page, 'I2')) - before)).toBe(4)
    await expect(mates(page)).toHaveCount(2)
    await expect(rows(page)).toHaveCount(3)
  })
})
