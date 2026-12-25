import type { Page } from '@playwright/test'
import { expect, test } from '@playwright/test'
import { openApp } from './support/app.ts'
import { closeAll } from './support/docs.ts'
import { faceSpots, pickAll } from './support/pick.ts'
import type { Spot } from './support/pick.ts'
import { penStroke, sendPointer } from './support/pointer.ts'
import type { Point } from './support/pointer.ts'
import { openSketchFeature, settledSketch } from './support/sketch.ts'
import { readViewport, settled } from './support/viewport.ts'

// FS-78: the pen's selection box, in the real client against `freeshape serve` (Tablet mode, WebKit). A pen drag that
// begins on empty space draws a box: left to right it takes what is wholly inside, right to left what it touches. The
// pen is a synthetic PointerEvent sequence with pointerType 'pen' (WebKit under Playwright has no pen device).

test.afterEach(async ({ page }) => closeAll(page.request))

const PEN = 10
const key = (i: { kind: string; part: string | null; index: number }) => `${i.kind}:${i.part}:${i.index}`
const selectBox = (page: Page) => page.getByTestId('select-box')

/** A pen press at `from` dragged to `to` and held there, so the box can be looked at before the lift. */
const penDragHeld = (page: Page, from: Point, to: Point) =>
  sendPointer(page, [
    { phase: 'down', kind: 'pen', id: PEN, ...from },
    ...[1, 2, 3, 4].map((i) => ({ phase: 'move' as const, kind: 'pen' as const, id: PEN, x: from.x + ((to.x - from.x) * i) / 4, y: from.y + ((to.y - from.y) * i) / 4 })),
  ])
const penLift = (page: Page, at: Point) => sendPointer(page, [{ phase: 'up', kind: 'pen', id: PEN, ...at, pressure: 0 }])

/** The box on screen of the spots (on a 10 px grid) where `hit` finds something. */
async function extent(page: Page, hit: (grid: Spot[]) => Promise<boolean[]>): Promise<{ x0: number; y0: number; x1: number; y1: number }> {
  const cam = (await settled(page)).camera
  const grid: Spot[] = []
  for (let y = 8; y < cam.height - 8; y += 10) for (let x = 8; x < cam.width - 8; x += 10) grid.push({ x, y })
  const hits = await hit(grid)
  const on = grid.filter((_, i) => hits[i])
  if (on.length === 0) throw new Error('nothing is in the view')
  return { x0: Math.min(...on.map((s) => s.x)), y0: Math.min(...on.map((s) => s.y)), x1: Math.max(...on.map((s) => s.x)), y1: Math.max(...on.map((s) => s.y)) }
}

test('Part Studio: a pen drag from empty space draws a box and selects what it holds; right to left it is dashed and takes what it touches; a drag that begins on a face stays an Aim', async ({ page, request }) => {
  await openApp(page)
  await expect.poll(() => page.getByTestId('shell').getAttribute('data-mode')).toBe('tablet')
  const m = await extent(page, async (grid) => (await pickAll(page, grid, 'pen', ['face', 'edge'])).map((h) => h !== null))
  const mid = Math.round((m.x0 + m.x1) / 2)
  const from = { x: m.x0 - 24, y: m.y0 - 24 }
  const to = { x: mid, y: m.y1 + 24 }
  const before = (await readViewport(page)).camera

  // left to right: a solid box while the pen is down, gone when it lifts
  await penDragHeld(page, from, to)
  await expect(selectBox(page)).toBeVisible()
  expect(await selectBox(page).getAttribute('data-crossing')).toBeNull()
  const drawn = (await selectBox(page).boundingBox())!
  expect(Math.round(drawn.width)).toBe(to.x - from.x)
  expect(Math.round(drawn.height)).toBe(to.y - from.y)
  await penLift(page, to)
  await expect(selectBox(page)).toBeHidden()
  const [windowed, crossing] = await page.evaluate(
    (b) => [window.__freeshapeViewport!.boxHits(b.from.x, b.from.y, b.to.x, b.to.y), window.__freeshapeViewport!.boxHits(b.to.x, b.from.y, b.from.x, b.to.y)],
    { from, to },
  )
  expect(windowed!.some((i) => i.kind === 'edge')).toBe(true)
  await expect.poll(async () => (await readViewport(page)).selection.items.map(key).sort()).toEqual(windowed!.map(key).sort())
  await expect(page.getByTestId('selection-count')).not.toHaveText('Nothing selected')

  // right to left over the same area: dashed, and it also takes what it crosses
  await penDragHeld(page, { x: to.x, y: from.y }, { x: from.x, y: to.y })
  await expect.poll(() => selectBox(page).getAttribute('data-crossing')).toBe('')
  await penLift(page, { x: from.x, y: to.y })
  expect(crossing!.length).toBeGreaterThan(windowed!.length)
  await expect.poll(async () => (await readViewport(page)).selection.items.map(key).sort()).toEqual(crossing!.map(key).sort())

  // the pen never navigates: the camera is where it was
  expect((await readViewport(page)).camera).toEqual(before)

  // a drag that begins on a face is the Aim it always was: no box, and the face under the lift is the selection
  const [a, b] = await faceSpots(page, request, 'pen')
  await penDragHeld(page, a!, b!)
  await expect(selectBox(page)).toBeHidden()
  await penLift(page, b!)
  await expect.poll(async () => (await readViewport(page)).selection.items).toMatchObject([{ kind: 'face', name: b!.name }])

  // hold and steer: the pen lands on empty space 28 px left of a face, steers onto it and lifts. The box is still small,
  // so the face is highlighted on the way and the lift selects that face, not what the box holds
  const cam = (await settled(page)).camera
  const grid: Spot[] = []
  for (let y = 8; y < cam.height - 8; y += 7) for (let x = 8; x < cam.width - 40; x += 7) grid.push({ x, y })
  const [here, there] = await Promise.all([pickAll(page, grid, 'pen'), pickAll(page, grid.map((g) => ({ x: g.x + 28, y: g.y })), 'pen')])
  const at = grid.findIndex((_, i) => here[i] === null && there[i]?.kind === 'face')
  expect(at).toBeGreaterThanOrEqual(0)
  const land = grid[at]!
  const target = { x: land.x + 28, y: land.y }
  await penDragHeld(page, land, target)
  await expect(selectBox(page)).toBeVisible()
  expect((await readViewport(page)).selection.aimed).toMatchObject({ kind: 'face', index: there[at]!.index })
  await penLift(page, target)
  await expect.poll(async () => (await readViewport(page)).selection.items.map((i) => `${i.kind}:${i.index}`)).toEqual([`face:${there[at]!.index}`])

  // a box with nothing in it clears, as a lift over empty space does
  await penStroke(page, { x: 6, y: 6 }, { x: 6 + 30, y: 6 + 30 })
  await expect.poll(async () => (await readViewport(page)).selection.count).toBe(0)
})

test('sketch: a pen drag from empty space round the sketch selects its lines and curves; one that begins on a line draws no box', async ({ page }) => {
  await openApp(page)
  await openSketchFeature(page, 'Bracket profile')
  const pickAt = (grid: Spot[]) => page.evaluate((g) => g.map((s) => window.__freeshapeViewport!.sketch!.pickAt(s.x, s.y, 'pen')), grid)
  const m = await extent(page, async (grid) => (await pickAt(grid)).map((h) => h?.kind === 'entity'))
  const from = { x: m.x0 - 30, y: m.y0 - 30 }
  const to = { x: m.x1 + 30, y: m.y1 + 30 }
  expect((await pickAt([from]))[0]).toBeNull()

  await penDragHeld(page, from, to)
  await expect(selectBox(page)).toBeVisible()
  expect(await selectBox(page).getAttribute('data-crossing')).toBeNull()
  await penLift(page, to)
  await expect(selectBox(page)).toBeHidden()
  const all = (await settledSketch(page)).selected
  expect(all.length).toBeGreaterThan(3)
  expect(all.every((h) => h.kind === 'entity')).toBe(true)

  // a thin box down the middle takes nothing whole; dragged right to left it takes the lines it crosses
  const mid = Math.round((m.x0 + m.x1) / 2)
  await penStroke(page, { x: mid - 8, y: from.y }, { x: mid + 8, y: to.y })
  const thin = (await settledSketch(page)).selected
  await penDragHeld(page, { x: mid + 8, y: from.y }, { x: mid - 8, y: to.y })
  await expect.poll(() => selectBox(page).getAttribute('data-crossing')).toBe('')
  await penLift(page, { x: mid - 8, y: to.y })
  const crossed = (await settledSketch(page)).selected
  expect(thin).toEqual([])
  expect(crossed.length).toBeGreaterThan(0)
  expect(crossed.length).toBeLessThan(all.length)

  // a press on a line is still the line's: no box is drawn while it moves
  const line = crossed[0]!
  const on = (await page.evaluate((id) => window.__freeshapeViewport!.sketch!.screenOf('entity', id), line.id))!
  await penDragHeld(page, on, { x: on.x + 40, y: on.y + 40 })
  await expect(selectBox(page)).toBeHidden()
  await sendPointer(page, [{ phase: 'cancel', kind: 'pen', id: PEN, x: on.x + 40, y: on.y + 40 }])
})
