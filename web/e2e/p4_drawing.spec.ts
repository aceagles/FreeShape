import { expect, test } from '@playwright/test'
import type { Page } from '@playwright/test'
import { openApp } from './support/app.ts'
import { closeAll, idOf } from './support/docs.ts'
import { fingerTap, sendPointer, twoFingers } from './support/pointer.ts'
import type { SheetReport } from '../src/drawing/sheetController.ts'

// Browser Parity P4, card I4.1: adding a Drawing opens the new-drawing dialog (source, sheet size and orientation, "Lay
// out standard views"); Create makes a Drawing tab whose outputs list the views. Card I4.2: the tab draws its sheet,
// pans, pinch-zooms, fits on a double tap and selects a view on a tap. Tablet mode, 1024 x 768, on the Bracket.

test.afterEach(async ({ page }) => closeAll(page.request))

/** In the open new-drawing dialog: the first part, `size` and `orientation`, then Create; waits for the dialog to close. */
async function createIn(page: Page, size: string, orientation: string, layout = true): Promise<void> {
  const dialog = page.getByRole('dialog', { name: 'New drawing' })
  const part = dialog.getByTestId('new-drawing-part')
  await expect(part.locator('option').first()).not.toHaveText('Loading parts…')
  await part.selectOption({ index: 0 })
  await dialog.getByTestId('new-drawing-size').selectOption(size)
  await dialog.getByTestId('new-drawing-orientation').selectOption(orientation)
  if (!layout) await dialog.getByTestId('new-drawing-layout').uncheck()
  await dialog.getByRole('button', { name: 'Create', exact: true }).click()
  await expect(dialog).toHaveCount(0)
}

/** The sheet viewer's report once it has drawn outputs with every owner in `owners` (or any outputs, given none). */
async function settledSheet(page: Page, owners: string[] = []): Promise<SheetReport> {
  await expect
    .poll(async () => page.evaluate((want) => {
      const r = window.__freeshapeSheet
      return r !== undefined && r.revision !== null && want.every((o) => r.counts.some((c) => c.owner === o && c.items > 0))
    }, owners), { timeout: 30_000 })
    .toBe(true)
  const frames = await page.evaluate(() => window.__freeshapeSheet!.frames)
  await expect.poll(async () => page.evaluate(() => window.__freeshapeSheet!.frames)).toBeGreaterThanOrEqual(frames)
  return page.evaluate(() => {
    const r = window.__freeshapeSheet!
    return { ...r, counts: r.counts.map((c) => ({ ...c })), camera: { ...r.camera } }
  }) as Promise<SheetReport>
}

const sheetCamera = (page: Page) => page.evaluate(() => ({ ...window.__freeshapeSheet!.camera, fitK: window.__freeshapeSheet!.fitK }))

test('adding a Drawing asks for the part and the sheet, and Create lays out the bracket on an A3 sheet', async ({ page }) => {
  await openApp(page)
  const tabs = page.locator('.tab-button')
  const before = await tabs.count()

  await page.getByRole('button', { name: 'Add tab' }).click()
  await page.getByRole('menuitem', { name: 'Drawing' }).click()
  const dialog = page.getByRole('dialog', { name: 'New drawing' })
  await expect(dialog).toBeVisible()
  await expect(tabs).toHaveCount(before)       // nothing is made until Create

  // Cancel makes no tab
  await dialog.getByRole('button', { name: 'Cancel', exact: true }).click()
  await expect(dialog).toHaveCount(0)
  await expect(tabs).toHaveCount(before)

  await page.getByRole('button', { name: 'Add tab' }).click()
  await page.getByRole('menuitem', { name: 'Drawing' }).click()
  await expect(dialog).toBeVisible()
  const part = dialog.getByTestId('new-drawing-part')
  await expect(part.locator('option')).not.toHaveText(['Loading parts…'])
  const parts = await part.locator('option').allTextContents()
  expect(parts.at(-1)).toBe('Whole Part Studio')
  await expect(dialog.getByTestId('new-drawing-layout')).toBeChecked()
  await createIn(page, 'A3', 'landscape')

  await expect(tabs).toHaveCount(before + 1)
  await expect(tabs.last()).toHaveAttribute('aria-current', 'page')
  await expect(page.getByTestId('sheet-view')).toBeVisible()

  // the new tab's outputs: the bracket's part as the source, an A3 landscape sheet and the standard views
  const doc = await idOf(page.request, 'Bracket')
  const info = (await (await page.request.get(`/documents/${doc}/tabs`)).json()).tabs as { id: string; kind: string }[]
  const drawing = info.filter((t) => t.kind === 'drawing').at(-1)!
  const wire = (await (await page.request.get(`/documents/${doc}/tabs/${drawing.id}/outputs`)).body()).toString('latin1')
  expect(wire).toMatch(/"size":\s*"A3"/)
  expect(wire).toMatch(/"portrait":\s*false/)
  expect(wire.match(/"id":\s*"V\d+"/g)?.length ?? 0).toBeGreaterThanOrEqual(3)
})

test('without "Lay out standard views" the new drawing has a source and a sheet but no views', async ({ page }) => {
  await openApp(page)
  await page.getByRole('button', { name: 'Add tab' }).click()
  await page.getByRole('menuitem', { name: 'Drawing' }).click()
  await createIn(page, 'A4', 'portrait', false)

  const doc = await idOf(page.request, 'Bracket')
  const info = (await (await page.request.get(`/documents/${doc}/tabs`)).json()).tabs as { id: string; kind: string }[]
  const drawing = info.filter((t) => t.kind === 'drawing').at(-1)!
  const wire = (await (await page.request.get(`/documents/${doc}/tabs/${drawing.id}/outputs`)).body()).toString('latin1')
  expect(wire).toMatch(/"size":\s*"A4"/)
  expect(wire).toMatch(/"portrait":\s*true/)
  expect(wire.match(/"id":\s*"V\d+"/g) ?? []).toHaveLength(0)
})

test('the drawing tab draws the laid-out bracket on its sheet; pinch zooms, a double tap fits, a tap selects a view', async ({ page }) => {
  await openApp(page)
  await page.getByRole('button', { name: 'Add tab' }).click()
  await page.getByRole('menuitem', { name: 'Drawing' }).click()
  await createIn(page, 'A3', 'landscape')
  await expect(page.getByTestId('sheet-view')).toBeVisible()
  await expect(page.getByTestId('viewport-empty')).toHaveCount(0)

  // the sheet: the border and title block (owner null) and each of the four standard views, as the outputs group them
  const doc = await idOf(page.request, 'Bracket')
  const info = (await (await page.request.get(`/documents/${doc}/tabs`)).json()).tabs as { id: string; kind: string }[]
  const drawing = info.filter((t) => t.kind === 'drawing').at(-1)!
  const wire = (await (await page.request.get(`/documents/${doc}/tabs/${drawing.id}/outputs`)).body()).toString('latin1')
  const views = [...new Set(wire.match(/"owner":"V\d+"/g) ?? [])].map((m) => m.slice(9, -1))
  expect(views).toHaveLength(4)
  const sheet = await settledSheet(page, views)
  expect(sheet.tab).toBe(drawing.id)
  expect(sheet.paper).toEqual([420, 297])
  expect(sheet.counts[0]!.owner).toBeNull()
  expect(sheet.counts[0]!.items).toBeGreaterThan(20)
  expect(sheet.counts.map((c) => c.owner)).toEqual([null, ...views])
  expect(sheet.camera.k).toBeCloseTo(sheet.fitK, 6)
  await expect(page.getByTestId('sheet-selection')).toHaveText('Nothing selected')

  // two fingers spreading: zoom in about their middle
  const box = (await page.getByTestId('sheet-canvas').boundingBox())!
  const c = { x: box.width / 2, y: box.height / 2 }
  await twoFingers(page, { x: c.x - 40, y: c.y }, { x: c.x + 40, y: c.y }, { x: c.x - 120, y: c.y }, { x: c.x + 120, y: c.y })
  await expect.poll(async () => (await sheetCamera(page)).k).toBeGreaterThan(sheet.fitK * 2)

  // a double tap fits the sheet again
  await sendPointer(page, [
    { phase: 'down', kind: 'touch', id: 1, ...c },
    { phase: 'up', kind: 'touch', id: 1, ...c },
    { phase: 'down', kind: 'touch', id: 1, ...c },
    { phase: 'up', kind: 'touch', id: 1, ...c },
  ])
  await expect.poll(async () => { const cam = await sheetCamera(page); return Math.abs(cam.k - cam.fitK) }).toBeLessThan(1e-6)

  // a tap on the first view selects it; a tap on bare paper lets it go
  const at = (await page.evaluate((v) => window.__freeshapeSheet!.screenOf(v), views[0]!))!
  await fingerTap(page, at)
  await expect.poll(async () => page.evaluate(() => window.__freeshapeSheet!.selected)).toBe(views[0])
  await expect(page.getByTestId('sheet-selection')).toHaveText(`View ${views[0]}`)
  await fingerTap(page, { x: 4, y: 4 })
  await expect.poll(async () => page.evaluate(() => window.__freeshapeSheet!.selected)).toBeNull()
})
