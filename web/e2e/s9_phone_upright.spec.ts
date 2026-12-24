import { expect, test } from '@playwright/test'
import type { Locator, Page } from '@playwright/test'
import { openApp } from './support/app.ts'
import { closeAll } from './support/docs.ts'
import { featureRow } from './support/features.ts'
import { openNewSketch } from './support/sketch.ts'

// FS-78: a phone held upright (Tablet mode, under 600 px wide and taller than wide). The left column is a drawer over
// the view, the top bar and the sketch strip are two rows, and a dialog still has the column in the row. No browser
// emulates env(safe-area-inset-*), so these tests set the custom properties shell.css reads them through (--safe-*) to
// what an iPhone reports upright: 59 px at the top, 34 px at the foot. What a real phone reports is not tested here.
const INSET = { top: 59, bottom: 34 }
const PANEL = 280

test.afterEach(async ({ page }) => closeAll(page.request))

const setInsets = (page: Page) => page.addStyleTag({ content: `:root{--safe-top:${INSET.top}px;--safe-right:0px;--safe-bottom:${INSET.bottom}px;--safe-left:0px}` })

async function rect(target: Locator): Promise<{ left: number; right: number; top: number; bottom: number }> {
  const b = await target.boundingBox()
  if (!b) throw new Error('not on screen')
  return { left: b.x, right: b.x + b.width, top: b.y, bottom: b.y + b.height }
}
/** Every element of `items` that is drawn lies inside the screen's width and below the status bar. */
async function allOnScreen(items: Locator, width: number): Promise<void> {
  for (const item of await items.all()) {
    if (!(await item.isVisible())) continue
    const r = await rect(item)
    if (r.right - r.left === 0) continue
    expect(r.left, await item.evaluate((e) => e.outerHTML.slice(0, 80))).toBeGreaterThanOrEqual(0)
    expect(r.right, await item.evaluate((e) => e.outerHTML.slice(0, 80))).toBeLessThanOrEqual(width + 0.5)
    expect(r.top).toBeGreaterThanOrEqual(INSET.top)
  }
}

for (const size of [{ width: 402, height: 874 }, { width: 390, height: 844 }]) {
  test.describe(`a phone held upright, ${size.width} x ${size.height}`, () => {
    test.use({ viewport: size })
    const column = (page: Page) => page.getByTestId('left-column')
    const view = (page: Page) => page.getByTestId('shell-viewport')
    const toggle = (page: Page) => page.getByRole('button', { name: 'Feature panel', exact: true })

    test('the view has the whole width; the panel is a drawer the top bar button opens and a tap beside it shuts', async ({ page }) => {
      await openApp(page, { document: 'Hinge' })
      await setInsets(page)
      await expect(page.getByTestId('shell')).toHaveAttribute('data-phone', 'upright')
      await expect(column(page)).toBeHidden()
      await expect.poll(async () => await rect(view(page))).toMatchObject({ left: 0, right: size.width, bottom: size.height })
      const shut = await rect(view(page))

      // the top bar: everything in it is on the screen, in two rows, with both tabs' names whole
      await allOnScreen(page.locator('.top-bar > *'), size.width)
      const tabs = page.locator('.top-bar-tabs .tab-button')
      await expect(tabs).toHaveText(['hinge_parts', 'hinge'])
      const strip = await rect(page.locator('.top-bar-tabs'))
      for (const tab of await tabs.all()) expect((await rect(tab)).right).toBeLessThanOrEqual(strip.right + 0.5)
      expect((await rect(toggle(page))).top).toBeGreaterThan((await rect(page.getByRole('button', { name: 'Back to Documents' }))).bottom - 1)
      await expect(page.getByTestId('document-name')).toHaveText('Hinge')
      // the tool strip and the view's corners: on the screen, the chip clear of the view cube
      await allOnScreen(page.locator('.tool-strip > .strip-button'), size.width)
      const chip = await rect(page.locator('.selection-chip'))
      const cube = await rect(page.locator('.viewport-cube-slot'))
      expect(chip.right).toBeLessThanOrEqual(size.width)
      expect(cube.top).toBeGreaterThanOrEqual(chip.bottom)
      expect(cube.right).toBeLessThanOrEqual(size.width)

      // open: the drawer lies over the view, which keeps its box
      await expect(toggle(page)).toHaveAttribute('aria-expanded', 'false')
      await toggle(page).tap()
      await expect(column(page)).toBeVisible()
      await expect(toggle(page)).toHaveAttribute('aria-expanded', 'true')
      const drawer = await rect(column(page))
      expect(drawer).toMatchObject({ left: 0, right: PANEL, top: shut.top, bottom: size.height })
      expect(await rect(view(page))).toEqual(shut)
      await expect(featureRow(page, 'Extrude 1')).toBeVisible()
      // the last row ends above the home indicator
      expect((await rect(page.locator('.left-column .panel'))).bottom).toBeLessThanOrEqual(size.height - INSET.bottom)
      // a row can be tapped: the drawer is over the scrim, and stays open
      await featureRow(page, 'Extrude 1').tap()
      await expect(page.getByTestId('feature-panel')).not.toHaveAttribute('data-selected-feature', '')
      await expect(page.getByTestId('feature-panel')).toHaveAttribute('data-selected-feature', /.+/)
      await expect(column(page)).toBeVisible()

      // a tap beside the drawer shuts it
      await page.touchscreen.tap(PANEL + (size.width - PANEL) / 2, (drawer.top + drawer.bottom) / 2)
      await expect(column(page)).toBeHidden()
      await expect(page.getByTestId('drawer-scrim')).toHaveCount(0)
      expect(await rect(view(page))).toEqual(shut)

      // the button shuts it too, and so does the panel's own Collapse button
      await toggle(page).tap()
      await expect(column(page)).toBeVisible()
      await toggle(page).tap()
      await expect(column(page)).toBeHidden()
      await toggle(page).tap()
      await page.getByRole('button', { name: 'Collapse feature panel' }).tap()
      await expect(column(page)).toBeHidden()
    })

    test('a sketch: every tool, Cancel and Done are on the screen, and the Draw list is whole', async ({ page }) => {
      await openApp(page)
      await setInsets(page)
      await openNewSketch(page, 'Top')
      const bar = page.locator('[data-strip="sketch"]')
      await allOnScreen(bar.locator('.strip-button'), size.width)
      await allOnScreen(page.getByTestId('sketch-bar').locator('button'), size.width)
      // no label is cut short
      for (const label of await bar.locator(':scope > .strip-button .strip-label').all()) {
        expect(await label.evaluate((e) => e.scrollWidth <= e.clientWidth), await label.textContent() ?? '').toBe(true)
      }
      // the view starts under the strip's second row, and the sketch chip and the Constraints button are on the screen
      const done = page.getByTestId('sketch-done')
      expect((await rect(view(page))).top).toBeGreaterThanOrEqual((await rect(done)).bottom)
      await allOnScreen(page.locator('.chip-slot > *'), size.width)
      await allOnScreen(page.locator('.sketch-view-options'), size.width)
      expect((await rect(page.locator('.sketch-view-options'))).top).toBeGreaterThanOrEqual((await rect(page.locator('.viewport-cube-slot'))).bottom)

      // the Draw list: inside the screen, every row reachable (the list scrolls when it is taller than the room)
      await bar.getByRole('button', { name: 'Draw' }).click()
      const list = page.getByRole('menu', { name: 'Draw' })
      await expect(list).toBeVisible()
      const box = await rect(list)
      expect(box.left).toBeGreaterThanOrEqual(0)
      expect(box.right).toBeLessThanOrEqual(size.width)
      expect(box.bottom).toBeLessThanOrEqual(size.height - INSET.bottom)
      const last = list.getByRole('menuitem', { name: 'Circular pattern' })
      await last.scrollIntoViewIfNeeded()
      const row = await rect(last)
      expect(row.right).toBeLessThanOrEqual(box.right)
      expect(row.bottom).toBeLessThanOrEqual(box.bottom + 0.5)
      await list.getByRole('menuitem', { name: 'Line', exact: true }).scrollIntoViewIfNeeded()
      await list.getByRole('menuitem', { name: 'Line', exact: true }).click()
      await expect(bar.getByRole('button', { name: 'Draw' })).toHaveAttribute('data-active', '')

      // Cancel leaves the sketch (nothing was drawn, so it asks nothing)
      await page.getByTestId('sketch-cancel').tap()
      await expect(bar).toHaveCount(0)
      await expect(column(page)).toBeHidden()
    })

    test('a feature dialog has the column in the row, its pad above the home indicator; closed, the view has the width again', async ({ page }) => {
      await openApp(page)
      await setInsets(page)
      await toggle(page).tap()
      await featureRow(page, 'Extrude 1').dblclick()
      const dialog = page.getByRole('dialog', { name: 'Extrude 1' })
      await expect(dialog).toBeVisible()
      await expect(page.getByTestId('pad')).toBeVisible()
      // in the row: no drawer, no scrim, the view beside the column and still on the screen
      await expect(column(page)).not.toHaveAttribute('data-drawer')
      await expect(page.getByTestId('drawer-scrim')).toHaveCount(0)
      await expect(toggle(page)).toBeDisabled()
      await expect.poll(async () => await rect(view(page))).toMatchObject({ left: PANEL, right: size.width })
      const box = await rect(dialog)
      expect(box).toMatchObject({ left: 0, right: PANEL - 1 })
      expect(box.bottom).toBe(size.height - INSET.bottom)
      // Cancel, Accept and every key of the pad are inside the dialog
      for (const b of await dialog.getByRole('button').all()) {
        if (!(await b.isVisible())) continue
        const r = await rect(b)
        expect(r.left).toBeGreaterThanOrEqual(0)
        expect(r.right).toBeLessThanOrEqual(PANEL)
      }
      for (const b of await page.getByTestId('pad').getByRole('button').all()) expect((await rect(b)).bottom).toBeLessThanOrEqual(size.height - INSET.bottom)
      await allOnScreen(page.locator('.dialog-header button'), size.width)

      await page.locator('.dialog-header').getByRole('button', { name: 'Cancel', exact: true }).tap()
      await expect(dialog).toHaveCount(0)
      await expect(column(page)).toBeHidden()
      await expect.poll(async () => await rect(view(page))).toMatchObject({ left: 0, right: size.width })
      await expect(toggle(page)).toBeEnabled()
    })
  })
}

test('a phone on its side (874 x 402) and a tablet (1024 x 768) have no drawer: the column is in the row', async ({ page }) => {
  await openApp(page, { document: 'Hinge' })
  for (const size of [{ width: 1024, height: 768 }, { width: 874, height: 402 }]) {
    await page.setViewportSize(size)
    await expect(page.getByTestId('shell')).not.toHaveAttribute('data-phone')
    await expect(page.getByTestId('panel-toggle')).toHaveCount(0)
    await expect(page.getByTestId('left-column')).toBeVisible()
    await expect.poll(async () => await rect(page.getByTestId('left-column'))).toMatchObject({ left: 0, right: PANEL })
    await expect.poll(async () => (await rect(page.getByTestId('shell-viewport'))).left).toBe(PANEL)
    await expect.poll(async () => Math.round((await rect(page.locator('.top-bar'))).bottom)).toBe(52)
  }
})
