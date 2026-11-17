import { expect, test } from '@playwright/test'
import type { Page } from '@playwright/test'
import { gizmoOf, readAssembly, settledAssembly } from './support/assembly.ts'
import { closeAll, idOf, measureTab, removeDocument } from './support/docs.ts'
import { clickView, holeSpot, mateDialog, mateRows } from './support/mates.ts'
import { longPressPart, partRow } from './support/parts.ts'
import { chooseWithRing, place, regionSpot, screenFor } from './support/draw.ts'
import { desktopMode } from './support/mode.ts'
import { pickAll } from './support/pick.ts'
import type { Spot } from './support/pick.ts'
import { sendPointer } from './support/pointer.ts'
import type { Point } from './support/pointer.ts'
import { settledSketch } from './support/sketch.ts'
import { readViewport, settled, viewCanvas } from './support/viewport.ts'

// Slice S10 gate (card I10.7), the slice's scripted proof: a two-part hinge assembled in the browser from nothing, and a part derived into a new
// Part Studio, against `freeshape serve`. Nothing of the example Documents is used. In one new Document a sketch (a corner rectangle and a circle
// for the pin hole) is extruded twice as new parts, a 16 x 10 x 10 mm Base plate and an 8 x 8 x 6 mm Arm; their volumes are the numbers' (the
// kernel measures them). An Assembly tab is made from the bottom strip's +, both parts are inserted (the second lands beside the first, so both pin
// holes are in view and the Arm hides nothing), an origin connector goes on the Arm, a Revolute is made between the two pin edges (picked by
// clicking them: a window box takes hidden edges too) and accepted, and a rotation ring of the Arm's gizmo swings it: the motion fixes the pin's
// axis. Last, a new Part Studio gets a Derived feature of the Arm and the kernel measures the Arm's volume in it.
// Desktop mode: mouse and keys (Alt+N is not needed: the + makes the tabs; I, K, Shift+R, Enter). 1440 x 900 is enough: the floating mate dialog
// covers the view's top left, and the two pin holes are right of it. Tablet mode: pen to draw and tap, finger to turn, the strip and the panels only.
// Every check polls the page or the server: each action is answered by the server, not by the next frame. No press lands within 12 px of the last.

const NAME = 'Hinge from nothing'
const MOUSE = 20
test.beforeEach(() => removeDocument(NAME))
test.afterEach(async ({ page }) => {
  await closeAll(page.request)
  removeDocument(NAME)
})
const at = (p: Point) => ({ kind: 'mouse' as const, id: MOUSE, ...p })
const click = (page: Page, p: Point) => sendPointer(page, [{ phase: 'move', ...at(p) }, { phase: 'down', ...at(p), button: 0 }, { phase: 'up', ...at(p), button: 0 }])
const sketchStrip = (page: Page) => page.locator('[data-strip="sketch"]')

async function selectTop(page: Page): Promise<Point> {
  const cam = (await settled(page)).camera
  const grid: Spot[] = []
  for (let y = 100; y < cam.height - 20; y += 16) for (let x = 20; x < cam.width - 20; x += 16) grid.push({ x, y })
  const hits = await pickAll(page, grid, 'mouse')
  const i = hits.findIndex((h) => h?.kind === 'plane' && (h as { key: string }).key === 'Top')
  expect(i).toBeGreaterThanOrEqual(0)
  await click(page, grid[i]!)
  await expect.poll(async () => (await readViewport(page)).selection.items.map((s) => `${s.kind}:${s.key}`)).toEqual(['plane:Top'])
  return grid[i]!
}

const features = (page: Page) => page.locator('.panel-row[data-feature]')
const toolOn = (page: Page, name: string) => expect(sketchStrip(page).getByRole('button', { name, exact: true })).toHaveAttribute('aria-pressed', 'true')

/** One part of the open Part Studio: a corner rectangle on the Top plane and a pin hole at the origin, extruded as a new part. */
async function makePart(page: Page, o: { name: string; rect: [number, number, number, number]; hole: number; centre?: number; depth: number; pick: { u0: number; u1: number; v0: number; v1: number }; parts: number }): Promise<void> {
  await selectTop(page)
  await page.keyboard.press('Shift+S')
  await expect(sketchStrip(page)).toBeVisible({ timeout: 20_000 })
  await page.waitForFunction(() => (window.__freeshapeViewport?.sketch?.paints ?? 0) > 0)
  await page.keyboard.press('g')
  await toolOn(page, 'Corner rectangle')
  await click(page, await screenFor(page, o.rect[0], o.rect[1]))
  await click(page, await screenFor(page, o.rect[2], o.rect[3]))
  await expect.poll(async () => (await settledSketch(page)).stats.lines).toBe(4)
  await page.keyboard.press('Escape')
  await toolOn(page, 'Select')
  await page.keyboard.press('c')
  await toolOn(page, 'Circle')
  await click(page, await screenFor(page, o.centre ?? 0, 0))
  await click(page, await screenFor(page, (o.centre ?? 0) + o.hole, 0))
  await expect.poll(async () => (await settledSketch(page)).stats.circles).toBe(1)
  await page.keyboard.press('Escape')
  await toolOn(page, 'Select')
  await page.keyboard.press('Shift+E')
  const dialog = page.getByRole('dialog', { name: /^Extrude/ })
  await expect(dialog).toBeVisible({ timeout: 20_000 })
  await page.keyboard.press('Shift+7')
  await click(page, await regionSpot(page, o.pick))
  await expect(dialog.getByTestId('dialog-form')).toContainText(/Region 1 of Sketch/)
  await dialog.getByRole('radio', { name: 'New', exact: true }).click() // the second solid is a part of its own, not added to the first
  const depth = dialog.getByRole('textbox', { name: 'Depth' })
  await depth.click()
  await page.keyboard.press('Control+A')
  await page.keyboard.type(String(o.depth))
  await page.keyboard.press('Enter')
  await expect(page.getByRole('dialog')).toHaveCount(0)
  await expect.poll(async () => (await readViewport(page)).parts).toBe(o.parts)
}

/** Both parts of the hinge, in the open Part Studio: the plate (10 mm thick, a pin hole at the origin) and the arm (6 mm, a pin hole 14 mm along). */
const PLATE = { name: 'Base plate', rect: [-8, -5, 8, 5] as [number, number, number, number], hole: 2.5, depth: 10, pick: { u0: 4, u1: 7, v0: -4, v1: 4 } }
const ARM = { name: 'Arm', rect: [10, -4, 18, 4] as [number, number, number, number], hole: 2.5, centre: 14, depth: 6, pick: { u0: 10.5, u1: 11.5, v0: -3, v1: 3 } }

type M4 = number[][]
/** The rigid motion that takes placement `a` to placement `b`: b * a^-1. */
function motion(a: M4, b: M4): M4 {
  const inv = [0, 1, 2].map((r) => [a[0]![r]!, a[1]![r]!, a[2]![r]!, -(a[0]![r]! * a[0]![3]! + a[1]![r]! * a[1]![3]! + a[2]![r]! * a[2]![3]!)])
  inv.push([0, 0, 0, 1])
  return [0, 1, 2, 3].map((r) => [0, 1, 2, 3].map((c) => [0, 1, 2, 3].reduce((sum, k) => sum + b[r]![k]! * inv[k]![c]!, 0)))
}
const apply = (m: M4, p: readonly number[]): number[] => [0, 1, 2].map((r) => m[r]![0]! * p[0]! + m[r]![1]! * p[1]! + m[r]![2]! * p[2]! + m[r]![3]!)
const turnedBy = (m: M4): number => (Math.acos(Math.max(-1, Math.min(1, (m[0]![0]! + m[1]![1]! + m[2]![2]! - 1) / 2))) * 180) / Math.PI

/** Make the Document with the two parts; returns the Part Studio's tab id. */
async function twoParts(page: Page): Promise<{ id: string; studio: string; volumes: number[] }> {
  await closeAll(page.request)
  await page.goto('/')
  await page.getByRole('button', { name: 'New Document' }).click()
  await page.getByRole('textbox', { name: 'Name' }).fill(NAME)
  await page.getByRole('button', { name: 'Create' }).click()
  await expect(page.getByTestId('link-status')).toHaveText('Connected', { timeout: 30_000 })
  await page.waitForFunction(() => window.__freeshapeViewport !== undefined)
  const id = await idOf(page.request, NAME)
  await makePart(page, { ...PLATE, parts: 1 })
  await makePart(page, { ...ARM, parts: 2 })
  const studio = ((await (await page.request.get(`/documents/${id}/tabs`)).json()) as { tabs: { id: string }[] }).tabs[0]!.id
  const volumes = (await measureTab(page.request, NAME, studio)).map((p) => p.volume)
  expect(volumes[0]).toBeCloseTo(16 * 10 * 10 - Math.PI * 2.5 ** 2 * 10, 3)
  expect(volumes[1]).toBeCloseTo(8 * 8 * 6 - Math.PI * 2.5 ** 2 * 6, 3)
  for (const [from, to] of [['Part 1', PLATE.name], ['Part 2', ARM.name]] as const) {
    await partRow(page, from).click({ button: 'right' })
    await page.getByRole('menuitem', { name: /^Rename/ }).click()
    const field = page.getByRole('textbox', { name: 'Name' })
    await field.fill(to)
    await field.press('Enter')
    await expect(partRow(page, new RegExp(`^${to}$`))).toBeVisible()
  }
  return { id, studio, volumes }
}

test.describe('Desktop mode', () => {
test.use({ ...desktopMode, viewport: { width: 1440, height: 900 } })
test('a hinge made from nothing in Desktop mode: parts drawn and extruded, an Assembly tab, I inserts both, K shows connectors, Shift+R mates the pin holes, the Arm swings about the pin; then Derived in a new Part Studio', async ({ page }) => {
  test.setTimeout(150_000)
  const { id, studio, volumes } = await twoParts(page)

  // the + of the bottom strip makes an Assembly tab; I opens Insert and a double click on a part inserts it
  await page.getByRole('button', { name: 'Add tab' }).click()
  await page.getByRole('menuitem', { name: /^Create Assembly/ }).click()
  await expect(page.getByTestId('assembly-panel')).toBeVisible()
  await expect(page.locator('.tab-button[aria-current="page"]')).toHaveAttribute('data-kind', 'assembly')
  await expect(page.locator('[data-instance-row]')).toHaveCount(0)
  await page.keyboard.press('i')
  const panel = page.getByTestId('insert-panel')
  await expect(panel).toBeVisible()
  for (const name of [PLATE.name, ARM.name]) {
    await page.locator('[data-picker-part]', { hasText: new RegExp(`^${name}$`) }).dblclick()
    await expect(page.getByTestId('insert-said')).toHaveText(`Inserted ${name}`)
  }
  await page.keyboard.press('i')
  await expect(panel).toHaveCount(0)
  const rows = page.locator('[data-instance-row]')
  await expect(rows).toHaveCount(2)
  await expect(rows.nth(0)).toHaveAttribute('data-fixed', '')
  await expect(rows.nth(1)).not.toHaveAttribute('data-fixed', /.*/)
  await page.locator('[data-tool="fit"]').click()
  await settledAssembly(page)

  // an origin connector on the Arm from its row's menu; K hides the triads and shows them again
  await page.locator('button[data-instance="I2"]').click({ button: 'right' })
  await page.getByRole('menuitem', { name: 'Add mate connector to instance origin' }).click()
  await expect.poll(async () => (await readAssembly(page)).connectors).toBe(1)
  await page.keyboard.press('k')
  await expect.poll(async () => (await readAssembly(page)).connectors).toBe(0)
  await page.keyboard.press('k')
  await expect.poll(async () => (await readAssembly(page)).connectors).toBe(1)

  // Shift+R: the Revolute dialog; the two pin holes picked with clicks (a box would take hidden edges too)
  const start = (await readAssembly(page)).placements
  await page.keyboard.press('Shift+R')
  await expect(mateDialog(page)).toBeVisible()
  await expect(mateDialog(page).getByRole('radio', { name: 'Revolute' })).toHaveAttribute('aria-checked', 'true')
  const field = (name: string) => mateDialog(page).getByRole('group', { name })
  await clickView(page, await holeSpot(page, 'I1', [0, 0, 10], 2.5))
  await expect(field('First mate connector').getByTestId('sel-chip')).toContainText('circular edge')
  await clickView(page, await holeSpot(page, 'I2', [14, 0, 6], 2.5))
  await expect(field('Second mate connector').getByTestId('sel-chip')).toContainText('circular edge')
  await expect.poll(async () => JSON.stringify((await readAssembly(page)).placements['I2'])).not.toBe(JSON.stringify(start['I2']))
  await expect(mateRows(page)).toHaveCount(0)
  await page.keyboard.press('Enter')
  await expect(mateDialog(page)).toHaveCount(0)
  await expect(mateRows(page)).toHaveCount(1)
  await expect(mateRows(page).first()).toContainText('Revolute 1')
  await expect.poll(async () => (await readAssembly(page)).mateEnds).toBe(2)

  // the Arm's pin hole is on the plate's pin
  const placed = await settledAssembly(page)
  const pin = apply(placed.placements['I1']!, [0, 0, 10])
  const armHole = apply(placed.placements['I2']!, [14, 0, 6])
  expect(Math.hypot(armHole[0]! - pin[0]!, armHole[1]! - pin[1]!)).toBeLessThan(1e-3)

  // the Arm selected, a rotation ring of its gizmo dragged with the mouse: it swings about the pin, the plate stays put
  await page.locator('button[data-instance="I2"]').click()
  await expect(page.getByTestId('gizmo')).toBeVisible()
  const before = (await settledAssembly(page)).placements
  const box = (await viewCanvas(page).boundingBox())!
  let swung: M4 | null = null
  for (const axis of [2, 0, 1]) {
    const g = await gizmoOf(page)
    const ring = g.axes[axis]?.turn
    if (!ring) continue
    const dx = ring.x - g.origin.x
    const dy = ring.y - g.origin.y
    const on = (ang: number) => ({ x: box.x + g.origin.x + dx * Math.cos(ang) - dy * Math.sin(ang), y: box.y + g.origin.y + dx * Math.sin(ang) + dy * Math.cos(ang) })
    await page.mouse.move(on(0).x, on(0).y)
    await page.mouse.down()
    await page.mouse.move(on(0.4).x, on(0.4).y, { steps: 4 })
    await page.mouse.move(on(0.8).x, on(0.8).y, { steps: 4 })
    await page.mouse.up()
    await expect.poll(async () => (await readAssembly(page)).gizmo?.active ?? null).toBeNull()
    try {
      await expect.poll(async () => turnedBy(motion(before['I2']!, (await readAssembly(page)).placements['I2']!)), { timeout: 10_000 }).toBeGreaterThan(5)
      swung = motion(before['I2']!, (await settledAssembly(page)).placements['I2']!)
      break
    } catch {
      // that ring did not move the Arm (the mate holds it): the next one
    }
  }
  expect(swung, 'a ring turns the Arm').not.toBeNull()
  // a turn about the pin: the pin and a point along it stay where they were, the Arm is turned, the plate did not move
  const axisPoint = [pin[0]!, pin[1]!, pin[2]! + 5]
  for (const p of [pin, axisPoint]) {
    const q = apply(swung!, p)
    expect(Math.hypot(q[0]! - p[0]!, q[1]! - p[1]!, q[2]! - p[2]!)).toBeLessThan(1e-3)
  }
  const after = (await readAssembly(page)).placements
  expect(motion(before['I1']!, after['I1']!).flat()).toEqual([1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1].map((v) => expect.closeTo(v, 6)))
  await expect(mateRows(page)).toHaveCount(1)

  // a double click on the mate's row edits it: Flip and Enter keep the mate and its id (replace_mate), and the Arm turns over
  const mateId = await mateRows(page).first().getAttribute('data-mate-row')
  expect(mateId).toBeTruthy()
  const swungTo = JSON.stringify(after['I2'])
  await mateRows(page).first().dblclick()
  await expect(mateDialog(page)).toBeVisible()
  await mateDialog(page).getByRole('button', { name: /Flip/ }).click()
  await expect.poll(async () => JSON.stringify((await readAssembly(page)).placements['I2'])).not.toBe(swungTo)
  await page.keyboard.press('Enter')
  await expect(mateDialog(page)).toHaveCount(0)
  await expect(mateRows(page)).toHaveCount(1)
  await expect(mateRows(page).first()).toHaveAttribute('data-mate-row', mateId!)
  await expect(mateRows(page).first()).toContainText('Revolute 1')

  // a Derived feature in a new Part Studio brings the Arm over with the Arm's volume
  await page.getByRole('button', { name: 'Add tab' }).click()
  await page.getByRole('menuitem', { name: /^Create Part Studio/ }).click()
  await expect(page.locator('.tab-button[aria-current="page"]')).toHaveAttribute('data-kind', 'studio')
  const tabs = async () => ((await (await page.request.get(`/documents/${id}/tabs`)).json()) as { tabs: { id: string; kind: string }[] }).tabs
  await expect.poll(async () => (await tabs()).filter((t) => t.kind === 'studio').length).toBe(2)
  const derived = (await tabs()).filter((t) => t.kind === 'studio').at(-1)!.id
  expect(derived).not.toBe(studio)
  await page.locator('.desktop-toolbar').getByRole('button', { name: 'Derived', exact: true }).click()
  const dialog = page.getByRole('dialog', { name: /^Derived/ })
  await expect(dialog).toBeVisible()
  await dialog.locator(`[data-picker-studio="${studio}"]`).click()
  await dialog.getByRole('checkbox', { name: ARM.name }).click()
  await expect(dialog.getByRole('tab', { name: 'Parts (1)' })).toBeVisible()
  await page.locator('.dialog-header').getByRole('button', { name: 'Accept', exact: true }).click()
  await expect(dialog).toHaveCount(0)
  await expect(page.locator('.part-select[data-part]')).toHaveCount(1)
  await expect(page.locator('.part-select[data-part]').first()).toContainText(ARM.name)
  await expect.poll(async () => (await measureTab(page.request, NAME, derived)).length).toBe(1)
  const [made] = await measureTab(page.request, NAME, derived)
  expect(made!.volume).toBeCloseTo(volumes[1]!, 3)
})
})

// ---- Tablet mode: pen to draw, finger to tap and turn, the strip and the panels only (no keys, no mouse)
const PEN = 10
const padKeys = async (page: Page, ...names: string[]) => {
  for (const n of names) await page.getByTestId('pad').getByRole('button', { name: n, exact: true }).click()
}
const penTap = async (page: Page, at: Point) => {
  await sendPointer(page, [{ phase: 'down', kind: 'pen', id: PEN, ...at }])
  await sendPointer(page, [{ phase: 'up', kind: 'pen', id: PEN, ...at, pressure: 0 }])
}

/** One part in Tablet mode: the sketch drawn with the pen (rectangle, circle), Done, the region tapped with the pen, Extrude from the Create group. */
async function makePartTablet(page: Page, o: typeof PLATE & { centre?: number }, n: number): Promise<void> {
  await page.locator('[data-tool="sketch"]').click()
  await page.getByRole('dialog', { name: 'Sketch on which plane?' }).getByRole('button', { name: 'Top', exact: true }).click()
  await expect(page.locator('[data-strip="sketch"]')).toBeVisible({ timeout: 20_000 })
  await page.waitForFunction(() => (window.__freeshapeViewport?.sketch?.paints ?? 0) > 0)
  await chooseWithRing(page, 'rectangle')
  await place(page, await screenFor(page, o.rect[0], o.rect[1]))
  await place(page, await screenFor(page, o.rect[2], o.rect[3]))
  await expect.poll(async () => (await settledSketch(page)).stats.lines).toBe(4)
  await chooseWithRing(page, 'circle')
  const c = (o as { centre?: number }).centre ?? 0
  await place(page, await screenFor(page, c, 0))
  await place(page, await screenFor(page, c + o.hole, 0))
  await expect.poll(async () => (await settledSketch(page)).stats.circles).toBe(1)
  const rev = (await readViewport(page)).revision ?? 0
  await page.getByTestId('sketch-done').click()
  await expect(page.locator('[data-strip="feature"]')).toBeVisible({ timeout: 20_000 })
  await page.waitForFunction((r) => (window.__freeshapeViewport?.revision ?? 0) > r, rev)
  await expect(features(page)).toHaveCount(n * 2 - 1)
  await penTap(page, await regionSpot(page, o.pick))
  await expect(page.getByTestId('selection-count')).toHaveText('1 region')
  await page.locator('.tool-strip').getByRole('button', { name: /^Create/ }).click()
  await page.getByRole('menuitem', { name: /^Extrude/ }).click()
  const dialog = page.getByRole('dialog')
  await expect(dialog.getByTestId('dialog-form')).toContainText(/Region 1 of Sketch/)
  await dialog.getByRole('radio', { name: 'New', exact: true }).click()
  if ((await page.getByTestId('pad').count()) === 0) await page.getByRole('button', { name: /^Depth/ }).click()
  await expect(page.getByTestId('pad')).toBeVisible()
  await padKeys(page, ...String(o.depth).split(''), 'Enter')
  await expect(page.getByRole('button', { name: new RegExp(`^Depth, ${o.depth} mm`) })).toBeVisible()
  await dialog.getByRole('button', { name: 'Accept', exact: true }).click()
  await expect(page.getByRole('dialog')).toHaveCount(0)
  await expect.poll(async () => (await readViewport(page)).parts).toBe(n)
}

test.describe('Tablet mode', () => {
  test('a hinge made from nothing in Tablet mode: pen-drawn parts, the Insert panel, an origin connector, a Revolute from the strip, a finger turns the Arm about the pin; then Derived', async ({ page }) => {
    test.setTimeout(150_000)
    await closeAll(page.request)
    await page.goto('/')
    await page.getByRole('button', { name: 'New Document' }).click()
    await page.getByRole('textbox', { name: 'Name' }).fill(NAME)
    await page.getByRole('button', { name: 'Create' }).click()
    await expect(page.getByTestId('link-status')).toHaveText('Connected', { timeout: 30_000 })
    await page.waitForFunction(() => window.__freeshapeViewport !== undefined)
    const id = await idOf(page.request, NAME)
    await makePartTablet(page, PLATE, 1)
    await makePartTablet(page, ARM, 2)
    const studio = ((await (await page.request.get(`/documents/${id}/tabs`)).json()) as { tabs: { id: string }[] }).tabs[0]!.id
    const volumes = (await measureTab(page.request, NAME, studio)).map((p) => p.volume)
    expect(volumes[0]).toBeCloseTo(16 * 10 * 10 - Math.PI * 2.5 ** 2 * 10, 3)
    expect(volumes[1]).toBeCloseTo(8 * 8 * 6 - Math.PI * 2.5 ** 2 * 6, 3)
    for (const [from, to] of [['Part 1', PLATE.name], ['Part 2', ARM.name]] as const) {
      await longPressPart(page, from)
      await page.getByRole('menuitem', { name: /^Rename/ }).click()
      const field = page.getByRole('textbox', { name: 'Name' })
      await field.fill(to)
      await field.press('Enter')
      await expect(partRow(page, new RegExp(`^${to}$`))).toBeVisible()
    }

    // an Assembly tab from the bottom strip's +, the strip's Insert, a tap on a part and Insert for each
    await page.getByRole('button', { name: 'Add tab' }).click()
    await page.getByRole('menuitem', { name: /^Assembly$/ }).click()
    await expect(page.getByTestId('assembly-panel')).toBeVisible()
    const insert = page.locator('[data-strip="assembly"] [data-tool="insert"]')
    await insert.click()
    await expect(page.getByTestId('insert-panel')).toBeVisible()
    for (const name of [PLATE.name, ARM.name]) {
      await page.locator('[data-picker-part]', { hasText: new RegExp(`^${name}$`) }).click()
      await page.locator('[data-insert-go]').click()
      await expect(page.getByTestId('insert-said')).toHaveText(`Inserted ${name}`)
    }
    await insert.click()
    await expect(page.getByTestId('insert-panel')).toHaveCount(0)
    await expect(page.locator('[data-instance-row]')).toHaveCount(2)
    await page.locator('[data-tool="fit"]').click()
    await settledAssembly(page)

    // the Arm's origin connector from the long-press popover of its row
    const row = (await page.locator('button[data-instance="I2"]').boundingBox())!
    await page.mouse.move(row.x + row.width / 2, row.y + row.height / 2)
    await page.mouse.down()
    await page.getByRole('menu').waitFor()
    await page.mouse.up()
    await page.getByRole('menuitem', { name: /connector/i }).click()
    await expect.poll(async () => (await readAssembly(page)).connectors).toBe(1)

    // the strip's Mate group, Revolute; the dialog is in the left column and the pins are clear of it; two pen taps on the pin holes
    const start = (await readAssembly(page)).placements
    await page.locator('[data-group="mate"]').click({ position: { x: 20, y: 20 } })
    await page.getByRole('menuitem', { name: /Revolute/ }).click()
    await expect(mateDialog(page)).toBeVisible()
    const field = (name: string) => mateDialog(page).getByRole('group', { name })
    await penTap(page, await holeSpot(page, 'I1', [0, 0, 10], 2.5))
    await expect(field('First mate connector').getByTestId('sel-chip')).toContainText('circular edge')
    await penTap(page, await holeSpot(page, 'I2', [14, 0, 6], 2.5))
    await expect(field('Second mate connector').getByTestId('sel-chip')).toContainText('circular edge')
    await expect.poll(async () => JSON.stringify((await readAssembly(page)).placements['I2'])).not.toBe(JSON.stringify(start['I2']))
    await mateDialog(page).getByRole('button', { name: 'Accept', exact: true }).click()
    await expect(mateDialog(page)).toHaveCount(0)
    await expect(mateRows(page)).toHaveCount(1)
    await expect(mateRows(page).first()).toContainText('Revolute 1')
    const placed = await settledAssembly(page)
    const pin = apply(placed.placements['I1']!, [0, 0, 10])
    const armHole = apply(placed.placements['I2']!, [14, 0, 6])
    expect(Math.hypot(armHole[0]! - pin[0]!, armHole[1]! - pin[1]!)).toBeLessThan(1e-3)

    // a finger turns the Arm's ring a quarter of the way round
    await page.locator('button[data-instance="I2"]').click()
    await expect(page.getByTestId('gizmo')).toBeVisible()
    const before = (await settledAssembly(page)).placements
    let swung: M4 | null = null
    for (const axis of [2, 0, 1]) {
      const g = await gizmoOf(page)
      const ring = g.axes[axis]?.turn
      if (!ring) continue
      const dx = ring.x - g.origin.x
      const dy = ring.y - g.origin.y
      const steps = []
      for (let k = 0; k <= 8; k++) {
        const ang = (Math.PI / 4) * (k / 8)
        steps.push({ phase: k === 0 ? ('down' as const) : ('move' as const), kind: 'touch' as const, id: 5, x: g.origin.x + dx * Math.cos(ang) - dy * Math.sin(ang), y: g.origin.y + dx * Math.sin(ang) + dy * Math.cos(ang) })
      }
      steps.push({ phase: 'up' as const, kind: 'touch' as const, id: 5, x: steps[8]!.x, y: steps[8]!.y })
      await sendPointer(page, steps)
      await expect.poll(async () => (await readAssembly(page)).gizmo?.active ?? null).toBeNull()
      try {
        await expect.poll(async () => turnedBy(motion(before['I2']!, (await readAssembly(page)).placements['I2']!)), { timeout: 10_000 }).toBeGreaterThan(5)
        swung = motion(before['I2']!, (await settledAssembly(page)).placements['I2']!)
        break
      } catch {
        // that ring did not move the Arm: the next one
      }
    }
    expect(swung, 'a ring turns the Arm').not.toBeNull()
    for (const p of [pin, [pin[0]!, pin[1]!, pin[2]! + 5]]) {
      const q = apply(swung!, p)
      expect(Math.hypot(q[0]! - p[0]!, q[1]! - p[1]!, q[2]! - p[2]!)).toBeLessThan(1e-3)
    }

    // Derived from the Create group in a new Part Studio
    await page.getByRole('button', { name: 'Add tab' }).click()
    await page.getByRole('menuitem', { name: /^Part Studio$/ }).click()
    await expect(page.locator('.tab-button[aria-current="page"]')).toHaveAttribute('data-kind', 'studio')
    const tabs = async () => ((await (await page.request.get(`/documents/${id}/tabs`)).json()) as { tabs: { id: string; kind: string }[] }).tabs
    await expect.poll(async () => (await tabs()).filter((t) => t.kind === 'studio').length).toBe(2)
    const derived = (await tabs()).filter((t) => t.kind === 'studio').at(-1)!.id
    await page.locator('.tool-strip').getByRole('button', { name: /^Create/ }).click()
    await page.getByRole('menuitem', { name: /^Derived/ }).click()
    const dialog = page.getByRole('dialog', { name: /^Derived/ })
    await expect(dialog).toBeVisible()
    await dialog.locator(`[data-picker-studio="${studio}"]`).click()
    await dialog.getByRole('checkbox', { name: ARM.name }).click()
    await expect(dialog.getByRole('tab', { name: 'Parts (1)' })).toBeVisible()
    await page.locator('.dialog-header').getByRole('button', { name: 'Accept', exact: true }).click()
    await expect(dialog).toHaveCount(0)
    await expect(page.locator('.part-select[data-part]')).toHaveCount(1)
    await expect.poll(async () => (await measureTab(page.request, NAME, derived)).length).toBe(1)
    expect((await measureTab(page.request, NAME, derived))[0]!.volume).toBeCloseTo(volumes[1]!, 3)
  })
})
