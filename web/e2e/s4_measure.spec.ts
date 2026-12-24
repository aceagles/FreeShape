import type { Locator, Page } from '@playwright/test'
import { expect, test } from '@playwright/test'
import { openApp } from './support/app.ts'
import { closeAll } from './support/docs.ts'
import { desktopMode } from './support/mode.ts'
import { faceSpots } from './support/pick.ts'
import type { FaceSpot } from './support/pick.ts'
import { sendPointer } from './support/pointer.ts'
import { readViewport, viewCanvas } from './support/viewport.ts'

// Slice S4, card F38: the measurement of the selection, as the desktop shows it. Two faces of the Bracket are picked, the
// readout at the bottom right of the view shows the distance between them and the view draws the line between the two
// measured points; Clear takes both away. Tablet mode at 1024 x 768 with the pen, Desktop mode at 1440 x 900 with the mouse.
// The measure route is a query: the Document is left as it was found.

test.afterEach(async ({ page }) => closeAll(page.request))

const readout = (page: Page) => page.getByTestId('measure-readout')
const title = (page: Page) => page.getByTestId('measure-title')
const clear = (page: Page) => page.getByTestId('selection-clear')
const line = async (page: Page) => (await readViewport(page)).measureLine

type Box = { x: number; y: number; width: number; height: number }
const boxOf = async (l: Locator): Promise<Box> => (await l.boundingBox())!
const inside = (a: Box, b: Box) => a.x >= b.x && a.y >= b.y && a.x + a.width <= b.x + b.width + 0.5 && a.y + a.height <= b.y + b.height + 0.5
const apart = (a: Box, b: Box) => a.x + a.width <= b.x || b.x + b.width <= a.x || a.y + a.height <= b.y || b.y + b.height <= a.y

/**
 * Picks pairs of faces until the measurement of one has a line (two faces with a distance between them), and leaves that
 * pair selected. `pick` adds one face to the selection.
 */
async function selectTwoFacesApart(page: Page, spots: FaceSpot[], pick: (s: FaceSpot) => Promise<void>): Promise<[FaceSpot, FaceSpot]> {
  for (let i = 0; i < spots.length; i++) {
    for (let j = i + 1; j < spots.length; j++) {
      await pick(spots[i]!)
      await pick(spots[j]!)
      await expect(page.getByTestId('selection-count')).toHaveText('2 faces')
      await expect(title(page)).toHaveText('Measurement')
      await expect(readout(page)).not.toHaveAttribute('aria-busy', 'true')
      if ((await line(page)) !== null) return [spots[i]!, spots[j]!]
      await clear(page).click()
      await expect(readout(page)).toHaveCount(0)
    }
  }
  throw new Error('no two faces in view are apart')
}

/** What both modes expect of the readout and the line once two faces apart are selected, and after Clear. */
async function checkMeasured(page: Page) {
  // a distance row, with its value
  const row = page.getByTestId('measure-row').filter({ hasText: 'Minimum distance' })
  await expect(row).toHaveCount(1)
  await expect(row.locator('dd')).toHaveText(/^\d+(\.\d+)? mm$/)
  expect(await row.locator('dd').textContent()).not.toBe('0 mm')
  // the line joins the two measured points, and they are that far apart
  const ends = (await line(page))!
  const length = Math.hypot(ends[1][0] - ends[0][0], ends[1][1] - ends[0][1], ends[1][2] - ends[0][2])
  expect(length).toBeCloseTo(parseFloat((await row.locator('dd').textContent())!), 2)
  // the readout is in the view, clear of the selection chip and the view cube, and its values are text the browser may select
  const box = await boxOf(readout(page))
  const view = await boxOf(page.getByTestId('shell-viewport'))
  expect(inside(box, view)).toBe(true)
  expect(apart(box, await boxOf(page.getByTestId('selection-chip')))).toBe(true)
  expect(apart(box, await boxOf(page.locator('.viewport-cube-slot')))).toBe(true)
  expect(apart(box, await boxOf(page.getByTestId('left-column')))).toBe(true)
  for (const region of ['top-bar', 'tool-strip']) expect(apart(box, await boxOf(page.locator(`[data-region="${region}"]`).first())), region).toBe(true)
  expect(Math.round(view.x + view.width - (box.x + box.width))).toBe(12)
  expect(Math.round(view.y + view.height - (box.y + box.height))).toBe(12)
  expect(await readout(page).evaluate((el) => getComputedStyle(el).userSelect || getComputedStyle(el).webkitUserSelect)).toBe('text')
  // Clear: the readout and the line go
  await clear(page).click()
  await expect(readout(page)).toHaveCount(0)
  await expect.poll(() => line(page)).toBeNull()
}

test('Tablet: two faces picked with the pen show the distance between them and its line; Clear removes both', async ({ page, request }) => {
  await openApp(page)
  await expect(page.getByTestId('shell')).toHaveAttribute('data-mode', 'tablet')
  expect(page.viewportSize()).toEqual({ width: 1024, height: 768 })
  await expect(readout(page)).toHaveCount(0)
  const spots = await faceSpots(page, request, 'pen')
  await page.getByTestId('selection-multi').click()
  const penPick = async (at: FaceSpot) => {
    await sendPointer(page, [{ phase: 'down', kind: 'pen', id: 10, x: at.x, y: at.y }])
    await sendPointer(page, [{ phase: 'up', kind: 'pen', id: 10, x: at.x, y: at.y, pressure: 0 }])
  }
  // one face on its own says what it is
  await penPick(spots[0]!)
  await expect(title(page)).toHaveText('Face')
  await expect(page.getByTestId('measure-row').first()).toContainText('Area')
  expect(await line(page)).toBeNull()
  await clear(page).click()
  await expect(readout(page)).toHaveCount(0)
  await selectTwoFacesApart(page, spots, penPick)
  await checkMeasured(page)
})

test.describe('Desktop mode', () => {
  test.use({ ...desktopMode, viewport: { width: 1440, height: 900 } })

  test('two faces clicked with the mouse show the distance between them and its line; Clear removes both', async ({ page, request }) => {
    await openApp(page)
    await expect(page.getByTestId('shell')).toHaveAttribute('data-mode', 'desktop')
    const spots = await faceSpots(page, request, 'mouse')
    const canvas = (await viewCanvas(page).boundingBox())!
    await selectTwoFacesApart(page, spots, (s) => page.mouse.click(canvas.x + s.x, canvas.y + s.y))
    await checkMeasured(page)
  })
})
