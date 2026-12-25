import { resolve } from 'node:path'
import type { Page } from '@playwright/test'
import { expect, test } from '@playwright/test'
import { openApp } from './support/app.ts'
import { closeAll, measureTab } from './support/docs.ts'
import { place, screenFor } from './support/draw.ts'
import { project } from './support/pick.ts'
import { sendPointer } from './support/pointer.ts'
import { openNewSketch, settledSketch } from './support/sketch.ts'
import { settled } from './support/viewport.ts'

// Browser Parity P3, card I3.9: Text in the sketch's Draw group. A Commit places the text's corner and opens the dialog (the text in
// a plain input, the size and angle on the pad, the font from /fonts, Bold and Italic); Accept sends sketch.text. The view draws the
// letters from the outlines the server sends with the sketch; a Commit on a text (its box picks it) edits it with sketch.text.set; and
// the text's region is extruded like any other. A new sketch on Top, never committed but in the last test, so the spec shares the
// served copy with the other p3 specs. Tablet mode (1024 x 768, pen).

/** A 20 mm square of four lines, as a DXF file (card I3.10). */
const SQUARE_DXF = resolve(import.meta.dirname, 'fixtures/square.dxf')

test.afterEach(async ({ page }) => closeAll(page.request))

type Msg = Record<string, unknown>
/** The sketch messages the page sends and the server answers, as the socket carries them. */
function wire(page: Page): { sent: Msg[]; got: Msg[] } {
  const sent: Msg[] = []
  const got: Msg[] = []
  const take = (payload: string | Buffer, into: Msg[]) => {
    if (typeof payload !== 'string') return
    try {
      const m = JSON.parse(payload) as Msg
      if (typeof m['type'] === 'string' && m['type'].startsWith('sketch.')) into.push(m)
    } catch {
      // not JSON
    }
  }
  page.on('websocket', (ws) => {
    ws.on('framesent', (f) => take(f.payload, sent))
    ws.on('framereceived', (f) => take(f.payload, got))
  })
  return { sent, got }
}

/** The box of a text's outlines in the newest sketch state that has them: its width and height in mm. */
function boxOf(got: Msg[], id: string): { w: number; h: number; u0: number; v0: number; u1: number; v1: number } | null {
  const m = [...got].reverse().find((x) => typeof (x['outlines'] as Record<string, unknown> | undefined)?.[id] === 'object')
  const loops = (m?.['outlines'] as Record<string, [number, number][][]> | undefined)?.[id]
  if (!loops) return null
  const pts = loops.flat()
  const u = pts.map((p) => p[0])
  const v = pts.map((p) => p[1])
  const [u0, u1, v0, v1] = [Math.min(...u), Math.max(...u), Math.min(...v), Math.max(...v)]
  return { w: u1 - u0, h: v1 - v0, u0, v0, u1, v1 }
}

/** The text entity ids of the newest sketch state. */
function textIds(got: Msg[]): string[] {
  const m = [...got].reverse().find((x) => typeof x['sketch'] === 'object' && x['sketch'] !== null)
  const ents = ((m?.['sketch'] as { entities?: Record<string, { type: string }> } | undefined)?.entities ?? {}) as Record<string, { type: string }>
  return Object.keys(ents).filter((k) => ents[k]!.type === 'text')
}

async function chooseText(page: Page): Promise<void> {
  await page.locator('.tool-strip').getByRole('button', { name: /^Draw/ }).click()
  await page.getByRole('menu', { name: 'Draw' }).getByRole('menuitem', { name: /^Text/ }).click()
}

/** Set a number of the dialog on the pad: tap its row, type, Enter. */
async function setOnPad(page: Page, row: 'Size' | 'Angle', digits: string): Promise<void> {
  await page.getByRole('button', { name: new RegExp(`^${row}, `) }).click()
  await expect(page.locator('.pad-field-label')).toHaveText(row)
  await page.keyboard.type(digits)
  await page.keyboard.press('Enter')
  await expect(page.getByTestId('pad')).toHaveCount(0)
}

/** Where a pen lifted on this sketch point picks, in the view as it is now. */
const drawnText = (page: Page) => page.locator('.sketch-layer g[data-kind="text"]')

test('placing FS at size 10 puts a text in the sketch and draws its outlines; editing it to size 20 doubles the box', async ({ page }) => {
  const w = wire(page)
  await openApp(page)
  await openNewSketch(page, 'Top')
  await chooseText(page)
  await expect(page.getByTestId('text-hint')).toBeVisible()

  // a Commit on empty sketch places the corner and opens the dialog; the text is typed in the one text input
  await place(page, await screenFor(page, -30, -5))
  const dialog = page.getByRole('dialog', { name: 'Text' })
  await expect(dialog).toBeVisible()
  await dialog.getByRole('textbox', { name: 'Text' }).fill('FS')
  await setOnPad(page, 'Size', '10')
  await expect(dialog.getByRole('combobox', { name: 'Font' })).toBeVisible()
  await dialog.getByRole('button', { name: 'Accept' }).click()

  await expect.poll(() => w.sent.find((m) => m['type'] === 'sketch.text')).toEqual(expect.objectContaining({ type: 'sketch.text', text: 'FS', size: 10, bold: false, italic: false, angle: 0 }))
  const sent = w.sent.find((m) => m['type'] === 'sketch.text')!
  expect(sent['at']).toEqual([expect.closeTo(-30, 3), expect.closeTo(-5, 3)])
  await expect.poll(async () => (await settledSketch(page)).stats.texts).toBe(1)
  await expect(page.getByRole('dialog', { name: 'Text' })).toHaveCount(0)
  // the view draws the letters from the outlines
  const [id] = textIds(w.got)
  expect(id).toBeDefined()
  await expect(drawnText(page)).toHaveCount(1)
  await expect.poll(async () => (await drawnText(page).locator('path[fill-rule="evenodd"]').getAttribute('d'))?.length ?? 0).toBeGreaterThan(40)
  const small = boxOf(w.got, id!)!
  expect(small.h).toBeGreaterThan(5)
  expect(small.h).toBeLessThan(11)
  // the letters start at the corner, give or take the first letter's side bearing
  expect(small.u0).toBeGreaterThan(-31)
  expect(small.u0).toBeLessThan(-28)

  // a Commit in the text's box opens the dialog on it; size 20 goes with sketch.text.set and the box doubles
  const mid = await screenFor(page, (small.u0 + small.u1) / 2, (small.v0 + small.v1) / 2)
  await place(page, mid)
  await expect(dialog).toBeVisible()
  await expect(dialog.getByRole('textbox', { name: 'Text' })).toHaveValue('FS')
  await expect(page.getByRole('button', { name: /^Size, 10/ })).toBeVisible()
  await setOnPad(page, 'Size', '20')
  await dialog.getByRole('button', { name: 'Accept' }).click()
  await expect.poll(() => w.sent.find((m) => m['type'] === 'sketch.text.set')).toEqual(expect.objectContaining({ entity: id, size: 20, text: 'FS' }))
  await expect.poll(() => boxOf(w.got, id!)!.h).toBeGreaterThan(small.h * 1.8)
  const big = boxOf(w.got, id!)!
  expect(big.w / small.w).toBeCloseTo(2, 1)
  expect(big.h / small.h).toBeCloseTo(2, 1)
  expect((await settledSketch(page)).stats.texts).toBe(1)
  await page.getByTestId('sketch-cancel').click()
})

test('an empty text and a size of zero are refused in words without sending; Cancel sends nothing', async ({ page }) => {
  const w = wire(page)
  await openApp(page)
  await openNewSketch(page, 'Top')
  await chooseText(page)
  await place(page, await screenFor(page, -30, -5))
  const dialog = page.getByRole('dialog', { name: 'Text' })
  await expect(dialog).toBeVisible()
  // nothing typed: the dialog says so without sending
  await dialog.getByRole('button', { name: 'Accept' }).click()
  await expect(page.getByTestId('text-refusal')).toContainText('Type the text')
  expect(w.sent.filter((m) => m['type'] === 'sketch.text')).toHaveLength(0)
  // a size of zero is not sent as a size
  await dialog.getByRole('textbox', { name: 'Text' }).fill('Hi')
  await page.getByRole('button', { name: /^Size, / }).click()
  await page.keyboard.type('0')
  await page.keyboard.press('Enter')
  await expect(page.getByTestId('text-pad-refusal')).toContainText('above zero')
  // the pad stays on the number; a good one goes back to the form with the text kept
  await page.keyboard.press('Backspace')
  await page.keyboard.type('5')
  await page.keyboard.press('Enter')
  await expect(page.getByRole('textbox', { name: 'Text' })).toHaveValue('Hi')
  await expect(page.getByRole('button', { name: /^Size, 5/ })).toBeVisible()
  await dialog.getByRole('button', { name: 'Cancel' }).click()
  await expect(page.getByRole('dialog', { name: 'Text' })).toHaveCount(0)
  expect(w.sent.filter((m) => m['type'] === 'sketch.text')).toHaveLength(0)
  expect((await settledSketch(page)).stats.texts).toBe(0)
  await page.getByTestId('sketch-cancel').click()
})

test('an Extrude of the text region builds a solid', async ({ page }) => {
  test.setTimeout(240_000)
  const w = wire(page)
  await openApp(page)
  const before = (await measureTab(page.request, 'Bracket')).length
  await openNewSketch(page, 'Top')
  await chooseText(page)
  await place(page, await screenFor(page, -40, -5))
  const dialog = page.getByRole('dialog', { name: 'Text' })
  await dialog.getByRole('textbox', { name: 'Text' }).fill('FS')
  await setOnPad(page, 'Size', '10')
  await dialog.getByRole('button', { name: 'Accept' }).click()
  await expect.poll(async () => (await settledSketch(page)).stats.texts).toBe(1)
  const [id] = textIds(w.got)
  const box = boxOf(w.got, id!)!

  await page.getByTestId('sketch-done').click()
  await expect(page.locator('[data-strip="feature"]')).toBeVisible({ timeout: 20_000 })
  await expect(page.locator('.panel-row[data-feature]', { hasText: /Sketch/ }).last()).toBeVisible()

  // the closed sketch draws the letters' curves as it draws its other curves (card I3.14): at least an F and an S outline
  await expect
    .poll(() => page.evaluate((t) => window.__freeshapeViewport!.sketchCurveScreens().filter((c) => c.id.startsWith(`${t}:`)).length, id!))
    .toBeGreaterThanOrEqual(2)

  // a spot of the view that the pen picks as a region of the letters: a grid over the text's box
  const cam = (await settled(page)).camera
  const spots = []
  for (let i = 0; i <= 36; i++) for (let j = 0; j <= 18; j++) spots.push(project(cam, [box.u0 + ((box.u1 - box.u0) * i) / 36, box.v0 + ((box.v1 - box.v0) * j) / 18, 0]))
  const hits = await page.evaluate((g) => g.map((s) => window.__freeshapeViewport!.pickAt(s.x, s.y, 'pen')), spots)
  const at = hits.findIndex((h) => h?.kind === 'region')
  expect(at, 'a spot of the view picks a region of the letters').toBeGreaterThanOrEqual(0)
  const spot = spots[at]!
  await sendPointer(page, [{ phase: 'down', kind: 'pen', id: 10, x: spot.x, y: spot.y }])
  await sendPointer(page, [{ phase: 'up', kind: 'pen', id: 10, x: spot.x, y: spot.y, pressure: 0 }])
  await expect(page.getByTestId('selection-count')).toHaveText('1 region')

  await page.locator('.tool-strip').getByRole('button', { name: /^Create/ }).click()
  await page.getByRole('menuitem', { name: /^Extrude/ }).click()
  const extrude = page.getByRole('dialog')
  await expect(extrude.getByTestId('dialog-form')).toContainText(/Region 1 of Sketch/)
  for (const k of ['Backspace', '5', 'Enter']) await page.getByTestId('pad').getByRole('button', { name: k, exact: true }).click()
  await expect.poll(async () => (await settled(page)).preview, { timeout: 15_000 }).not.toBeNull()
  await extrude.getByRole('button', { name: 'Accept', exact: true }).click()
  await expect(page.getByRole('dialog')).toHaveCount(0)
  await page.waitForFunction(() => window.__freeshapeViewport?.preview === null)

  // the kernel has a solid for the letters: one more part, with a volume
  await expect.poll(async () => (await measureTab(page.request, 'Bracket')).length, { timeout: 30_000 }).toBe(before + 1)
  const parts = await measureTab(page.request, 'Bracket')
  const smallest = Math.min(...parts.map((p) => p.volume))
  expect(smallest).toBeGreaterThan(1)
})

test('Insert DXF/SVG on the strip: the device picks fixtures/square.dxf and the sketch gets 4 lines and one region as one step', async ({ page }) => {
  const w = wire(page)
  await openApp(page)
  await openNewSketch(page, 'Top')
  expect((await settledSketch(page)).stats.lines).toBe(0)
  await page.locator('.tool-strip').getByRole('button', { name: /^Draw/ }).click()
  const [chooser] = await Promise.all([page.waitForEvent('filechooser'), page.getByRole('menu', { name: 'Draw' }).getByRole('menuitem', { name: /^Insert DXF/ }).click()])
  await chooser.setFiles(SQUARE_DXF)
  await expect.poll(async () => (await settledSketch(page)).stats.lines).toBe(4)
  const s = await settledSketch(page)
  expect(s.stats.regions).toBe(1)
  expect(w.got.filter((m) => m['type'] === 'sketch.changed' && (m['made'] as { entities?: string[] } | undefined)?.entities?.length === 4)).toHaveLength(1)
  // one undo step takes the whole square away
  await page.getByRole('button', { name: 'Undo', exact: true }).tap()
  await expect.poll(async () => (await settledSketch(page)).stats.lines).toBe(0)
  await page.getByTestId('sketch-cancel').click()
})
