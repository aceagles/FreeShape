import { expect, test } from '@playwright/test'
import type { Page } from '@playwright/test'
import { openApp } from './support/app.ts'
import { closeAll } from './support/docs.ts'
import { fingerTap, penStroke, twoFingers } from './support/pointer.ts'
import type { Point } from './support/pointer.ts'

// Browser Parity P4, card I4.8: the Dimension tool on the sheet. The pen picks two corners of the Front base view and
// lifts where the text goes (a linear dimension); after a pinch in, it picks a hole's rim (a diameter, the chooser offering
// Diameter or Radius) and places it. The outputs' text items carry the model's values: the bracket's bottom corners are
// 60 mm apart and its hole is 10 mm across, drawn at 1:1. The selected dimension's text then moves by its Drag handle and
// takes a value override typed on the pad. Tablet mode, 1024 x 768.

test.afterEach(async ({ page }) => closeAll(page.request))

const strip = (page: Page) => page.locator('[data-region="tool-strip"]')
const sheet = (page: Page) => page.evaluate(() => window.__freeshapeSheet!)

/** An empty A3 landscape drawing of the bracket's first part with a Front base view placed by the pen; its id. */
async function frontView(page: Page): Promise<string> {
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
  const box = (await page.getByTestId('sheet-canvas').boundingBox())!
  await strip(page).locator('[data-group="base"]').click()
  await page.getByRole('menuitem', { name: 'Front', exact: true }).click()
  const at = { x: box.width * 0.4, y: box.height * 0.5 }
  await penStroke(page, at, at, { moves: 2 })
  await expect.poll(async () => page.evaluate(() => window.__freeshapeSheet?.counts.filter((c) => c.owner !== null && c.items > 0).length ?? 0), { timeout: 30_000 }).toBe(1)
  await expect.poll(async () => (await sheet(page)).tool).toBeNull()
  return page.evaluate(() => window.__freeshapeSheet!.counts.find((c) => c.owner !== null)!.owner!)
}

/** The owners that are not `view`, once there are `n` of them: the dimensions. */
async function dimensions(page: Page, view: string, n: number): Promise<string[]> {
  await expect
    .poll(async () => page.evaluate((v) => window.__freeshapeSheet!.counts.filter((c) => c.owner !== null && c.owner !== v && c.items > 0).length, view), { timeout: 30_000 })
    .toBe(n)
  return page.evaluate((v) => window.__freeshapeSheet!.counts.filter((c) => c.owner !== null && c.owner !== v).map((c) => c.owner!), view)
}

/** Pick with the pen: down on the spot, a small aim, lift there (Commit on release). */
const penAt = (page: Page, at: Point) => penStroke(page, { x: at.x + 3, y: at.y - 3 }, at, { moves: 3 })

test('a linear dimension between two corners and a diameter on a hole are placed with the pen and read the model', async ({ page }) => {
  const view = await frontView(page)
  await strip(page).locator('button[data-tool="dimension"]').click()
  await expect.poll(async () => (await sheet(page)).tool).toBe('dimension')
  await expect(page.getByTestId('sheet-hint')).toContainText('Dimension:')

  // the two corners furthest apart along one row of the view: the bracket's foot, 60 mm
  const snap = (await page.evaluate((v) => window.__freeshapeSheet!.snapOf(v), view))!
  const corners = snap.points.filter((p) => !p.centre)
  let pair: [Point, Point] = [corners[0]!, corners[0]!]
  for (const a of corners) for (const b of corners) if (Math.abs(a.y - b.y) < 0.5 && Math.abs(a.x - b.x) > Math.abs(pair[0].x - pair[1].x)) pair = [a, b]
  const k = (await sheet(page)).camera.k
  const length = Math.abs(pair[0].x - pair[1].x) / k
  expect(Math.round(length)).toBe(60)

  // aim: the corner under the pen is lit while it is down
  await penAt(page, pair[0])
  await expect.poll(async () => (await sheet(page)).marks.filter((m) => m.state === 'picked').length).toBe(1)
  await expect(page.getByTestId('sheet-hint')).toContainText('second corner')
  await penAt(page, pair[1])
  await expect(page.getByTestId('sheet-hint')).toContainText('where the dimension’s text goes')
  // the corners lie along a row: only a horizontal dimension fits, so there is no chooser
  await expect(page.getByTestId('sheet-options-kinds')).toHaveCount(0)
  const below = { x: (pair[0].x + pair[1].x) / 2, y: Math.max(pair[0].y, pair[1].y) + 45 }
  await penAt(page, below)
  const [lin] = await dimensions(page, view, 1)
  await expect.poll(async () => page.evaluate((o) => window.__freeshapeSheet!.texts(o), lin!)).toEqual(['60'])
  // the tool stays on for the next one, with nothing picked
  expect((await sheet(page)).tool).toBe('dimension')
  await expect(page.getByTestId('sheet-options')).toHaveCount(0)

  // pinch in on the hole so its rim is clear of its centre and the corners beside it
  const hole = snap.circles[0]!
  await twoFingers(page, { x: hole.x - 20, y: hole.y }, { x: hole.x + 20, y: hole.y }, { x: hole.x - 120, y: hole.y }, { x: hole.x + 120, y: hole.y })
  const zoomed = (await page.evaluate((v) => window.__freeshapeSheet!.snapOf(v), view))!
  const c = zoomed.circles[0]!
  expect(c.r).toBeGreaterThan(40)
  // the rim point furthest from every corner and centre
  let rim: Point = { x: c.x + c.r, y: c.y }
  let clear = 0
  for (let a = 0; a < 360; a += 10) {
    const p = { x: c.x + c.r * Math.cos((a * Math.PI) / 180), y: c.y + c.r * Math.sin((a * Math.PI) / 180) }
    const d = Math.min(...zoomed.points.map((q) => Math.hypot(q.x - p.x, q.y - p.y)))
    if (d > clear) [rim, clear] = [p, d]
  }
  expect(clear).toBeGreaterThan(20)
  await penAt(page, rim)
  await expect.poll(async () => (await sheet(page)).marks.map((m) => m.kind)).toEqual(['circle'])
  // a circle fits a diameter or a radius: the chooser offers both, Diameter (the desktop's) first and on
  const kinds = page.getByTestId('sheet-options-kinds')
  await expect(kinds.getByRole('radio')).toHaveText(['Diameter', 'Radius'])
  await expect(kinds.getByRole('radio', { name: 'Diameter' })).toHaveAttribute('aria-checked', 'true')
  await penAt(page, { x: c.x + c.r + 60, y: c.y - c.r - 40 })
  const dims = await dimensions(page, view, 2)
  const dia = dims.find((d) => d !== lin)!
  await expect.poll(async () => page.evaluate((o) => window.__freeshapeSheet!.texts(o), dia)).toEqual(['Ø10'])
})

test('a selected dimension’s text moves by its Drag handle and takes a value typed on the pad', async ({ page }) => {
  const view = await frontView(page)
  await strip(page).locator('button[data-tool="dimension"]').click()
  const snap = (await page.evaluate((v) => window.__freeshapeSheet!.snapOf(v), view))!
  const corners = snap.points.filter((p) => !p.centre)
  let pair: [Point, Point] = [corners[0]!, corners[0]!]
  for (const a of corners) for (const b of corners) if (Math.abs(a.y - b.y) < 0.5 && Math.abs(a.x - b.x) > Math.abs(pair[0].x - pair[1].x)) pair = [a, b]
  await penAt(page, pair[0])
  await penAt(page, pair[1])
  await penAt(page, { x: (pair[0].x + pair[1].x) / 2, y: Math.max(pair[0].y, pair[1].y) + 45 })
  const [dim] = await dimensions(page, view, 1)

  // back to Select; a finger taps the dimension to select it
  await strip(page).locator('button[data-tool="dimension"]').click()
  await expect.poll(async () => (await sheet(page)).tool).toBeNull()
  const before = (await page.evaluate((o) => window.__freeshapeSheet!.screenOf(o), dim!))!
  await fingerTap(page, { x: before.x, y: before.y + 6 })
  await expect(page.getByTestId('sheet-selection')).toHaveText(`Dimension ${dim}`)

  // the handle beside its text drags the text
  const handle = page.getByTestId('drag-handle')
  await expect(handle).toHaveAttribute('aria-label', 'Drag to move the dimension text')
  const h = (await handle.boundingBox())!
  const from = { x: h.x + h.width / 2, y: h.y + h.height / 2 }
  const textAt = async () => page.evaluate((o) => window.__freeshapeSheet!.screenOf(o), dim!)
  await page.mouse.move(from.x, from.y)
  await page.mouse.down()
  await page.mouse.move(from.x, from.y + 40, { steps: 6 })
  await page.mouse.up()
  await expect.poll(async () => (await textAt())!.y - before.y, { timeout: 15_000 }).toBeGreaterThan(10)

  // its value override on the pad
  await page.getByTestId('sheet-dim-value').click()
  const pad = page.getByTestId('pad')
  await expect(pad).toBeVisible()
  await expect(page.getByTestId('sheet-dim-field')).toContainText('60')
  for (const key of ['6', '5', 'Enter']) await pad.getByRole('button', { name: key, exact: true }).click()
  await expect(pad).toHaveCount(0)
  await expect.poll(async () => page.evaluate((o) => window.__freeshapeSheet!.texts(o), dim!)).toEqual(['65'])
})
