import { resolve } from 'node:path'
import { inflateSync } from 'node:zlib'
import { expect, test } from '@playwright/test'
import type { Page } from '@playwright/test'
import { openApp } from './support/app.ts'
import { closeAll, removeDocument } from './support/docs.ts'
import { partRow } from './support/parts.ts'
import { pickAll } from './support/pick.ts'
import type { Spot } from './support/pick.ts'
import { settled, viewCanvas, waitForModel } from './support/viewport.ts'

// FS-78: an imported STEP whose solids name their elements alike draws. The two boxes of fixtures/two_boxes.step get one
// name map between them on the server, which the outputs payload carries once, as a "share" node and a "ref" node. The page
// could not read those two tags, so the view stayed blank and the panel said "Loading the features", after the import and
// on every reopen, with no message. Against the real import route and the real outputs: nothing is mocked. Every check is
// on the state the page ends in, polled. With the old decoder this spec fails at the load banner, which now says what
// happened. (The same file inserted into an Assembly was never affected: its payload shares nothing. See s11_assembly_step.)

const PAIR = resolve(import.meta.dirname, 'fixtures/two_boxes.step')
const NAME = 'Spec two boxes'
const explorer = (page: Page) => page.getByRole('dialog', { name: 'Files' })

/** The colour of one pixel of the page (CSS pixels from its top left): the screenshot of a 1 x 1 clip, its PNG inflated. */
async function pixel(page: Page, x: number, y: number): Promise<[number, number, number]> {
  const png = await page.screenshot({ clip: { x: Math.floor(x), y: Math.floor(y), width: 1, height: 1 } })
  const idat = png.indexOf('IDAT') + 4
  const raw = inflateSync(png.subarray(idat, idat + png.readUInt32BE(idat - 8)))
  return [raw[1]!, raw[2]!, raw[3]!]
}

/**
 * The two boxes are on screen: two parts in the scene and in the Parts list, faces of both under the pointer with their
 * Element names, a face's pixel unlike the empty view's, and neither the "Loading" line nor the load banner.
 */
async function expectBothBoxesDrawn(page: Page): Promise<void> {
  await expect(page.getByTestId('load-error-banner')).toHaveCount(0)
  expect((await waitForModel(page)).parts).toBe(2)
  await expect(partRow(page, /./)).toHaveCount(2)
  await expect(page.getByTestId('panel-body')).not.toContainText('Loading the features')
  await expect(page.getByTestId('panel-body')).toContainText('two_boxes.step')

  const cam = (await settled(page)).camera
  const grid: Spot[] = []
  for (let y = 8; y < cam.height; y += 12) for (let x = 8; x < cam.width; x += 12) grid.push({ x, y })
  const hits = await pickAll(page, grid, 'pen', ['face'])
  const faces = hits.flatMap((h, i) => (h?.kind === 'face' ? [{ hit: h, spot: grid[i]! }] : []))
  expect(new Set(faces.map((f) => f.hit.part)).size).toBe(2)
  // both parts read the one shared name map
  for (const f of faces) expect(f.hit.name).toMatch(/^f\d+;/)
  const empty = grid[hits.findIndex((h) => h === null)]
  expect(empty).toBeDefined()
  const box = (await viewCanvas(page).boundingBox())!
  const background = await pixel(page, box.x + empty!.x, box.y + empty!.y)
  const onFace = await Promise.all(faces.filter((_, i) => i % Math.ceil(faces.length / 12) === 0).map((f) => pixel(page, box.x + f.spot.x, box.y + f.spot.y)))
  expect(onFace.filter((c) => c.join() !== background.join()).length).toBeGreaterThan(onFace.length / 2)
}

test('a STEP of two like-named solids draws after the import, after a reload, and after save, close and reopen', async ({ page }) => {
  const errors: string[] = []
  page.on('pageerror', (e) => errors.push(String(e)))
  try {
    await closeAll(page.request)
    await page.goto('/')
    await expect(page.getByTestId('home')).toBeVisible()
    await page.getByRole('button', { name: 'New Document' }).click()
    await page.getByRole('textbox', { name: 'Name' }).fill(NAME)
    await page.getByRole('button', { name: 'Create' }).click()
    await expect(page.getByTestId('shell')).toBeVisible()
    await expect(page.getByTestId('link-status')).toHaveText('Connected', { timeout: 30_000 })

    await page.locator('.tool-strip').getByRole('button', { name: /^Create/ }).click()
    await page.getByRole('menuitem', { name: /^Import/ }).click()
    await expect(explorer(page)).toBeVisible()
    await explorer(page).getByTestId('ex-device-input').setInputFiles(PAIR)
    // I4.5: the dialog closes and the Shell says the import runs in the background; I4.6: a placeholder row stands in until I4.4 lands the Import feature
    await expect(explorer(page)).toHaveCount(0)
    await expect(page.getByTestId('import-job')).toHaveCount(0, { timeout: 60_000 })
    await expect(partRow(page, /./)).toHaveCount(2, { timeout: 60_000 })
    await expectBothBoxesDrawn(page)

    // the page loaded afresh on the Document the server still has open
    await page.reload()
    await expect(page.getByTestId('shell')).toBeVisible({ timeout: 30_000 })
    await expectBothBoxesDrawn(page)

    // saved, closed and opened again: the server answers from the stored build
    await page.getByRole('button', { name: 'Save, unsaved changes' }).click()
    await expect(page.getByTestId('dirty-dot')).toHaveCount(0)
    await openApp(page, { document: NAME })
    await expectBothBoxesDrawn(page)
    expect(errors).toEqual([])
  } finally {
    await closeAll(page.request)
    removeDocument(NAME)
  }
})
