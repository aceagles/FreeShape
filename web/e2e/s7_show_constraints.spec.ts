import { expect, test } from '@playwright/test'
import type { Page } from '@playwright/test'
import { openApp } from './support/app.ts'
import { closeAll } from './support/docs.ts'
import { desktopMode } from './support/mode.ts'
import { fingerTap } from './support/pointer.ts'
import { openSketchFeature, pickSketchAt, screenOf, settledSketch } from './support/sketch.ts'

// Slice S7, Show constraints (card F41) against `freeshape serve`: the desktop sketch dialog's checkbox. Off, the view draws
// no constraint glyph and picks none; the dimensions stay. It is a view option of this client: nothing goes to the server,
// and the Bracket profile sketch is opened through the test hook and never committed, so the Document is as it was.

test.afterEach(async ({ page }) => closeAll(page.request))

/** The sketch messages the client sent and the server answered on the live channel, parsed. */
function wire(page: Page) {
  const sent: Record<string, unknown>[] = []
  const got: Record<string, unknown>[] = []
  const parse = (payload: string | Buffer, into: Record<string, unknown>[]) => {
    if (typeof payload !== 'string') return
    try {
      const m = JSON.parse(payload) as Record<string, unknown>
      if (typeof m['type'] === 'string' && m['type'].startsWith('sketch.')) into.push(m)
    } catch {
      // not JSON
    }
  }
  page.on('websocket', (ws) => {
    ws.on('framesent', (f) => parse(f.payload, sent))
    ws.on('framereceived', (f) => parse(f.payload, got))
  })
  return { sent, got }
}

const glyphs = (page: Page) => page.locator('.sketch-layer g[data-kind="constraint"]')
const dimLabels = (page: Page) => page.locator('.sketch-layer g[data-kind="dimension"] text').allInnerTexts()

test('Show constraints off hides every glyph and lets a tap through to the line; the dimensions stay; on brings them back', async ({ page }) => {
  const w = wire(page)
  await openApp(page)
  await openSketchFeature(page, 'Bracket profile')
  await settledSketch(page)
  const cons = (w.got.find((m) => m['type'] === 'sketch.opened')!['sketch'] as { constraints: { id: string; type: string; refs: string[] }[] }).constraints
  const horizontal = cons.find((c) => c.type === 'horizontal')!
  const vertical = cons.find((c) => c.type === 'vertical')!
  await expect.poll(() => glyphs(page).count()).toBeGreaterThan(0)
  const n = await glyphs(page).count()
  const labels = await dimLabels(page)
  expect(labels.length).toBeGreaterThan(0)
  const solve = (await page.getByTestId('sketch-status').textContent())!
  const toggle = page.getByTestId('show-constraints')
  await expect(toggle).toHaveAttribute('aria-pressed', 'true')
  // the button is a touch target, whole inside the view, under the view cube and clear of the chips, at 1024 x 768
  const box = (await toggle.boundingBox())!
  const view = (await page.getByTestId('shell-viewport').boundingBox())!
  const cube = (await page.locator('[data-region="view-cube"]').boundingBox())!
  const status = (await page.getByTestId('sketch-status').boundingBox())!
  expect(box.width).toBeGreaterThanOrEqual(44)
  expect(box.height).toBeGreaterThanOrEqual(44)
  expect(box.x + box.width).toBeLessThanOrEqual(view.x + view.width)
  expect(box.y).toBeGreaterThanOrEqual(cube.y + cube.height)
  expect(box.x >= status.x + status.width || box.y >= status.y + status.height).toBe(true)

  // a selected constraint is deselected when the glyphs go
  const at = await screenOf(page, 'constraint', horizontal.id)
  // read before they go: where a second glyph is
  const other = await screenOf(page, 'constraint', vertical.id)
  await fingerTap(page, at)
  await expect(page.getByTestId('selection-count')).toHaveText('1 constraint')
  const sent = w.sent.length
  await toggle.click()
  await expect(toggle).toHaveAttribute('aria-pressed', 'false')
  await expect(glyphs(page)).toHaveCount(0)
  await expect(page.getByTestId('selection-count')).toHaveText('Nothing selected')
  await expect.poll(() => dimLabels(page)).toEqual(labels)
  await expect(page.getByTestId('sketch-status')).toHaveText(solve)

  // where a glyph was, a finger now picks what lies under it: the line it belonged to
  await expect.poll(() => pickSketchAt(page, at.x, at.y, 'touch')).toEqual({ kind: 'entity', id: horizontal.refs[0] })
  await expect.poll(async () => (await pickSketchAt(page, other.x, other.y, 'touch'))?.kind ?? 'nothing').not.toBe('constraint')
  // a tap on empty space first, so the tap on the first spot is not the second of a double tap
  const empty = { x: view.width - 60, y: view.height / 2 }
  await expect.poll(() => pickSketchAt(page, empty.x, empty.y, 'touch')).toBeNull()
  await fingerTap(page, empty)
  await fingerTap(page, at)
  await expect(page.getByTestId('selection-count')).toHaveText('1 item')
  await page.getByTestId('selection-clear').click()
  await expect(page.getByTestId('selection-count')).toHaveText('Nothing selected')

  // on draws them all again
  await toggle.click()
  await expect(toggle).toHaveAttribute('aria-pressed', 'true')
  await expect(glyphs(page)).toHaveCount(n)
  await expect.poll(() => dimLabels(page)).toEqual(labels)
  // nothing but the picks' sketch.fits went to the server: no step, no constraint
  expect(w.sent.slice(sent).filter((m) => m['type'] !== 'sketch.fits')).toEqual([])
  expect(w.got.filter((m) => m['type'] === 'sketch.changed')).toHaveLength(0)
})

test.describe('Desktop mode', () => {
  test.use({ ...desktopMode, viewport: { width: 1440, height: 900 } })

  test('View > Show constraints hides the glyphs and shows them again; the dimensions stay', async ({ page }) => {
    await openApp(page)
    await openSketchFeature(page, 'Bracket profile')
    await settledSketch(page)
    await expect.poll(() => glyphs(page).count()).toBeGreaterThan(0)
    const n = await glyphs(page).count()
    const labels = await dimLabels(page)
    expect(labels.length).toBeGreaterThan(0)
    const view = page.getByRole('button', { name: 'View', exact: true })
    const item = page.getByRole('menuitemcheckbox', { name: /Show constraints/ })
    await view.click()
    await expect(item).toHaveAttribute('aria-checked', 'true')
    await item.click()
    await expect(glyphs(page)).toHaveCount(0)
    await expect.poll(() => dimLabels(page)).toEqual(labels)
    await expect(page.getByTestId('show-constraints')).toHaveAttribute('aria-pressed', 'false')
    // the menu closed on the choice: open it again for the tick, then choose it again
    await expect(page.getByRole('menu')).toHaveCount(0)
    await view.click()
    await expect(item).toHaveAttribute('aria-checked', 'false')
    await item.click()
    await expect(glyphs(page)).toHaveCount(n)
    await expect.poll(() => dimLabels(page)).toEqual(labels)
  })
})
