import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { expect, test } from '@playwright/test'
import type { Page } from '@playwright/test'
import { openApp } from './support/app.ts'
import { closeAll } from './support/docs.ts'
import { mockLibrary } from './support/library.ts'
import { desktopMode } from './support/mode.ts'

// Slice S11, FS-78 defect 2: a STEP inserted into the Hinge's Assembly landed beside the model, partly outside the view, and
// the view was not refitted. The desktop fits the view after every insert into an Assembly (assembly_ui.py `insert_step`,
// `insert_studio_parts`: `self.vp.fit()`); the browser client now does the same once the new instances are drawn. Checked for
// From file…, the component library and a drop, by where each new instance's bounding box lies on screen.
test.afterEach(async ({ page }) => closeAll(page.request))

const PAIR = resolve(import.meta.dirname, 'fixtures/two_boxes.step')
const rows = (page: Page) => page.locator('[data-instance-row]')
const insertPanel = (page: Page) => page.getByTestId('insert-panel')
const explorer = (page: Page) => page.getByRole('dialog', { name: 'Files' })

/** The Hinge open on its Assembly tab, the view drawn, and how many instances it has. */
async function hingeAssembly(page: Page): Promise<number> {
  await openApp(page, { document: 'Hinge', model: false })
  await page.locator('.tab-button[data-kind="assembly"]').click()
  await expect(page.getByTestId('assembly-panel')).toBeVisible()
  await expect.poll(() => rows(page).count()).toBeGreaterThan(0)
  await page.waitForFunction(() => (window.__freeshapeAssembly?.frames ?? 0) > 0 && window.__freeshapeAssembly?.revision != null)
  return rows(page).count()
}

const instanceIds = (page: Page) => rows(page).evaluateAll((els) => els.map((e) => e.getAttribute('data-instance-row') ?? ''))

/** The ids of the instances that are new since `before`, once there are `count` more of them. */
async function inserted(page: Page, before: string[], count: number): Promise<string[]> {
  await expect.poll(async () => (await instanceIds(page)).length).toBe(before.length + count)
  return (await instanceIds(page)).filter((id) => !before.includes(id))
}

/** How far each of `ids` lies outside the view, in px (0: wholly inside); null for one that is not drawn yet. */
const outside = (page: Page, ids: string[]) =>
  page.evaluate((ids) => {
    const a = window.__freeshapeAssembly!
    return ids.map((id) => {
      const b = a.screenBoxOf(id)
      if (b === null) return null
      const w = a.camera.width
      const h = a.camera.height
      return Math.max(0, -b.left, -b.top, b.right - w, b.bottom - h)
    })
  }, ids)

async function expectInView(page: Page, ids: string[]): Promise<void> {
  expect(ids.length).toBeGreaterThan(0)
  await expect.poll(() => outside(page, ids), { timeout: 15_000 }).toEqual(ids.map(() => 0))
}

async function fromFile(page: Page): Promise<void> {
  await expect(insertPanel(page)).toBeVisible()
  const chooser = page.waitForEvent('filechooser')
  await insertPanel(page).getByRole('button', { name: 'From file…' }).click()
  await (await chooser).setFiles(PAIR)
  await expect(insertPanel(page).getByTestId('insert-said')).toHaveText('Inserted 2 parts from two_boxes.step')
}

test.describe('Desktop mode', () => {
  test.use({ ...desktopMode, viewport: { width: 1024, height: 768 } })

  test('From file…: both boxes of two_boxes.step are in view after the insert', async ({ page }) => {
    await hingeAssembly(page)
    const before = await instanceIds(page)
    await page.locator('[data-tool="insert"]').first().click()
    await fromFile(page)
    await expectInView(page, await inserted(page, before, 2))
  })

  test('the component library: the inserted part is in view', async ({ page }) => {
    await mockLibrary(page)
    await hingeAssembly(page)
    const before = await instanceIds(page)
    const camera = await page.evaluate(() => JSON.stringify(window.__freeshapeAssembly!.camera))
    await page.locator('[data-tool="insert"]').first().click()
    await insertPanel(page).getByRole('button', { name: 'Component library…' }).click()
    await expect(explorer(page)).toBeVisible()
    await explorer(page).getByRole('button', { name: /^fasteners/ }).click()
    await explorer(page).getByRole('button', { name: /m3-nut-block/ }).click()
    await explorer(page).getByRole('button', { name: 'Insert into this Assembly' }).click()
    await expect(explorer(page).getByTestId('ex-status')).toHaveText(/^Inserted /)
    await expectInView(page, await inserted(page, before, 1))
    // the small part lands in view even without a fit, so the fit itself is checked: the view was fitted to the larger Assembly
    await expect.poll(() => page.evaluate(() => JSON.stringify(window.__freeshapeAssembly!.camera))).not.toBe(camera)
  })

  test('a STEP dropped on the view: both boxes are in view after the insert', async ({ page }) => {
    await hingeAssembly(page)
    const before = await instanceIds(page)
    const b64 = readFileSync(PAIR).toString('base64')
    await page.evaluate((b64) => {
      const el = document.querySelector('[data-testid="shell-viewport"]')!
      const dt = new DataTransfer()
      dt.items.add(new File([Uint8Array.from(atob(b64), (c) => c.charCodeAt(0))], 'two_boxes.step'))
      el.dispatchEvent(new DragEvent('dragover', { dataTransfer: dt, bubbles: true, cancelable: true }))
      el.dispatchEvent(new DragEvent('drop', { dataTransfer: dt, bubbles: true, cancelable: true }))
    }, b64)
    await expectInView(page, await inserted(page, before, 2))
  })
})

test.describe('Tablet mode', () => {
  test('From file…: both boxes of two_boxes.step are in view after the insert', async ({ page }) => {
    await hingeAssembly(page)
    const before = await instanceIds(page)
    await page.locator('[data-strip="assembly"] [data-tool="insert"]').click()
    await fromFile(page)
    await expectInView(page, await inserted(page, before, 2))
  })
})
