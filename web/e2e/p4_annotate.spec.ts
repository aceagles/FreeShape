import { expect, test } from '@playwright/test'
import type { Page } from '@playwright/test'
import { openApp } from './support/app.ts'
import { closeAll } from './support/docs.ts'
import { penStroke } from './support/pointer.ts'
import type { Point } from './support/pointer.ts'

// Browser Parity P4, card I4.9: a note, a balloon and a parts list are placed on the Bracket's drawing with the pen. The
// note asks for its words in a dialog, the balloon takes a lift on a part and a lift where it goes, the parts list one
// lift for its corner. Tablet mode, 1024 x 768.

test.afterEach(async ({ page }) => closeAll(page.request))

/** An empty A3 landscape drawing of the bracket's first part, open on its sheet. */
async function emptySheet(page: Page): Promise<void> {
  await openApp(page)
  await page.getByRole('button', { name: 'Add tab' }).click()
  await page.getByRole('menuitem', { name: 'Drawing' }).click()
  const dialog = page.getByRole('dialog', { name: 'New drawing' })
  const part = dialog.getByTestId('new-drawing-part')
  await expect(part.locator('option').first()).not.toHaveText('Loading parts…')
  await part.selectOption({ index: 0 })
  await dialog.getByTestId('new-drawing-size').selectOption('A3')
  await dialog.getByTestId('new-drawing-orientation').selectOption('landscape')
  await dialog.getByTestId('new-drawing-layout').uncheck()
  await dialog.getByRole('button', { name: 'Create', exact: true }).click()
  await expect(dialog).toHaveCount(0)
  await expect(page.getByTestId('sheet-view')).toBeVisible()
}

const strip = (page: Page) => page.locator('[data-region="tool-strip"]')

/** The owners on the sheet that are annotations (not the border, not a view) with the number of items each draws. */
const annots = (page: Page) =>
  page.evaluate(() => window.__freeshapeSheet!.counts.filter((c) => c.owner !== null && !/^V/.test(c.owner)).map((c) => ({ owner: c.owner!, items: c.items })))

/** The screen point of paper point `p` (mm), CSS pixels from the sheet canvas's top left. */
async function onPaper(page: Page, p: [number, number]): Promise<Point> {
  const box = (await page.getByTestId('sheet-canvas').boundingBox())!
  const cam = await page.evaluate(() => window.__freeshapeSheet!.camera)
  return { x: box.width / 2 + (p[0] - cam.cx) * cam.k, y: box.height / 2 - (p[1] - cam.cy) * cam.k }
}

const tool = (page: Page) => page.evaluate(() => window.__freeshapeSheet!.tool)

test('a note, a balloon and a parts list are placed on the bracket drawing with the pen', async ({ page }) => {
  await emptySheet(page)
  const box = (await page.getByTestId('sheet-canvas').boundingBox())!

  // a front view to annotate, placed with the pen
  await strip(page).locator('[data-group="base"]').click()
  await page.getByRole('menuitem', { name: 'Front', exact: true }).click()
  const at: Point = { x: box.width * 0.3, y: box.height * 0.45 }
  await penStroke(page, { x: at.x + 20, y: at.y - 10 }, at, { moves: 4 })
  const viewOwner = () => page.evaluate(() => window.__freeshapeSheet!.counts.find((c) => /^V/.test(c.owner ?? '') && c.items > 0)?.owner ?? null)
  await expect.poll(viewOwner, { timeout: 30_000 }).not.toBeNull()
  const view = (await viewOwner())!
  await expect.poll(() => tool(page)).toBeNull()

  // Note: lift the pen on the sheet, type the words in the dialog, place them
  await strip(page).locator('button[data-tool="note"]').click()
  await expect(page.getByTestId('sheet-hint')).toContainText('type the words')
  await penStroke(page, { x: at.x + 200, y: at.y + 120 }, { x: at.x + 220, y: at.y + 130 }, { moves: 3 })
  const dialog = page.getByRole('dialog', { name: 'Note' })
  await expect(dialog).toBeVisible()
  await dialog.getByRole('textbox').fill('BREAK ALL EDGES')
  await dialog.getByRole('button', { name: 'Place', exact: true }).click()
  await expect(dialog).toHaveCount(0)
  await expect.poll(async () => (await annots(page)).map((a) => a.owner)).toEqual([expect.stringMatching(/^N/)])
  await expect.poll(() => tool(page)).toBeNull()

  // Note, cancelled: the dialog's Cancel places nothing
  await strip(page).locator('button[data-tool="note"]').click()
  await penStroke(page, { x: at.x + 200, y: at.y + 180 }, { x: at.x + 220, y: at.y + 190 }, { moves: 3 })
  await page.getByRole('dialog', { name: 'Note' }).getByRole('button', { name: 'Cancel', exact: true }).click()
  expect(await annots(page)).toHaveLength(1)

  // Balloon: a lift on the part (its lower left corner is solid), then a lift where the balloon goes
  await strip(page).locator('button[data-tool="balloon"]').click()
  await expect(page.getByTestId('sheet-hint')).toContainText('on a part')
  const sb = (await page.evaluate((v) => window.__freeshapeSheet!.screenBox(v), view))!
  const onPart: Point = { x: sb.x0 + (sb.x1 - sb.x0) * 0.1, y: sb.y1 - (sb.y1 - sb.y0) * 0.1 }
  await penStroke(page, { x: onPart.x + 15, y: onPart.y - 15 }, onPart, { moves: 3 })
  await expect.poll(async () => page.evaluate(() => window.__freeshapeSheet!.ghost)).toBeNull()
  const where: Point = { x: sb.x0 - 60, y: sb.y0 - 40 }
  await penStroke(page, onPart, where, { moves: 4 })
  await expect.poll(async () => (await annots(page)).length).toBe(2)

  // Parts list: one lift for its bottom right corner
  await strip(page).locator('button[data-tool="bom"]').click()
  await expect(page.getByTestId('sheet-hint')).toContainText('bottom right corner')
  const corner = await onPaper(page, [400, 60])
  await penStroke(page, { x: corner.x - 20, y: corner.y - 20 }, corner, { moves: 3 })
  await expect.poll(async () => (await annots(page)).length).toBe(3)
  const all = await annots(page)
  expect(all.map((a) => a.owner[0]).sort()).toEqual(['D', 'D', 'N'])
  // the balloon draws a circle, a leader and its number; the table draws many lines and cells
  const sizes = all.filter((a) => a.owner[0] === 'D').map((a) => a.items).sort((a, b) => a - b)
  expect(sizes[0]).toBeLessThan(sizes[1]!)
  await expect(page.getByTestId('sheet-edit-error')).toHaveCount(0)
})
