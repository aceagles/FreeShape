import type { APIRequestContext, Page } from '@playwright/test'
import { expect, test } from '@playwright/test'
import { openApp } from './support/app.ts'
import { closeAll, removeDocument } from './support/docs.ts'
import { dragRollbackTo, featureMenu } from './support/features.ts'
import { desktopMode } from './support/mode.ts'
import { readViewport, settled } from './support/viewport.ts'

// Browser Parity P1, card I1.1: the Variable button starts the variable feature (a Name row and an expression row typed
// on the pad), and the defined-variables panel beside the feature panel lists what the Part Studio defines. Tablet mode,
// 1024 x 768, touch, on the Bracket. The spec makes its own Variable and edits its own Extrude, and every Document is
// thrown away afterwards, so it shares the served copy with the other p1 specs.

test.afterEach(async ({ page }) => closeAll(page.request))

const pad = (page: Page, ...keys: string[]) => keys.reduce((p, k) => p.then(() => page.getByTestId('pad').getByRole('button', { name: k, exact: true }).click()), Promise.resolve())
const header = (page: Page, name: string) => page.locator('.dialog-header').getByRole('button', { name, exact: true })
const sizes = async (page: Page): Promise<number[]> => Object.values((await readViewport(page)).partSizes)[0] ?? []

test('a Variable w = 20 sets an Extrude depth through #w; the panel lists it; 25 moves the part', async ({ page }) => {
  await openApp(page)
  const before = await sizes(page)
  expect(before).toHaveLength(3)
  await expect(page.getByTestId('variables-panel').getByText('No variables yet')).toBeVisible()

  // the new Variable goes in at the rollback bar: put the bar above the first feature, so every feature sees it
  await dragRollbackTo(page, /^Bracket profile$/)
  await page.locator('.tool-strip').getByRole('button', { name: /^Create/ }).click()
  await page.getByRole('menuitem', { name: 'Variable', exact: true }).click()
  const dialog = page.getByRole('dialog', { name: /Variable/ })
  await expect(dialog).toBeVisible()
  await dialog.getByRole('button', { name: /^Name/ }).click()
  await page.getByRole('textbox').fill('w')
  await page.getByRole('button', { name: 'Done', exact: true }).click()
  await dialog.getByRole('button', { name: /^Value/ }).click()
  await expect(page.getByTestId('pad')).toBeVisible()
  await pad(page, '2', '0', 'Enter')
  await header(page, 'Accept').click()
  await expect(page.getByRole('dialog')).toHaveCount(0)
  await dragRollbackTo(page, null)

  const panel = page.getByTestId('variables-panel')
  await expect(panel.locator('.variables-row')).toHaveText(['#w20'])

  // an Extrude's depth takes #w by a tap on the panel row while the pad is open
  await featureMenu(page, 'Extrude 1', 'Edit')
  await expect(page.getByTestId('pad-field')).toContainText('40')
  await panel.getByRole('button', { name: /#w/ }).click()
  await expect(page.getByTestId('pad-field')).toHaveText('#w')
  await pad(page, 'Enter')
  await header(page, 'Accept').click()
  await expect(page.getByRole('dialog')).toHaveCount(0)
  await expect.poll(async () => (await sizes(page)).some((x, i) => Math.abs(x - 20) < 1e-3 && Math.abs(before[i]! - 40) < 1e-3)).toBe(true)

  // the Variable edited to 25 reaches the part and the panel
  await featureMenu(page, /^#?w\b/, 'Edit')
  await page.getByRole('dialog').getByRole('button', { name: /^Value/ }).click()
  await pad(page, '2', '5', 'Enter')
  await header(page, 'Accept').click()
  await expect(page.getByRole('dialog')).toHaveCount(0)
  await expect(panel.locator('.variables-row')).toHaveText(['#w25'])
  await expect.poll(async () => (await sizes(page)).some((x, i) => Math.abs(x - 25) < 1e-3 && Math.abs(before[i]! - 40) < 1e-3)).toBe(true)
})

// Card I1.4: a Variable Studio reference added from the browser. Desktop mode, on a Document the test builds through the server:
// Variable Studio V (h = 12, g = 3) and a Part Studio of Variable h = 5, a 40 x 25 mm sketch and an Extrude of depth #h. The
// reference goes in above the Extrude with h ticked and g not; it overrides the earlier Variable, so the part becomes 12 mm tall.
const REF_FIXTURE = 'VS reference fixture'
const RECTANGLE = {
  points: { origin: [0, 0], p1: [0, 0], p2: [40, 0], p3: [40, 25], p4: [0, 25] },
  entities: {
    l5: { type: 'line', p1: 'p1', p2: 'p2', construction: false },
    l6: { type: 'line', p1: 'p2', p2: 'p3', construction: false },
    l7: { type: 'line', p1: 'p3', p2: 'p4', construction: false },
    l8: { type: 'line', p1: 'p4', p2: 'p1', construction: false },
  },
  constraints: [],
}

async function makeRefFixture(request: APIRequestContext): Promise<void> {
  const ok = async (res: Awaited<ReturnType<APIRequestContext['post']>>, what: string) => {
    if (!res.ok()) throw new Error(`${what} failed: ${res.status()} ${await res.text()}`)
    return res.json()
  }
  await closeAll(request)
  removeDocument(REF_FIXTURE)
  const id = ((await ok(await request.post('/documents', { data: { name: REF_FIXTURE } }), 'create')) as { id: string }).id
  await ok(await request.post(`/documents/${id}/open`, { data: {} }), 'open')
  const studio = `/documents/${id}/tabs/T1`
  const edit = (tab: string, data: Record<string, unknown>, what: string) => request.post(`${tab}/edit`, { data }).then((r) => ok(r, what))
  const vars = ((await ok(await request.post(`/documents/${id}/tabs`, { data: { kind: 'variables', name: 'V' } }), 'add V')) as { tab: { id: string } }).tab.id
  await edit(`/documents/${id}/tabs/${vars}`, { op: 'add_row', name: 'h', expression: '12 mm' }, 'row h')
  await edit(`/documents/${id}/tabs/${vars}`, { op: 'add_row', name: 'g', expression: '3 mm' }, 'row g')
  await edit(studio, { op: 'add_feature', feature: { id: 'F1', type: 'variable', name: 'h', suppressed: false, params: { name: 'h', expr: '5' } } }, 'variable')
  await edit(studio, { op: 'add_feature', feature: { id: 'F2', type: 'sketch', name: 'Sketch 1', suppressed: false, params: { plane: { kind: 'std', name: 'Top' }, sketch: RECTANGLE } } }, 'sketch')
  const headers = { 'X-Client-Id': 'client-p1-vsref-setup' }
  const dialog = (await ok(await request.post(`${studio}/features/dialog`, { data: { type: 'extrude', picks: [{ part: 'F2', kind: 'region', index: 1 }] }, headers }), 'open Extrude')) as { dialog: string }
  await ok(await request.post(`${studio}/dialog/${dialog.dialog}/update`, { data: { values: { depth: '#h' } }, headers }), 'depth')
  await ok(await request.post(`${studio}/dialog/${dialog.dialog}/accept`, { data: {}, headers }), 'accept')
  await ok(await request.post(`/documents/${id}/save`, { data: {} }), 'save')
  await ok(await request.post(`/documents/${id}/close`, { data: {} }), 'close')
}

test.describe('Variable Studio reference, Desktop mode', () => {
  test.use({ ...desktopMode, viewport: { width: 1440, height: 900 } })
  test.beforeEach(async ({ request }) => makeRefFixture(request))
  test.afterEach(async ({ request }) => {
    await closeAll(request)
    removeDocument(REF_FIXTURE)
  })

  test('a reference ticked h drives an Extrude depth, and the dialog is all standard rows', async ({ page }) => {
    await openApp(page, { document: REF_FIXTURE })
    const height = async () => {
      await settled(page)
      const b = await page.evaluate(() => window.__freeshapeViewport!.modelBounds())
      return b === null ? NaN : b.hi[2]! - b.lo[2]!
    }
    await expect.poll(height).toBeCloseTo(5, 3)

    await dragRollbackTo(page, /^Extrude/)
    await page.locator('.desktop-toolbar').getByRole('button', { name: 'Variable Studio reference', exact: true }).click()
    const dialog = page.getByRole('dialog', { name: /^Variable Studio reference/ })
    await expect(dialog).toBeVisible()
    await expect(page.locator('.dlg-desktop-only')).toHaveCount(0)
    await expect(dialog.getByRole('checkbox', { name: 'h', exact: true })).toBeChecked()
    await dialog.getByRole('checkbox', { name: 'g', exact: true }).click()
    await expect(dialog.getByRole('checkbox', { name: 'g', exact: true })).not.toBeChecked()
    await expect(page.locator('.dlg-desktop-only')).toHaveCount(0)
    await header(page, 'Accept').click()
    await expect(page.getByRole('dialog')).toHaveCount(0)
    await dragRollbackTo(page, null)
    await expect.poll(height).toBeCloseTo(12, 3)
  })
})

// Card I1.10: the Variable Studio reference is in the tablet strip's Create group, beside Variable and Configurations, so a
// reference can be added with the pen and fingers only. Tablet mode, 1024 x 768, touch, on the same Document.
test.describe('Variable Studio reference, Tablet mode', () => {
  test.beforeEach(async ({ request }) => makeRefFixture(request))
  test.afterEach(async ({ request }) => {
    await closeAll(request)
    removeDocument(REF_FIXTURE)
  })

  test('the Create group has a Variable Studio reference entry that adds a reference', async ({ page }) => {
    await openApp(page, { document: REF_FIXTURE })
    await settled(page)
    await dragRollbackTo(page, /^Extrude/)
    await page.locator('.tool-strip').getByRole('button', { name: /^Create/ }).click()
    await page.getByRole('menuitem', { name: /^Variable Studio reference/ }).click()
    const dialog = page.getByRole('dialog', { name: /^Variable Studio reference/ })
    await expect(dialog).toBeVisible()
    await expect(dialog.getByRole('checkbox', { name: 'h', exact: true })).toBeChecked()
    await header(page, 'Accept').click()
    await expect(page.getByRole('dialog')).toHaveCount(0)
    await dragRollbackTo(page, null)
    await expect(page.getByRole('list', { name: 'Features' }).getByText(/Variable Studio reference|Variables/).first()).toBeVisible()
    await expect.poll(async () => {
      await settled(page)
      const b = await page.evaluate(() => window.__freeshapeViewport!.modelBounds())
      return b === null ? NaN : b.hi[2]! - b.lo[2]!
    }).toBeCloseTo(12, 3)
  })
})
