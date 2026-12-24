import { expect, test } from '@playwright/test'
import { openApp } from './support/app.ts'
import { closeAll } from './support/docs.ts'

// Browser Parity P1, card I1.2: the add-tab menu makes a Variable Studio and a Drawing. The Variable Studio draws an
// empty read-only table, not the "not drawn here yet" line; a Drawing still says "Drawings are not drawn here yet."
// (until I4.2). Tablet mode, 1024 x 768, touch: the add-tab menu is the Popover of the top bar's tab strip.

test.afterEach(async ({ page }) => closeAll(page.request))

test('a Variable Studio is added from the tab menu and shows an empty table; a Drawing says it is not drawn yet', async ({ page }) => {
  await openApp(page)
  const tabs = page.locator('.tab-button')
  const before = await tabs.count()

  await page.getByRole('button', { name: 'Add tab' }).click()
  await page.getByRole('menuitem', { name: 'Variable Studio' }).click()
  await expect(tabs).toHaveCount(before + 1)
  await expect(tabs.last()).toHaveAttribute('aria-current', 'page')
  await expect(page.getByTestId('variables-table')).toBeVisible()
  await expect(page.getByRole('columnheader')).toHaveText(['Name', 'Expression', 'Value', 'Error'])
  await expect(page.getByTestId('variables-row')).toHaveCount(0)
  await expect(page.getByText('Variable Studios are not drawn here yet.')).toHaveCount(0)

  await page.getByRole('button', { name: 'Add tab' }).click()
  await page.getByRole('menuitem', { name: 'Drawing' }).click()
  await expect(tabs).toHaveCount(before + 2)
  await expect(tabs.last()).toHaveAttribute('aria-current', 'page')
  await expect(page.getByTestId('viewport-empty')).toHaveText('Drawings are not drawn here yet.')
  await expect(page.getByTestId('variables-table')).toHaveCount(0)
})
