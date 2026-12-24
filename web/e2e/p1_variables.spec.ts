import type { Page } from '@playwright/test'
import { expect, test } from '@playwright/test'
import { openApp } from './support/app.ts'
import { closeAll } from './support/docs.ts'
import { dragRollbackTo, featureMenu } from './support/features.ts'
import { readViewport } from './support/viewport.ts'

// Browser Parity P1, card I1.1: the Variable button starts the variable feature (a Name row and an expression row typed
// on the pad), and the defined-variables panel beside the feature panel lists what the Part Studio defines. Tablet mode,
// 1024 x 768, touch, on the Bracket. The spec makes its own Variable and edits its own Extrude, and every Document is
// thrown away afterwards, so it shares the served copy with the other p1 specs.

test.afterEach(async ({ page }) => closeAll(page.request))

const pad = (page: Page, ...keys: string[]) => keys.reduce((p, k) => p.then(() => page.getByTestId('pad').getByRole('button', { name: k, exact: true }).click()), Promise.resolve())
const header = (page: Page, name: string) => page.locator('.dialog-header').getByRole('button', { name, exact: true })
const sizes = async (page: Page): Promise<number[]> => Object.values((await readViewport(page)).partSizes)[0] ?? []

test('a Variable w = 20 sets an Extrude depth through #w; the panel lists it; 25 moves the part', async ({ page }) => {
  await openApp(page)
  const before = await sizes(page)
  expect(before).toHaveLength(3)
  await expect(page.getByTestId('variables-panel').getByText('No variables yet')).toBeVisible()

  // the new Variable goes in at the rollback bar: put the bar above the first feature, so every feature sees it
  await dragRollbackTo(page, /^Bracket profile$/)
  await page.locator('.tool-strip').getByRole('button', { name: /^Create/ }).click()
  await page.getByRole('menuitem', { name: /^Variable/ }).click()
  const dialog = page.getByRole('dialog', { name: /Variable/ })
  await expect(dialog).toBeVisible()
  await dialog.getByRole('button', { name: /^Name/ }).click()
  await page.getByRole('textbox').fill('w')
  await page.getByRole('button', { name: 'Done', exact: true }).click()
  await dialog.getByRole('button', { name: /^Value/ }).click()
  await expect(page.getByTestId('pad')).toBeVisible()
  await pad(page, '2', '0', 'Enter')
  await header(page, 'Accept').click()
  await expect(page.getByRole('dialog')).toHaveCount(0)
  await dragRollbackTo(page, null)

  const panel = page.getByTestId('variables-panel')
  await expect(panel.locator('.variables-row')).toHaveText(['#w20'])

  // an Extrude's depth takes #w by a tap on the panel row while the pad is open
  await featureMenu(page, 'Extrude 1', 'Edit')
  await expect(page.getByTestId('pad-field')).toContainText('40')
  await panel.getByRole('button', { name: /#w/ }).click()
  await expect(page.getByTestId('pad-field')).toHaveText('#w')
  await pad(page, 'Enter')
  await header(page, 'Accept').click()
  await expect(page.getByRole('dialog')).toHaveCount(0)
  await expect.poll(async () => (await sizes(page)).some((x, i) => Math.abs(x - 20) < 1e-3 && Math.abs(before[i]! - 40) < 1e-3)).toBe(true)

  // the Variable edited to 25 reaches the part and the panel
  await featureMenu(page, /^#?w\b/, 'Edit')
  await page.getByRole('dialog').getByRole('button', { name: /^Value/ }).click()
  await pad(page, '2', '5', 'Enter')
  await header(page, 'Accept').click()
  await expect(page.getByRole('dialog')).toHaveCount(0)
  await expect(panel.locator('.variables-row')).toHaveText(['#w25'])
  await expect.poll(async () => (await sizes(page)).some((x, i) => Math.abs(x - 25) < 1e-3 && Math.abs(before[i]! - 40) < 1e-3)).toBe(true)
})
