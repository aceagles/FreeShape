import { expect, test } from '@playwright/test'
import type { Page } from '@playwright/test'
import { openApp } from './support/app.ts'
import { closeAll } from './support/docs.ts'
import { fingerTap, sendPointer } from './support/pointer.ts'
import type { Point } from './support/pointer.ts'
import { openNewSketch, openSketchFeature, readSketch, screenOf, settledSketch, uvAt } from './support/sketch.ts'

// Slice S7, dimensions with the pad (card I7.11) against `freeshape serve`: the bracket's Slot sketch (free) takes new
// dimensions, its Bracket profile (fully defined) refuses one and has labels to change. Taps are finger taps on the canvas;
// numbers go in on the pad. Nothing is committed: every test ends with the sketch cancelled or the Document closed.

test.afterEach(async ({ page }) => closeAll(page.request))

// the dimension being made is drawn on the view while its pad is open (F39): a label is one of a made dimension
const labels = (page: Page) => page.locator('.sketch-layer g[data-kind="dimension"]:not([data-preview]) text').evaluateAll((els) => els.map((e) => e.textContent ?? ''))
const preview = (page: Page) => page.locator('.sketch-layer g[data-preview="1"]')
const dimensionTool = (page: Page) => page.locator('[data-strip="sketch"] [data-tool="dimension"]')
const mid = (a: Point, b: Point): Point => ({ x: (a.x + b.x) / 2, y: (a.y + b.y) / 2 })
/** A spot on a line a quarter of the way along it: the middle is where its constraint glyph sits. */
async function onLine(page: Page, from: string, to: string): Promise<Point> {
  const a = await screenOf(page, 'point', from)
  const b = await screenOf(page, 'point', to)
  return { x: a.x + (b.x - a.x) / 4, y: a.y + (b.y - a.y) / 4 }
}

async function doubleTap(page: Page, at: Point): Promise<void> {
  await sendPointer(page, [
    { phase: 'down', kind: 'touch', id: 1, ...at },
    { phase: 'up', kind: 'touch', id: 1, ...at },
    { phase: 'down', kind: 'touch', id: 1, ...at },
    { phase: 'up', kind: 'touch', id: 1, ...at },
  ])
}

test('Dimension on a line: a tap on it, a tap for the label, 20 on the pad and Enter adds a length of 20 mm', async ({ page }) => {
  await openApp(page)
  await openSketchFeature(page, /Slot(?! cut)/)
  expect(await labels(page)).toEqual([])
  await dimensionTool(page).click()
  await expect(dimensionTool(page)).toHaveAttribute('data-active', '')
  await expect(page.getByTestId('dimension-hint')).toContainText('Pick a line')
  await settledSketch(page)
  const a = await onLine(page, 'p1', 'p2')
  await fingerTap(page, a)
  await expect(page.getByTestId('selection-count')).toHaveText('1 item')
  await expect(page.getByTestId('dimension-hint')).toContainText('Tap where the dimension goes')
  await fingerTap(page, { x: a.x, y: a.y + 70 })
  // the pad opens in the dialog area with the measured length, selected
  await expect(page.getByTestId('pad')).toBeVisible()
  await expect(page.getByRole('dialog', { name: 'Dimension' })).toBeVisible()
  await expect(page.getByTestId('pad-field')).toHaveText('16 mm')
  await page.getByTestId('pad').getByRole('button', { name: '2', exact: true }).click()
  await page.getByTestId('pad').getByRole('button', { name: '0', exact: true }).click()
  await page.getByTestId('pad').getByRole('button', { name: 'Enter', exact: true }).click()
  await expect(page.getByTestId('pad')).toHaveCount(0)
  await expect.poll(() => labels(page)).toEqual(['20 mm'])
  await expect(page.getByTestId('selection-count')).toHaveText('Nothing selected')
  // the slot's line is now 20 mm long on screen: the tool is ready for the next dimension
  await expect(page.getByTestId('dimension-hint')).toContainText('Pick a line')
  await page.getByTestId('sketch-cancel').click()
})

test('two points with the label above them give a horizontal distance, typed on the keyboard', async ({ page }) => {
  await openApp(page)
  await openSketchFeature(page, /Slot(?! cut)/)
  await dimensionTool(page).click()
  await settledSketch(page)
  const p1 = await screenOf(page, 'point', 'p1')
  const p3 = await screenOf(page, 'point', 'p3')
  await fingerTap(page, p1)
  await fingerTap(page, p3)
  await expect(page.getByTestId('selection-count')).toHaveText('2 points')
  // above the top line, between the points' u: the label sits beside their box, so the distance is horizontal
  const top = Math.min(p1.y, p3.y)
  await fingerTap(page, { x: mid(p1, p3).x, y: top - 90 })
  await expect(page.getByTestId('pad-field')).toHaveText('16 mm')
  await expect(page.locator('.pad-field-label')).toHaveText('Horizontal distance')
  await page.keyboard.type('18')
  await page.keyboard.press('Enter')
  await expect.poll(() => labels(page)).toEqual(['18 mm'])
  await page.getByTestId('sketch-cancel').click()
})

test('a double tap on a label changes its value; 0 is refused in the words of the server and the sketch stays as it was', async ({ page }) => {
  await openApp(page)
  await openSketchFeature(page, 'Bracket profile')
  await expect.poll(async () => (await labels(page)).length).toBe(4)
  const before = await labels(page)
  expect(before.length).toBe(4)
  // a double tap on a label opens the pad on its value, in any tool
  await settledSketch(page)
  const at = await screenOf(page, 'dimension', 'k19')
  await doubleTap(page, at)
  await expect(page.getByTestId('pad-field')).toHaveText('60 mm')
  // 0 is refused: the words are shown, the pad stays and the sketch is untouched
  await page.keyboard.type('0')
  await page.keyboard.press('Enter')
  await expect(page.getByTestId('dimension-refusal')).toBeVisible()
  await expect(page.getByTestId('pad')).toBeVisible()
  console.log(`refusal: ${await page.getByTestId('dimension-refusal').innerText()}`)
  expect(await labels(page)).toEqual(before)
  // another try: 2*25 as typed text is evaluated by the server
  await page.keyboard.press('Backspace')
  await page.keyboard.type('2*25')
  await page.keyboard.press('Enter')
  await expect(page.getByTestId('pad')).toHaveCount(0)
  await expect.poll(async () => (await labels(page)).includes('50 mm'), { message: JSON.stringify(await labels(page)) }).toBe(true)
  await expect.poll(async () => (await readSketch(page)).stats.labels).toBe(4)
  await page.getByTestId('sketch-cancel').click()
})

test('a new dimension that the others already fix is refused in words and changes nothing', async ({ page }) => {
  await openApp(page)
  await openSketchFeature(page, 'Bracket profile')
  await expect.poll(async () => (await labels(page)).length).toBeGreaterThan(0)
  const before = await labels(page)
  await dimensionTool(page).click()
  await settledSketch(page)
  const l = await onLine(page, 'origin', 'p2')
  await fingerTap(page, l)
  await fingerTap(page, { x: l.x, y: l.y + 70 })
  await expect(page.getByTestId('pad-field')).toHaveText('60 mm')
  await page.keyboard.type('55')
  await page.keyboard.press('Enter')
  await expect(page.getByTestId('dimension-refusal')).toBeVisible()
  expect(await labels(page)).toEqual(before)
  await page.getByTestId('pad').getByRole('button', { name: 'Cancel', exact: true }).click()
  await expect(page.getByTestId('pad')).toHaveCount(0)
  expect(await labels(page)).toEqual(before)
  await page.getByTestId('sketch-cancel').click()
})

/** The screen position of a sketch point (u, v in mm), read off the view's own map. */
async function screenFor(page: Page, u: number, v: number): Promise<Point> {
  const o = await screenOf(page, 'point', 'origin')
  const a = (await uvAt(page, o.x + 100, o.y))!
  const b = (await uvAt(page, o.x, o.y + 100))!
  const det = (a[0] * b[1] - b[0] * a[1]) / 10000
  return { x: o.x + ((b[1] / 100) * u - (b[0] / 100) * v) / det, y: o.y + ((-a[1] / 100) * u + (a[0] / 100) * v) / det }
}

/** The pen puts a point down or picks: press, a short slide, lift. */
const penTap = (page: Page, p: Point) =>
  sendPointer(page, [
    { phase: 'down', kind: 'pen', id: 10, x: p.x - 3, y: p.y },
    { phase: 'move', kind: 'pen', id: 10, ...p },
    { phase: 'up', kind: 'pen', id: 10, ...p, pressure: 0 },
  ])

test('two lines that are not parallel: the pad opens on Angle, Distance on its chooser previews and makes a distance (F39)', async ({ page }) => {
  await openApp(page)
  await openNewSketch(page, 'Top')
  // two lines that share a corner, drawn with the Line tool: (-30,-10) to (30,-10) to (-25,12)
  await page.locator('.tool-strip').getByRole('button', { name: /^Draw/ }).click()
  await page.locator('.group-row[data-tool="line"]').click()
  const a = await screenFor(page, -30, -10)
  const b = await screenFor(page, 30, -10)
  const c = await screenFor(page, -25, 12)
  await penTap(page, a)
  await penTap(page, b)
  await expect.poll(async () => (await settledSketch(page)).stats.lines).toBe(1)
  await penTap(page, c)
  await expect.poll(async () => (await settledSketch(page)).stats.lines).toBe(2)
  await dimensionTool(page).click()
  await expect(dimensionTool(page)).toHaveAttribute('data-active', '')
  await settledSketch(page)
  // a quarter of the way along each line from its free end: clear of the shared corner and of the glyph at its middle
  await penTap(page, { x: a.x + (b.x - a.x) / 4, y: a.y + (b.y - a.y) / 4 })
  await expect(page.getByTestId('selection-count')).toHaveText('1 item')
  await penTap(page, { x: c.x + (b.x - c.x) / 4, y: c.y + (b.y - c.y) / 4 })
  await expect(page.getByTestId('dimension-hint')).toContainText('Tap where the dimension goes')
  const spot = await screenFor(page, 45, 6)
  await penTap(page, spot)
  // the pad opens on the angle, as before, now with the chooser; the angle is drawn on the view
  await expect(page.getByTestId('pad')).toBeVisible()
  await expect(page.locator('.pad-field-label')).toHaveText('Angle')
  await expect(page.getByTestId('pad-field')).toHaveText(/ deg$/)
  const chooser = page.getByRole('radiogroup', { name: 'Measure' })
  await expect(chooser.getByRole('radio')).toHaveText(['Angle', 'Distance'])
  await expect(chooser.getByRole('radio', { name: 'Angle' })).toHaveAttribute('aria-checked', 'true')
  await expect(preview(page)).toHaveCount(1)
  await expect(preview(page).locator('text')).toHaveText(/°$/)
  expect(await labels(page)).toEqual([])
  // Distance: the label, the value and the preview on the view change before Enter. The far end of the second line is 22 from the first
  await chooser.getByRole('radio', { name: 'Distance' }).click()
  await expect(chooser.getByRole('radio', { name: 'Distance' })).toHaveAttribute('aria-checked', 'true')
  await expect(page.locator('.pad-field-label')).toHaveText('Distance')
  const shown = (await page.getByTestId('pad-field').innerText()).trim()
  expect(shown).toMatch(/^2[12](\.\d+)? mm$/)
  await expect(preview(page)).toHaveCount(1)
  await expect(preview(page).locator('text')).toHaveText(shown)
  // drawn as a placed dimension is: its line and its label
  expect(await preview(page).locator('line, path, polyline').count()).toBeGreaterThan(0)
  expect(await labels(page)).toEqual([])
  await page.getByTestId('pad').getByRole('button', { name: 'Enter', exact: true }).click()
  await expect(page.getByTestId('pad')).toHaveCount(0)
  // one dimension made, a distance in mm (an angle reads in degrees), and the preview is gone
  await expect.poll(() => labels(page)).toEqual([shown])
  await expect(preview(page)).toHaveCount(0)
  const after = await settledSketch(page)
  expect(after.stats.labels).toBe(1)
  expect(after.stats.lines).toBe(2)
  // nothing is kept: the new sketch is given up
  await page.getByTestId('sketch-cancel').click()
})
