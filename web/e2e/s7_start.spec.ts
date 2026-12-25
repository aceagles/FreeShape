import { expect, test } from '@playwright/test'
import type { Page } from '@playwright/test'
import { openApp } from './support/app.ts'
import { closeAll, idOf } from './support/docs.ts'
import { featureMenu } from './support/features.ts'
import { faceSpots } from './support/pick.ts'
import type { Spot } from './support/pick.ts'
import { chooseWithRing, place, regionSpot, screenFor } from './support/draw.ts'
import { fingerTap, penStroke } from './support/pointer.ts'
import { settledSketch } from './support/sketch.ts'
import { readViewport, settled } from './support/viewport.ts'

// Slice S7, starting a sketch, editing one and using its regions (card I7.13) against `freeshape serve`: the Sketch tool with
// nothing selected opens on Top, with Top, Front and Right offered under the view cube (FS-78); a rectangle is drawn with the pen; Done returns to the Part Studio, where a pen Commit
// inside the new region selects it and Extrude takes it. Edit on a sketch feature opens it, and Cancel asks before it drops changes.

test.afterEach(async ({ page }) => closeAll(page.request))

const features = (page: Page) => page.locator('.panel-row[data-feature]')
/** The open sketch's plane selector, under the view cube (FS-78). */
const planes = (page: Page) => page.getByRole('radiogroup', { name: 'Sketch plane' })
const plane = (page: Page, name: string) => planes(page).getByRole('radio', { name, exact: true })

test('Sketch with nothing selected opens on Top without asking; draw, Done, pick the region with the pen, and Extrude takes it', async ({ page }) => {
  await openApp(page)
  await expect.poll(() => features(page).count()).toBeGreaterThan(0)
  const before = await features(page).count()
  await page.locator('[data-tool="sketch"]').click()
  await expect(page.locator('[data-strip="sketch"]')).toBeVisible({ timeout: 20_000 })
  await expect(page.getByRole('dialog')).toHaveCount(0)
  await expect(planes(page).getByRole('radio')).toHaveText(['Top', 'Front', 'Right'])
  await expect(plane(page, 'Top')).toHaveAttribute('aria-checked', 'true')
  await page.waitForFunction(() => (window.__freeshapeViewport?.sketch?.paints ?? 0) > 0)
  // a rectangle clear of the bracket (the Bracket lies at x 0 to 60), so nothing hides its region afterwards
  await chooseWithRing(page, 'rectangle')
  await place(page, await screenFor(page, -30, -10))
  await place(page, await screenFor(page, -10, 10))
  await expect.poll(async () => (await settledSketch(page)).stats.lines).toBe(4)
  const rev = (await readViewport(page)).revision!
  await page.getByTestId('sketch-done').click()
  await expect(page.locator('[data-strip="feature"]')).toBeVisible({ timeout: 20_000 })
  await page.waitForFunction((r) => (window.__freeshapeViewport?.revision ?? 0) > r, rev)
  await expect(features(page)).toHaveCount(before + 1)
  await expect(page.getByTestId('selection-count')).toHaveText('Nothing selected')

  // the region lies on the Top plane at x -30 to -10, y -10 to 10: find it in the view and press the pen there
  const at = await regionSpot(page)
  const hit = await page.evaluate(({ x, y }) => window.__freeshapeViewport!.pickAt(x, y, 'pen'), at)
  expect(hit).toMatchObject({ kind: 'region', index: 0 })
  await penStroke(page, at, at)
  await expect(page.getByTestId('selection-count')).toHaveText('1 region')
  const sel = (await readViewport(page)).selection
  expect(sel.items.map((i) => [i.kind, i.index])).toEqual([['region', 0]])

  // Extrude takes the region from the selection
  await page.locator('.tool-strip').getByRole('button', { name: /^Create/ }).click()
  await page.getByRole('menuitem', { name: /^Extrude/ }).click()
  const dialog = page.getByRole('dialog')
  await expect(dialog.getByTestId('dialog-form')).toContainText(/Region 1 of Sketch/)
  // tap the field: its region is lit in the view, as a face is (the view draws the dialog's base, which has the sketch)
  await dialog.locator('[data-testid^="sel-"]').first().getByRole('button', { name: /Tap, then pick/ }).click()
  await expect.poll(async () => (await readViewport(page)).selection.items.map((i) => i.kind), { timeout: 15_000 }).toEqual(['region'])
  // the dialog's preview is drawn: a ghost of the extrusion over the base
  await expect.poll(async () => (await readViewport(page)).preview, { timeout: 15_000 }).not.toBeNull()
  const rev2 = (await readViewport(page)).revision!
  await dialog.getByRole('button', { name: 'Accept', exact: true }).click()
  await expect(page.getByRole('dialog')).toHaveCount(0)
  await page.waitForFunction((r) => (window.__freeshapeViewport?.revision ?? 0) > r, rev2)
  await expect(features(page)).toHaveCount(before + 2)
})

// FS-78: the plane is chosen after the sketch has started, not before. The rectangle is drawn on Top, the selector moves the
// sketch to Front with it, and Done stores the sketch there.
test('the plane selector moves an open sketch from Top to Front with what is drawn, by finger, and Done stores it there', async ({ page }, info) => {
  await openApp(page)
  await expect.poll(() => features(page).count()).toBeGreaterThan(0)
  const before = await features(page).count()
  await page.locator('[data-tool="sketch"]').tap()
  await expect(page.locator('[data-strip="sketch"]')).toBeVisible({ timeout: 20_000 })
  await page.waitForFunction(() => (window.__freeshapeViewport?.sketch?.tilt ?? 1) < 1e-3)
  expect(Math.abs((await settled(page)).camera.back[2])).toBeGreaterThan(0.999)
  await chooseWithRing(page, 'rectangle')
  await place(page, await screenFor(page, -30, -10))
  await place(page, await screenFor(page, -10, 10))
  await expect.poll(async () => (await settledSketch(page)).stats.lines).toBe(4)

  // the selector is under Show constraints, inside the view, clear of the chips; a finger can hit each plane
  await page.screenshot({ path: info.outputPath('plane-selector-top.png') })
  const group = (await planes(page).boundingBox())!
  const shown = (await page.getByTestId('show-constraints').boundingBox())!
  const chip = (await page.getByTestId('sketch-status').boundingBox())!
  expect(group.y).toBeGreaterThanOrEqual(shown.y + shown.height)
  expect(group.x).toBeGreaterThanOrEqual(chip.x + chip.width)
  expect(group.x + group.width).toBeLessThanOrEqual(1024)
  for (const n of ['Top', 'Front', 'Right']) {
    const b = (await plane(page, n).boundingBox())!
    expect(b.height).toBeGreaterThanOrEqual(44)
    expect(b.width).toBeGreaterThanOrEqual(44)
  }

  await plane(page, 'Front').tap()
  await expect(plane(page, 'Front')).toHaveAttribute('aria-checked', 'true')
  await expect(plane(page, 'Top')).toHaveAttribute('aria-checked', 'false')
  // the view turns square to Front (it looks along y), and the rectangle came with the sketch
  await page.waitForFunction(() => {
    const v = window.__freeshapeViewport
    return v?.sketch != null && v.sketch.tilt < 1e-3 && Math.abs(v.camera.back[1]) > 0.999
  })
  expect((await settledSketch(page)).stats.lines).toBe(4)
  await page.screenshot({ path: info.outputPath('plane-selector-front.png') })
  // the plane change is a step: Undo takes it back and leaves the rectangle, Redo makes it again
  await page.getByRole('button', { name: 'Undo', exact: true }).tap()
  await expect(plane(page, 'Top')).toHaveAttribute('aria-checked', 'true')
  await page.waitForFunction(() => {
    const v = window.__freeshapeViewport
    return v?.sketch != null && v.sketch.tilt < 1e-3 && Math.abs(v.camera.back[2]) > 0.999
  })
  expect((await settledSketch(page)).stats.lines).toBe(4)
  await page.getByRole('button', { name: 'Redo', exact: true }).tap()
  await expect(plane(page, 'Front')).toHaveAttribute('aria-checked', 'true')
  await page.waitForFunction(() => Math.abs(window.__freeshapeViewport?.camera.back[1] ?? 0) > 0.999)
  expect((await settledSketch(page)).stats.lines).toBe(4)
  const name = (await page.getByTestId('sketch-status').locator('.sketch-name').textContent())!

  const rev = (await readViewport(page)).revision!
  await page.getByTestId('sketch-done').click()
  await expect(page.locator('[data-strip="feature"]')).toBeVisible({ timeout: 20_000 })
  await page.waitForFunction((r) => (window.__freeshapeViewport?.revision ?? 0) > r, rev)
  await expect(features(page)).toHaveCount(before + 1)
  // stored on Front: opened again, the sketch says so
  await featureMenu(page, name, 'Edit')
  await expect(page.locator('[data-strip="sketch"]')).toBeVisible({ timeout: 20_000 })
  await expect(plane(page, 'Front')).toHaveAttribute('aria-checked', 'true')
  await page.getByTestId('sketch-cancel').click()
  await expect(page.locator('[data-strip="feature"]')).toBeVisible()

  // and the next new sketch starts where this one ended up
  await page.locator('[data-tool="sketch"]').tap()
  await expect(page.locator('[data-strip="sketch"]')).toBeVisible({ timeout: 20_000 })
  await expect(plane(page, 'Front')).toHaveAttribute('aria-checked', 'true')
  await page.getByTestId('sketch-cancel').click()
  await expect(page.locator('[data-strip="feature"]')).toBeVisible()
})

test('Edit on a sketch feature opens it; Cancel asks before it drops a change, and Done returns to the Part Studio', async ({ page }) => {
  await openApp(page)
  await featureMenu(page, 'Bracket profile', 'Edit')
  await expect(page.locator('[data-strip="sketch"]')).toBeVisible({ timeout: 20_000 })
  await page.waitForFunction(() => (window.__freeshapeViewport?.sketch?.paints ?? 0) > 0)
  await expect(page.getByTestId('sketch-status')).toContainText('Bracket profile')
  // nothing changed yet: Cancel goes straight back
  await page.getByTestId('sketch-cancel').click()
  await expect(page.locator('[data-strip="feature"]')).toBeVisible()
  await expect(page.getByRole('dialog', { name: 'Discard this sketch?' })).toHaveCount(0)

  await featureMenu(page, 'Bracket profile', 'Edit')
  await expect(page.locator('[data-strip="sketch"]')).toBeVisible({ timeout: 20_000 })
  await page.waitForFunction(() => (window.__freeshapeViewport?.sketch?.paints ?? 0) > 0)
  // a point drawn is a change
  await chooseWithRing(page, 'point')
  await place(page, await screenFor(page, 20, 30))
  await expect.poll(async () => (await settledSketch(page)).stats.points).toBeGreaterThan(0)
  await page.getByTestId('sketch-cancel').click()
  const ask = page.getByRole('dialog', { name: 'Discard this sketch?' })
  await expect(ask).toBeVisible()
  await ask.getByRole('button', { name: 'Keep sketching' }).click()
  await expect(page.locator('[data-strip="sketch"]')).toBeVisible()
  await page.getByTestId('sketch-cancel').click()
  await page.getByRole('dialog', { name: 'Discard this sketch?' }).getByRole('button', { name: 'Discard' }).click()
  await expect(page.locator('[data-strip="feature"]')).toBeVisible()
  await expect(page.locator('[data-strip="sketch"]')).toHaveCount(0)
})

test('with the Top plane selected, Sketch opens on it without asking', async ({ page }) => {
  await openApp(page)
  // with nothing selected a sketch would start on Front here (the plane kept from the last new sketch): Top comes from the selection
  await page.evaluate(() => window.localStorage.setItem('freeshape.sketch.plane', 'Front'))
  // a plane is picked where the pen finds one and no face or edge is: scan the view for a plane pick
  const cam = (await settled(page)).camera
  const grid: Spot[] = []
  for (let y = 8; y < cam.height; y += 12) for (let x = 8; x < cam.width; x += 12) grid.push({ x, y })
  const hits = await page.evaluate((g) => g.map((s) => window.__freeshapeViewport!.pickAt(s.x, s.y, 'pen')), grid)
  const i = hits.findIndex((h) => h?.kind === 'plane' && h.key === 'Top')
  expect(i).toBeGreaterThanOrEqual(0)
  await penStroke(page, grid[i]!, grid[i]!)
  await expect(page.getByTestId('selection-count')).toHaveText('1 plane')
  await page.locator('[data-tool="sketch"]').click()
  await expect(page.locator('[data-strip="sketch"]')).toBeVisible({ timeout: 20_000 })
  await expect(plane(page, 'Top')).toHaveAttribute('aria-checked', 'true')
  // the view is square to the Top plane: it looks along z
  await page.waitForFunction(() => (window.__freeshapeViewport?.sketch?.tilt ?? 1) < 1e-3)
  const back = (await settled(page)).camera.back
  expect(Math.abs(back[2])).toBeGreaterThan(0.999)
})

// F12: on the iPad a flat face picked by finger or Pencil, then Sketch pressed the same way, opened no sketch (the client
// wrapped the refs route's plane reference in a second one, the server refused it, and nothing was said)
async function flatFaceSpot(page: Page, pointer: 'pen' | 'touch'): Promise<Spot> {
  const doc = await idOf(page.request, 'Bracket')
  const spots = await faceSpots(page, page.request, pointer)
  for (const s of spots) {
    const hit = await page.evaluate((s) => window.__freeshapeViewport!.pickAt(s.x, s.y, s.pointer), { ...s, pointer })
    if (hit?.kind !== 'face') continue
    const r = await page.request.post(`/documents/${doc}/tabs/T1/refs`, { data: { picks: [{ part: hit.part, kind: 'face', index: hit.index + 1, want: ['plane'] }] } })
    const items = ((await r.json()) as { items: { ok: boolean }[] }).items
    if (items[0]?.ok) return s
  }
  throw new Error('no flat face of the Bracket is in view')
}

/** A press on a button as the Pencil makes it: pointerdown and pointerup of kind pen, then the click the browser follows them with. */
async function penPress(page: Page, selector: string): Promise<void> {
  const box = (await page.locator(selector).first().boundingBox())!
  await page.evaluate(
    ({ selector, x, y }) => {
      const el = document.querySelector(selector)!
      const o = { bubbles: true, cancelable: true, composed: true, pointerId: 10, pointerType: 'pen', isPrimary: true, clientX: x, clientY: y, button: 0 }
      el.dispatchEvent(new PointerEvent('pointerdown', { ...o, buttons: 1, pressure: 0.5 }))
      el.dispatchEvent(new PointerEvent('pointerup', { ...o, buttons: 0, pressure: 0 }))
      el.dispatchEvent(new MouseEvent('click', { bubbles: true, cancelable: true, clientX: x, clientY: y, detail: 1 }))
    },
    { selector, x: box.x + box.width / 2, y: box.y + box.height / 2 },
  )
}

for (const input of ['finger', 'pen'] as const) {
  test(`with a flat face picked by the ${input}, Sketch pressed by the ${input} opens on that face (F12)`, async ({ page }) => {
    await openApp(page)
    const at = await flatFaceSpot(page, input === 'finger' ? 'touch' : 'pen')
    if (input === 'finger') await fingerTap(page, at)
    else await penStroke(page, at, at)
    await expect(page.getByTestId('selection-count')).toHaveText('1 face')
    if (input === 'finger') await page.locator('[data-tool="sketch"]').tap()
    else await penPress(page, '[data-tool="sketch"]')
    await expect(page.locator('[data-strip="sketch"]')).toBeVisible({ timeout: 20_000 })
    await expect(page.getByRole('dialog')).toHaveCount(0)
    // the view turns square to the face
    await page.waitForFunction(() => (window.__freeshapeViewport?.sketch?.tilt ?? 1) < 1e-3)
    await page.getByTestId('sketch-cancel').click()
    await expect(page.locator('[data-strip="feature"]')).toBeVisible()
  })
}
