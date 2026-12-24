import { expect, test } from '@playwright/test'
import type { Page } from '@playwright/test'
import { openApp } from './support/app.ts'
import { closeAll, idOf } from './support/docs.ts'
import { fingerTap, penStroke } from './support/pointer.ts'
import type { Point } from './support/pointer.ts'

// Browser Parity P4, card I4.5: the Drawing tab's tool strip. A base view is placed with the pen (orientation first, then
// Commit on release on the sheet), projected views from it (the selected view is the parent, the pen lifts where the new
// view goes), Move drags a view with the pen and Delete takes the selected one away. Tablet mode, 1024 x 768, the Bracket.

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

/** The ids of the views on the sheet, in drawing order, once there are `n` of them. */
async function views(page: Page, n: number): Promise<string[]> {
  await expect
    .poll(async () => page.evaluate(() => window.__freeshapeSheet?.counts.filter((c) => c.owner !== null && c.items > 0).length ?? -1), { timeout: 30_000 })
    .toBe(n)
  return page.evaluate(() => window.__freeshapeSheet!.counts.filter((c) => c.owner !== null).map((c) => c.owner!))
}

const centreOf = async (page: Page, id: string): Promise<Point> => (await page.evaluate((v) => window.__freeshapeSheet!.screenOf(v), id))!
const strip = (page: Page) => page.locator('[data-region="tool-strip"]')

/** Place with the pen: down, aim, lift at `at`. */
const penPlace = (page: Page, at: Point) => penStroke(page, at, at, { moves: 2 })

test('a base view and two projected views are placed with the pen; moving the base moves the others; Delete takes one away', async ({ page }) => {
  await emptySheet(page)
  const box = (await page.getByTestId('sheet-canvas').boundingBox())!
  await expect(strip(page).locator('button[data-tool="delete"]')).toHaveAttribute('aria-disabled', 'true')
  await expect(strip(page).locator('button[data-tool="projected"]')).toBeVisible()

  // Base view: the orientation from the group's list, then the pen lifts on the sheet
  await strip(page).locator('[data-group="base"]').click()
  await page.getByRole('menuitem', { name: 'Front', exact: true }).click()
  await expect(page.getByTestId('sheet-hint')).toContainText('Base view (Front)')
  await expect.poll(async () => page.evaluate(() => window.__freeshapeSheet!.tool)).toBe('base:front')
  const base: Point = { x: box.width * 0.3, y: box.height * 0.4 }
  await penStroke(page, { x: base.x + 30, y: base.y - 20 }, base, { moves: 4 })
  const [baseId] = await views(page, 1)
  // the tool is done with one view
  await expect.poll(async () => page.evaluate(() => window.__freeshapeSheet!.tool)).toBeNull()

  // Projected view: lifting on the base makes it the parent, then one lift to its right and one below it
  await strip(page).locator('button[data-tool="projected"]').click()
  await expect(page.getByTestId('sheet-hint')).toContainText('lift the pen on the view')
  const at = await centreOf(page, baseId!)
  await penPlace(page, at)
  await expect(page.getByTestId('sheet-selection')).toHaveText(`View ${baseId}`)
  await expect(page.getByTestId('sheet-hint')).toContainText(`from ${baseId}`)
  const right: Point = { x: at.x + 300, y: at.y }
  await penStroke(page, { x: right.x - 40, y: right.y }, right, { moves: 4 })
  await views(page, 2)
  const below: Point = { x: at.x, y: at.y + 230 }
  await penPlace(page, below)
  const all = await views(page, 3)
  expect(all[0]).toBe(baseId)

  // Move: dragging the base with the pen moves the views projected from it too
  await strip(page).locator('button[data-tool="move"]').click()
  const before = await Promise.all(all.map((v) => centreOf(page, v)))
  await penStroke(page, before[0]!, { x: before[0]!.x + 40, y: before[0]!.y + 40 }, { moves: 6 })
  await expect
    .poll(async () => {
      const now = await Promise.all(all.map((v) => centreOf(page, v)))
      return now.map((p, i) => Math.round(Math.hypot(p.x - before[i]!.x, p.y - before[i]!.y) > 5 ? 1 : 0))
    })
    .toEqual([1, 1, 1])
  const after = await centreOf(page, baseId!)
  expect(after.x - before[0]!.x).toBeCloseTo(40, -1)
  expect(after.y - before[0]!.y).toBeCloseTo(40, -1)

  // Delete: a finger taps a projected view to select it; the strip's Delete takes it away
  await fingerTap(page, await centreOf(page, all[2]!))
  await expect(page.getByTestId('sheet-selection')).toHaveText(`View ${all[2]}`)
  await expect(strip(page).locator('button[data-tool="delete"]')).not.toHaveAttribute('aria-disabled', 'true')
  await strip(page).locator('button[data-tool="delete"]').click()
  const left = await views(page, 2)
  expect(left).not.toContain(all[2])
  await expect(page.getByTestId('sheet-selection')).toHaveText('Nothing selected')
})

test('a finger moves the selected view by its Drag handle, and never places a view', async ({ page }) => {
  await emptySheet(page)
  const box = (await page.getByTestId('sheet-canvas').boundingBox())!
  await strip(page).locator('[data-group="base"]').click()
  await page.getByRole('menuitem', { name: 'Top', exact: true }).click()
  const spot: Point = { x: box.width * 0.4, y: box.height * 0.45 }
  await fingerTap(page, spot)                         // a finger places nothing
  await penStroke(page, spot, spot, { moves: 2 })
  const [id] = await views(page, 1)
  await fingerTap(page, await centreOf(page, id!))
  await expect(page.getByTestId('sheet-selection')).toHaveText(`View ${id}`)
  const before = await centreOf(page, id!)
  const handle = page.getByTestId('drag-handle')
  await expect(handle).toBeVisible()
  const h = (await handle.boundingBox())!
  const from = { x: h.x + h.width / 2, y: h.y + h.height / 2 }
  await page.mouse.move(from.x, from.y)
  await page.mouse.down()
  await page.mouse.move(from.x + 60, from.y + 30, { steps: 6 })
  await page.mouse.up()
  await expect.poll(async () => (await centreOf(page, id!)).x - before.x).toBeGreaterThan(40)
  expect((await centreOf(page, id!)).y - before.y).toBeGreaterThan(15)
})

// Card I4.6: Section and Detail. The section takes the parent (a view selected), two lifts for the cut line and a third where the
// section goes; the detail takes a press at the centre, a drag out to the radius, the factor on the pad and a lift where it goes.
test('a section and a detail of the base view are placed with the pen; the outputs list them as A and B, the section hatched', async ({ page }) => {
  await emptySheet(page)
  const box = (await page.getByTestId('sheet-canvas').boundingBox())!
  await strip(page).locator('[data-group="base"]').click()
  await page.getByRole('menuitem', { name: 'Front', exact: true }).click()
  const base: Point = { x: box.width * 0.2, y: box.height * 0.3 }
  await penPlace(page, base)
  const [baseId] = await views(page, 1)
  const at = await centreOf(page, baseId!)

  // Section: the base is the parent, a vertical cut line through it, the section to its right
  await fingerTap(page, at)
  await expect(page.getByTestId('sheet-selection')).toHaveText(`View ${baseId}`)
  await strip(page).locator('button[data-tool="section"]').click()
  await expect(page.getByTestId('sheet-hint')).toContainText(`Section of ${baseId}`)
  await penPlace(page, { x: at.x, y: at.y - 60 })
  await expect(page.getByTestId('sheet-hint')).toContainText('where the cut line ends')
  await penPlace(page, { x: at.x, y: at.y + 60 })
  await expect(page.getByTestId('sheet-hint')).toContainText('where the section goes')
  await penPlace(page, { x: box.width * 0.6, y: at.y })
  await views(page, 2)
  await expect.poll(async () => page.evaluate(() => window.__freeshapeSheet!.tool)).toBeNull()

  // Detail: a circle of 40 px round the base's middle, the factor 3 on the pad, the detail below the section
  await strip(page).locator('button[data-tool="detail"]').click()
  await expect(page.getByTestId('sheet-hint')).toContainText(`Detail of ${baseId}`)
  await penStroke(page, at, { x: at.x + 40, y: at.y }, { moves: 4 })
  const pad = page.getByTestId('pad')
  await expect(pad).toBeVisible()
  await expect(page.getByTestId('pad-field')).toContainText('2')
  await pad.getByRole('button', { name: '3', exact: true }).click()
  await pad.getByRole('button', { name: 'Enter', exact: true }).click()
  await expect(page.getByTestId('sheet-hint')).toContainText('at 3x')
  await penPlace(page, { x: box.width * 0.6, y: box.height * 0.75 })
  await views(page, 3)
  await expect(pad).toHaveCount(0)

  // the outputs: the section is A and the detail B, and the section's cut faces are hatched
  const doc = await idOf(page.request, 'Bracket')
  const info = (await (await page.request.get(`/documents/${doc}/tabs`)).json()).tabs as { id: string; kind: string }[]
  const drawing = info.filter((t) => t.kind === 'drawing').at(-1)!
  const wire = (await (await page.request.get(`/documents/${doc}/tabs/${drawing.id}/outputs`)).body()).toString('latin1')
  expect(wire).toMatch(/"type":\s*"section"/)
  expect(wire).toMatch(/"type":\s*"detail"/)
  expect(wire).toMatch(/"letter":\s*"A"/)
  expect(wire).toMatch(/"letter":\s*"B"/)
  expect(wire).toContain('SECTION A-A')
  expect(wire).toMatch(/DETAIL B \(/)
  expect(wire).toMatch(/"scale":\s*[\d.]+/)
  expect(wire.match(/"HATCH"/g)?.length ?? 0).toBeGreaterThan(0)
})
