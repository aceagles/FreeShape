import { inflateSync } from 'node:zlib'
import type { Page } from '@playwright/test'
import { expect, test } from '@playwright/test'
import { openApp } from './support/app.ts'
import { closeAll, idOf } from './support/docs.ts'
import { fingerDrag } from './support/pointer.ts'
import { settled, viewCanvas } from './support/viewport.ts'

// Card F40: a sketch whose eye is open is drawn in the Part Studio view by its curves, and comes out on top of a face it lies
// on. The Bracket's base has a flat bottom face in the Top plane (z = 0, x 0 to 60, y -20 to 20, two holes at x = 40). The spec
// adds a sketch on Top inside that face by an edit that is never saved (a triangle, a line that closes nothing, a construction
// line), looks at the face from below (the view cube's Bottom) and then at a grazing angle (one finger orbits), and reads the
// pixel at a point of a line: the token's colour, not the face's. Hiding the sketch takes the lines away. Every Document is
// closed with what was not saved thrown away, so the Bracket is left as it was.

test.afterEach(async ({ page }) => closeAll(page.request))

const FID = 'F90'
const SKETCH = {
  points: { origin: [0, 0], p1: [10, -8], p2: [30, -8], p3: [20, 8], p4: [12, -14], p5: [28, -14], p6: [10, 13], p7: [30, 13] },
  entities: {
    l1: { type: 'line', p1: 'p1', p2: 'p2', construction: false },
    l2: { type: 'line', p1: 'p2', p2: 'p3', construction: false },
    l3: { type: 'line', p1: 'p3', p2: 'p1', construction: false },
    open: { type: 'line', p1: 'p4', p2: 'p5', construction: false },
    con: { type: 'line', p1: 'p6', p2: 'p7', construction: true },
  },
  constraints: [],
}

/** The sketch colour (sceneColor.sketchCurve: 0.15, 0.35, 0.75) as a pixel. */
const INK: Rgb = [38, 89, 191]
type Rgb = [number, number, number]
const far = (a: Rgb, b: Rgb) => Math.max(Math.abs(a[0] - b[0]), Math.abs(a[1] - b[1]), Math.abs(a[2] - b[2]))

/** The colour of one pixel of the view (CSS pixels from the canvas's top left): the screenshot of a 1 x 1 clip, its PNG inflated. */
async function pixel(page: Page, x: number, y: number): Promise<Rgb> {
  const box = (await viewCanvas(page).boundingBox())!
  const png = await page.screenshot({ clip: { x: Math.floor(box.x + x), y: Math.floor(box.y + y), width: 1, height: 1 } })
  const idat = png.indexOf('IDAT') + 4
  const raw = inflateSync(png.subarray(idat, idat + png.readUInt32BE(idat - 8)))
  return [raw[1]!, raw[2]!, raw[3]!]
}

const marks = async (page: Page) => {
  await settled(page)
  const all = await page.evaluate(() => window.__freeshapeViewport!.sketchCurveScreens())
  return all.filter((m) => m.sketch === 'F90')
}

/** Where the mark of a curve is, once the view has stopped moving. */
async function markOf(page: Page, id: string): Promise<{ x: number; y: number }> {
  const m = (await marks(page)).find((k) => k.id === id)
  if (!m) throw new Error(`no drawn curve ${id}`)
  return { x: m.x, y: m.y }
}

/**
 * The pixel on the line `open`, the seven pixels across it (toward the triangle's base and away), and the face between the two
 * lines. The line is 2.5 px wide: whole, it fills two pixels across and half of a third. A face that won the depth test over
 * part of its width would leave fewer.
 */
async function across(page: Page): Promise<{ on: Rgb; cut: Rgb[]; face: Rgb; gap: number }> {
  const a = await markOf(page, 'open')
  const b = await markOf(page, 'l1')
  const gap = Math.hypot(b.x - a.x, b.y - a.y)
  const [ux, uy] = [(b.x - a.x) / gap, (b.y - a.y) / gap]
  return {
    on: await pixel(page, a.x, a.y),
    cut: await Promise.all([-3, -2, -1, 0, 1, 2, 3].map((i) => pixel(page, a.x + ux * i, a.y + uy * i))),
    face: await pixel(page, (a.x + b.x) / 2, (a.y + b.y) / 2),
    gap,
  }
}

/** Degrees between the view direction and the normal of the Top plane. */
const tilt = async (page: Page) => (Math.acos(Math.min(1, Math.abs((await settled(page)).camera.back[2]!))) * 180) / Math.PI

test('a shown sketch on a face is drawn by its lines, on top of the face straight on and at a grazing angle; hiding it removes them', async ({ page }) => {
  await openApp(page)
  const doc = await idOf(page.request, 'Bracket')
  const before = await settled(page)
  const feature = { id: FID, type: 'sketch', name: 'On the base', suppressed: false, params: { plane: { kind: 'std', name: 'Top' }, sketch: SKETCH } }
  const res = await page.request.post(`/documents/${doc}/tabs/T1/edit`, { data: { op: 'add_feature', feature } })
  expect(res.ok(), await res.text()).toBe(true)

  // its five curves are in the scene, one of them construction
  await expect.poll(async () => (await marks(page)).map((m) => m.id).sort()).toEqual(['con', 'l1', 'l2', 'l3', 'open'])
  expect((await marks(page)).filter((m) => m.construction).map((m) => m.id)).toEqual(['con'])
  const drawn = await settled(page)
  expect(drawn.sketchCurves - before.sketchCurves).toBe(5)
  expect(drawn.sketchConstruction - before.sketchConstruction).toBe(1)
  await expect(page.locator(`[data-feature-eye="${FID}"]`)).toHaveAttribute('aria-label', 'Hide sketch')

  // from above (the view the Document opens in) the base is in front of the sketch: its lines do not show through the solid
  expect((await settled(page)).camera.back[2]!).toBeGreaterThan(0.3)
  const hiddenAt = await markOf(page, 'open')
  expect(far(await pixel(page, hiddenAt.x, hiddenAt.y), INK), 'a solid in front hides the line').toBeGreaterThan(60)

  // looking straight at the face from below
  await page.locator('[data-region="view-cube"]').click()
  await page.getByRole('menuitem', { name: 'Bottom', exact: true }).click()
  await expect.poll(() => tilt(page)).toBeLessThan(0.5)
  await expect.poll(async () => far((await across(page)).on, INK), { message: 'the pixel on the line is the sketch colour, looking straight at the face' }).toBeLessThanOrEqual(12)
  const straight = await across(page)
  console.log(`F40 straight on: line ${straight.on}, across it ${straight.cut.join(' | ')}, face ${straight.face}, lines ${straight.gap.toFixed(1)} px apart`)
  expect(far(straight.face, INK), 'the face between the lines is not the sketch colour').toBeGreaterThan(60)
  expect(straight.cut.filter((c) => far(c, INK) <= 12).length, 'the whole width of the line shows').toBeGreaterThanOrEqual(2)
  // the construction line is dashed: along it there are pixels of the face (the gaps) and darker ones (the dashes)
  const con = await markOf(page, 'con')
  const open = await markOf(page, 'open')
  const l1 = await markOf(page, 'l1')
  // the three lines are parallel: the direction along them is across the one from `open` to `l1`
  const along = [-(l1.y - open.y) / straight.gap, (l1.x - open.x) / straight.gap] as const
  const samples: Rgb[] = []
  for (let i = -12; i <= 12; i++) samples.push(await pixel(page, con.x + along[0] * i, con.y + along[1] * i))
  const dashes = samples.filter((s) => far(s, straight.face) > 25).length
  expect(dashes, `pixels of a dash among 25 along the construction line: ${dashes}`).toBeGreaterThan(5)
  expect(dashes).toBeLessThan(20)

  // at a grazing angle: one finger drags down and the view tips until the face is seen nearly edge on, still from below
  for (let i = 0; i < 12 && (await tilt(page)) < 78; i++) {
    const want = Math.min(80 - (await tilt(page)), 40)
    await fingerDrag(page, { x: 110, y: 200 }, { x: 110, y: 200 + (want * Math.PI) / 180 / 0.008 }, { moves: 10 })
  }
  const grazing = await tilt(page)
  expect(grazing).toBeGreaterThanOrEqual(78)
  expect(grazing).toBeLessThan(86)
  expect((await settled(page)).camera.back[2]!).toBeLessThan(0)
  await expect.poll(async () => far((await across(page)).on, INK), { message: 'the pixel on the line is the sketch colour at a grazing angle' }).toBeLessThanOrEqual(12)
  const tipped = await across(page)
  console.log(`F40 at ${grazing.toFixed(1)} degrees: line ${tipped.on}, across it ${tipped.cut.join(' | ')}, face ${tipped.face}, lines ${tipped.gap.toFixed(1)} px apart`)
  expect(tipped.gap, 'the two lines are far enough apart on screen to tell the face between them').toBeGreaterThan(5)
  expect(far(tipped.face, INK)).toBeGreaterThan(60)
  // the face does not cut the line along its length
  expect(tipped.cut.filter((c) => far(c, INK) <= 12).length, 'the whole width of the line shows at a grazing angle').toBeGreaterThanOrEqual(2)

  // the eye hides it: no curves in the scene, and the pixel is the face again
  const was = await markOf(page, 'open')
  await page.locator(`[data-feature-eye="${FID}"]`).click()
  await expect(page.locator(`[data-feature-eye="${FID}"]`)).toHaveAttribute('aria-label', 'Show sketch')
  await expect.poll(async () => (await marks(page)).length).toBe(0)
  await expect.poll(async () => far(await pixel(page, was.x, was.y), INK)).toBeGreaterThan(60)
  expect((await settled(page)).sketchCurves).toBe(before.sketchCurves)
})
