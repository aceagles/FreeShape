import { expect, test } from '@playwright/test'
import type { Page } from '@playwright/test'
import { openApp } from './support/app.ts'
import { closeAll } from './support/docs.ts'
import { desktopMode } from './support/mode.ts'
import { readViewport } from './support/viewport.ts'

// Slice S9, FS-78 defect 1: in Desktop mode the Origin rows (Top, Front, Right) of the feature list select their plane as a
// click on it in the view does (the desktop's `_tree_plane_clicked`). With nothing open the plane becomes the selection, so
// Shift+S or the Sketch tool sketches on it. (With a dialog open the plane goes to the active field when the field takes
// planes, as a view click does; no field takes a plane yet, because the refs route has no plane pick: see the unit test.)
test.use({ ...desktopMode, viewport: { width: 1440, height: 900 } })
test.afterEach(async ({ page }) => closeAll(page.request))

const originRow = (page: Page, name: string) => page.locator(`[data-origin="${name}"]`)
const selected = async (page: Page) => (await readViewport(page)).selection.items.map((s) => `${s.kind}:${s.key}`)

test('a click on the Top row selects the Top plane and Shift+S opens a sketch on it', async ({ page }) => {
  await openApp(page)
  // with nothing selected a sketch would start on Right here (the plane kept from the last new sketch): Top comes from the selection
  await page.evaluate(() => window.localStorage.setItem('freeshape.sketch.plane', 'Right'))
  expect(await page.getByTestId('shell').getAttribute('data-mode')).toBe('desktop')
  await originRow(page, 'Top').click()
  await expect.poll(() => selected(page)).toEqual(['plane:Top'])
  await expect(originRow(page, 'Top')).toHaveAttribute('aria-current', 'true')
  // another row replaces it, as in the desktop's list
  await originRow(page, 'Right').click()
  await expect.poll(() => selected(page)).toEqual(['plane:Right'])
  await expect(originRow(page, 'Top')).not.toHaveAttribute('aria-current', 'true')
  await originRow(page, 'Top').click()
  await expect.poll(() => selected(page)).toEqual(['plane:Top'])

  await page.keyboard.press('Shift+S')
  await expect(page.locator('[data-strip="sketch"]')).toBeVisible({ timeout: 20_000 })
  // the sketch opened on the selected plane: its plane selector says so
  await expect(page.getByRole('radiogroup', { name: 'Sketch plane' }).getByRole('radio', { name: 'Top', exact: true })).toHaveAttribute('aria-checked', 'true')
})

test('a click on the Front row, then the Sketch tool, opens a sketch on Front, not on the default plane', async ({ page }) => {
  await openApp(page)
  await originRow(page, 'Front').click()
  await expect.poll(() => selected(page)).toEqual(['plane:Front'])
  await page.locator('[data-tool="sketch"]').first().click()
  await expect(page.locator('[data-strip="sketch"]')).toBeVisible({ timeout: 20_000 })
  // on Front, the selected plane, not on the plane a sketch starts on with nothing selected
  await expect(page.getByRole('radiogroup', { name: 'Sketch plane' }).getByRole('radio', { name: 'Front', exact: true })).toHaveAttribute('aria-checked', 'true')
})
