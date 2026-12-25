import type { Page } from '@playwright/test'
import { expect, test } from '@playwright/test'
import { openApp } from './support/app.ts'
import { dropFixture } from './support/create.ts'
import { closeAll, idOf } from './support/docs.ts'
import { dragRollbackTo, featureMenu } from './support/features.ts'
import { addFill, FIXTURE, makeHoleFixture } from './support/fill.ts'
import { partRow } from './support/parts.ts'
import { readViewport, settled } from './support/viewport.ts'

// Browser Parity P3, card I3.11: a Hole's Sketch row is a standard choice over the sketches that hold points, and a Move
// opens with standard rows only. Tablet mode, 1024 x 768, touch, on the Bracket. Each test makes its own feature and
// every Document is thrown away unsaved afterwards, so the spec shares the served copy with the other p3 specs.

test.afterEach(async ({ page }) => closeAll(page.request))

const strip = (page: Page) => page.locator('.tool-strip')
const header = (page: Page, name: string) => page.locator('.dialog-header').getByRole('button', { name, exact: true })
const features = (page: Page) => page.locator('.panel-row[data-feature]')
const pad = async (page: Page, ...names: string[]) => {
  for (const n of names) await page.getByTestId('pad').getByRole('button', { name: n, exact: true }).click()
}

/** Tap a tool: open its group, tap its row, wait for the dialog. */
async function startTool(page: Page, group: string, tool: RegExp): Promise<void> {
  await strip(page).getByRole('button', { name: new RegExp(`^${group}`) }).click()
  await page.getByRole('menu', { name: group }).getByRole('menuitem', { name: tool }).click()
  await expect(page.getByRole('dialog')).toBeVisible()
}

/** Accept the open dialog and wait until the model has been rebuilt with the new feature. */
async function accept(page: Page): Promise<void> {
  const rev = (await readViewport(page)).revision!
  await header(page, 'Accept').click()
  await expect(page.getByRole('dialog')).toHaveCount(0)
  await page.waitForFunction((r) => (window.__freeshapeViewport?.revision ?? 0) > r && window.__freeshapeViewport?.preview === null, rev)
}

test('a Hole on the bracket lists the sketch with points, takes it when chosen, and builds', async ({ page }) => {
  await openApp(page)
  const before = await features(page).count()
  const parts = (await readViewport(page)).parts
  // above the bracket's own Hole 1, so the new one still has material to cut (a Hole on empty air fails to build)
  await dragRollbackTo(page, /^Hole 1/)
  await startTool(page, 'Modify', /^Hole/)
  await expect(page.locator('.dlg-desktop-only')).toHaveCount(0)
  const sketch = page.getByRole('dialog').getByRole('radiogroup', { name: 'Sketch with hole centres' })
  await expect(sketch.getByRole('radio')).toHaveText(['— select —', 'Hole positions']) // the Slot sketch holds no points
  // the dialog opens on the last sketch listed, as the desktop's combo does; choose "none", then the sketch again
  await expect(sketch.getByRole('radio', { name: 'Hole positions' })).toHaveAttribute('aria-checked', 'true')
  await sketch.getByRole('radio', { name: '— select —' }).click()
  await expect(sketch.getByRole('radio', { name: '— select —' })).toHaveAttribute('aria-checked', 'true')
  await sketch.getByRole('radio', { name: 'Hole positions' }).click()
  await expect(sketch.getByRole('radio', { name: 'Hole positions' })).toHaveAttribute('aria-checked', 'true')
  await expect(page.locator('.dlg-desktop-only')).toHaveCount(0)
  await accept(page)
  await dragRollbackTo(page, null)
  await expect(features(page)).toHaveCount(before + 1)
  await expect(features(page).filter({ hasText: /^Hole 2/ })).toHaveCount(1)
  await expect(page.locator('.panel-row[data-feature][data-state="failed"]')).toHaveCount(0)
  await settled(page)
  expect((await readViewport(page)).parts).toBe(parts)
})

test('a Move of a part by 10 in X opens with standard rows and builds', async ({ page }) => {
  await openApp(page)
  const x = async () => {
    await settled(page)
    const b = await page.evaluate(() => window.__freeshapeViewport!.modelBounds())
    return b === null ? NaN : b.hi[0]!
  }
  const before = await x()
  const count = await features(page).count()
  await partRow(page, /./).first().click()
  await startTool(page, 'Copy', /^Move/)
  await expect(page.locator('.dlg-desktop-only')).toHaveCount(0)
  await expect(page.getByRole('dialog').getByTestId('dialog-form')).toContainText('Move X')
  await pad(page, '1', '0', 'Enter')
  await expect(page.getByRole('button', { name: /^Move X, 10 mm/ })).toBeVisible()
  await expect(page.locator('.dlg-desktop-only')).toHaveCount(0)
  await accept(page)
  await expect(features(page)).toHaveCount(count + 1)
  await expect(features(page).last()).not.toContainText('failed')
  await expect.poll(x).not.toBeCloseTo(before, 3)
})

// card I3.12: a Split's tools are a group of standard rows each (Keep both sides, Flip, Trim), so the dialog has no desktop-only
// notice and the tick of a tool changes what the Split builds.
test('a Split of the bracket by a plane keeps one side and builds into one part', async ({ page }) => {
  await openApp(page)
  const doc = await idOf(page.request, 'Bracket')
  const part = (await readViewport(page)).visiblePartIds[0]!
  const tool = { kind: 'plane', ref: { kind: 'std', name: 'Front' }, both: true, flip: false }
  const split = { id: 'F90', type: 'split', name: 'Split 1', suppressed: false, params: { parts: [part], tools: [tool], keep_tools: false } }
  const res = await page.request.post(`/documents/${doc}/tabs/T1/edit`, { data: { op: 'add_feature', feature: split } })
  expect(res.ok()).toBe(true)
  await expect.poll(async () => (await readViewport(page)).parts).toBe(2) // both sides kept: two parts
  await featureMenu(page, /^Split 1/, 'Edit')
  await expect(page.getByRole('dialog')).toBeVisible()
  await expect(page.locator('.dlg-desktop-only')).toHaveCount(0)
  const form = page.getByRole('dialog').getByTestId('dialog-form')
  await expect(form).toContainText('1. Front plane')
  await expect(form.getByRole('switch', { name: 'Flip: keep the other side' })).toHaveCount(0) // Flip waits for a dropped side
  await form.getByRole('switch', { name: 'Keep both sides' }).click()
  await expect(form.getByRole('switch', { name: 'Keep both sides' })).toHaveAttribute('aria-checked', 'false')
  await expect(form.getByRole('switch', { name: 'Flip: keep the other side' })).toBeVisible()
  await expect(page.locator('.dlg-desktop-only')).toHaveCount(0)
  await accept(page)
  await expect.poll(async () => (await readViewport(page)).parts).toBe(1) // one side kept: one part
  await expect(page.locator('.panel-row[data-feature][data-state="failed"]')).toHaveCount(0)
})

// card I3.13: each edge of a Fill is a group of standard rows (its name, and a Continuity choice for a model edge). A Fill of a
// rectangular hole the test cuts builds with its first edge tangent; the dialog has no desktop-only notice, and changing one
// edge to Position and back keeps the Fill building.
test('a Fill over a hole with one edge tangent builds, and its dialog shows one continuity choice per edge', async ({ page }) => {
  try {
    await makeHoleFixture(page.request)
    await openApp(page, { document: FIXTURE })
    await addFill(page, { tangent: 0 })
    await expect(page.locator('.panel-row[data-feature]', { hasText: 'Fill 1' })).toBeVisible()
    await expect(page.locator('.panel-row[data-feature][data-state="failed"]')).toHaveCount(0)
    await expect.poll(async () => (await readViewport(page)).parts).toBe(2) // the block and the surface over the hole
    await featureMenu(page, /^Fill 1/, 'Edit')
    await expect(page.getByRole('dialog')).toBeVisible()
    await expect(page.locator('.dlg-desktop-only')).toHaveCount(0)
    const form = page.getByRole('dialog').getByTestId('dialog-form')
    await expect(form).toContainText('4. Edge')
    const choices = form.getByRole('radiogroup', { name: 'Continuity' })
    await expect(choices).toHaveCount(4)
    await expect(choices.nth(0).getByRole('radio', { name: 'Tangency' })).toHaveAttribute('aria-checked', 'true')
    await expect(choices.nth(1).getByRole('radio', { name: 'Position' })).toHaveAttribute('aria-checked', 'true')
    await choices.nth(1).getByRole('radio', { name: 'Tangency' }).click()
    await expect(choices.nth(1).getByRole('radio', { name: 'Tangency' })).toHaveAttribute('aria-checked', 'true')
    await expect(page.locator('.dlg-desktop-only')).toHaveCount(0)
    await accept(page)
    await expect(page.locator('.panel-row[data-feature][data-state="failed"]')).toHaveCount(0)
    await expect.poll(async () => (await readViewport(page)).parts).toBe(2)
  } finally {
    await dropFixture(page.request)
  }
})

// card I3.14, the gate: no feature type the server can start has a dialog the browser cannot draw. The server's list of types
// names none as hand-built (custom_feature_types(), so none of Fill, Hole or Split), and every tool of the strip that starts a
// dialog opens one with no desktop-only notice.
test('no startable feature type is hand-built and no tool of the strip opens a dialog with the desktop-only notice', async ({ page }) => {
  await openApp(page)
  const id = await idOf(page.request, 'Bracket')
  const tabs = (await (await page.request.get(`/documents/${id}/tabs`)).json()).tabs as Array<{ id: string }>
  const list = await (await page.request.get(`/documents/${id}/tabs/${tabs[0]!.id}/features/types`)).json()
  const types = list.types as Array<{ type: string; standard: boolean }>
  const custom = types.filter((t) => !t.standard).map((t) => t.type)
  for (const t of ['fill', 'hole', 'split']) expect(custom).not.toContain(t)
  expect(custom).toEqual([]) // the server draws every row of every type it can start

  const known = new Set(types.map((t) => t.type))
  const openGroup = async (g: string) => {
    await strip(page).getByRole('button', { name: new RegExp(`^${g}`) }).click()
    await expect(page.getByRole('menu', { name: g })).toBeVisible()
    return page.getByRole('menu', { name: g })
  }
  let opened = 0
  for (const g of ['Create', 'Modify', 'Copy']) {
    const menu = await openGroup(g)
    // a row reads 'off' until the types route has answered
    await expect.poll(() => menu.locator('.group-row').evaluateAll((els, k) => els.filter((e) => k.includes((e as HTMLElement).dataset.tool!) && (e as HTMLElement).dataset.state === 'off').length, [...known])).toBe(0)
    const tools = await menu.locator('.group-row').evaluateAll((els) => els.map((e) => ({ tool: (e as HTMLElement).dataset.tool!, state: (e as HTMLElement).dataset.state! })))
    await page.getByTestId('strip-scrim').click({ position: { x: 900, y: 700 } })
    for (const t of tools.filter((x) => known.has(x.tool))) {
      expect(t.state, `${t.tool} is not desktop-only`).not.toBe('desktop')
      const row = (await openGroup(g)).locator(`.group-row[data-tool="${t.tool}"]`)
      await row.getByRole('menuitem').click()
      const dialog = page.getByRole('dialog')
      if (!(await dialog.isVisible({ timeout: 2500 }).catch(() => false))) {
        if (await page.getByTestId('strip-scrim').isVisible().catch(() => false)) await page.getByTestId('strip-scrim').click({ position: { x: 900, y: 700 } })
        continue // a tool that needs a selection first stays shut
      }
      opened++
      await expect(page.locator('.dlg-desktop-only'), `${t.tool} dialog`).toHaveCount(0)
      await expect(page.getByText('can only be edited on the desktop')).toHaveCount(0)
      await header(page, 'Cancel').click()
      await expect(dialog).toHaveCount(0)
    }
  }
  expect(opened).toBeGreaterThan(15)
})
