import type { Page } from '@playwright/test'
import { expect, test } from '@playwright/test'
import { openApp } from './support/app.ts'
import { dropFixture, FIXTURE, makeFixture } from './support/create.ts'
import { regionSpot } from './support/draw.ts'
import { featureRow } from './support/features.ts'
import { faceSpots } from './support/pick.ts'
import { canvasCentre, fingerDrag, sendPointer, twoFingers } from './support/pointer.ts'
import type { Point } from './support/pointer.ts'
import { settled } from './support/viewport.ts'

// A feature dialog keeps the view where the user left it, in the real client against `freeshape serve`: zoomed in and
// turned, the camera is the same after the dialog opens, after a pick changes its selection, after its preview is drawn
// and after Accept or Cancel. The cases are the ones where the model drawn has no solid (a Part Studio with only a
// sketch, and the base of the first Extrude while it is edited), which used to fit the view again on every model drawn.

test.afterEach(async ({ page }) => dropFixture(page.request))

const PEN = 10
const penPick = async (page: Page, at: Point) => {
  await sendPointer(page, [{ phase: 'down', kind: 'pen', id: PEN, ...at }])
  await sendPointer(page, [{ phase: 'up', kind: 'pen', id: PEN, ...at, pressure: 0 }])
}
const header = (page: Page, name: string) => page.locator('.dialog-header').getByRole('button', { name, exact: true })
const key = async (page: Page, ...names: string[]) => {
  for (const n of names) await page.getByTestId('pad').getByRole('button', { name: n, exact: true }).click()
}
const baseDrawn = (page: Page) => expect(page.locator('[data-testid="shell-viewport"][data-dialog-base]')).toHaveCount(1)
const previews = (page: Page, over: number) => page.waitForFunction((n) => (window.__freeshapeViewport?.preview ?? 0) > n, over)

async function startExtrude(page: Page): Promise<void> {
  await page.locator('.tool-strip').getByRole('button', { name: /^Create/ }).click()
  await page.getByRole('menu', { name: 'Create' }).getByRole('menuitem', { name: /^Extrude/ }).click()
  await expect(page.getByRole('dialog')).toBeVisible()
  await baseDrawn(page)
}

/** Turn the view with one finger and zoom in with two, off the middle, so the target, the direction and the zoom all differ from a fit. */
async function zoomIn(page: Page) {
  const fitted = (await settled(page)).camera
  const c = await canvasCentre(page)
  await fingerDrag(page, { x: c.x, y: c.y }, { x: c.x + 60, y: c.y - 30 })
  await twoFingers(page, { x: c.x - 70, y: c.y + 20 }, { x: c.x - 10, y: c.y + 20 }, { x: c.x - 90, y: c.y + 20 }, { x: c.x + 10, y: c.y + 20 })
  const cam = (await settled(page)).camera
  expect(cam.scale, 'zoomed in').toBeLessThan(fitted.scale * 0.8)
  return cam
}

type Camera = Awaited<ReturnType<typeof zoomIn>>

/** The camera now is the one the user left: target, zoom, direction and roll. */
async function expectKept(page: Page, left: Camera, when: string): Promise<void> {
  const now = (await settled(page)).camera
  expect(now.scale, `zoom ${when}`).toBeCloseTo(left.scale, 9)
  expect(now.roll, `roll ${when}`).toBeCloseTo(left.roll, 9)
  for (const i of [0, 1, 2]) {
    expect(now.target[i], `target ${when}`).toBeCloseTo(left.target[i]!, 6)
    expect(now.back[i], `direction ${when}`).toBeCloseTo(left.back[i]!, 9)
  }
}

test('a sketch with no solid: the zoomed view is kept when Extrude opens, its region is picked, the depth changes and it is accepted', async ({ page }) => {
  await makeFixture(page.request, { solid: false })
  await openApp(page, { document: FIXTURE, model: false })
  await expect(page.locator('.panel-row[data-feature]')).toHaveCount(1)
  const left = await zoomIn(page)
  await startExtrude(page)
  await expectKept(page, left, 'after the dialog opened')
  await penPick(page, await regionSpot(page, { u0: 4, u1: 36, v0: 4, v1: 21 }))
  await expect(page.getByRole('dialog').getByTestId('dialog-form')).toContainText(/Region \d+ of Sketch/)
  await previews(page, 0)
  await expectKept(page, left, 'after the region was picked')
  const n = (await settled(page)).preview ?? 0
  await key(page, '1', '5', 'Enter')
  await expect(page.getByRole('button', { name: /^Depth, 15 mm/ })).toBeVisible()
  await previews(page, n)
  await expectKept(page, left, 'after the depth changed')
  await header(page, 'Accept').click()
  await expect(page.getByRole('dialog')).toHaveCount(0)
  await page.waitForFunction(() => (window.__freeshapeViewport?.parts ?? 0) === 1 && window.__freeshapeViewport?.preview === null)
  await expectKept(page, left, 'after Accept made the first solid')
})

test('editing the first Extrude, whose base has no solid: the zoomed view is kept when it opens, the depth changes and it is cancelled', async ({ page }) => {
  await makeFixture(page.request, { solid: true })
  await openApp(page, { document: FIXTURE })
  const left = await zoomIn(page)
  await featureRow(page, 'Extrude 1').dblclick()
  await expect(page.getByRole('dialog', { name: 'Extrude 1' })).toBeVisible()
  await baseDrawn(page)
  await expectKept(page, left, 'after the dialog opened')
  const n = (await settled(page)).preview ?? 0
  await key(page, '2', '5', 'Enter')
  await expect(page.getByRole('button', { name: /^Depth, 25 mm/ })).toBeVisible()
  await previews(page, n)
  await expectKept(page, left, 'after the depth changed')
  await header(page, 'Cancel').click()
  await expect(page.getByRole('dialog')).toHaveCount(0)
  await page.waitForFunction(() => window.__freeshapeViewport?.preview === null)
  await expectKept(page, left, 'after Cancel')
})

test('a solid: the zoomed view is kept when Extrude opens on a face, a second face is picked and it is accepted', async ({ page, request }) => {
  await makeFixture(page.request, { solid: true })
  await openApp(page, { document: FIXTURE })
  const left = await zoomIn(page)
  const rev = (await settled(page)).revision!
  const spots = await faceSpots(page, request, 'pen')
  expect(spots.length, 'two faces in the zoomed view').toBeGreaterThanOrEqual(2)
  await penPick(page, spots[0]!)
  await expect(page.getByTestId('selection-count')).toHaveText('1 face')
  await startExtrude(page)
  await previews(page, 0)
  await expectKept(page, left, 'after the dialog opened')
  const n = (await settled(page)).preview ?? 0
  await penPick(page, spots[1]!)
  await previews(page, n)
  await expectKept(page, left, 'after a second face was picked')
  await header(page, 'Accept').click()
  await expect(page.getByRole('dialog')).toHaveCount(0)
  await page.waitForFunction((r) => (window.__freeshapeViewport?.revision ?? 0) > r && window.__freeshapeViewport?.preview === null, rev)
  await expectKept(page, left, 'after Accept')
})
