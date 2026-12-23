import { expect, test } from '@playwright/test'
import type { Page } from '@playwright/test'
import { openApp } from './support/app.ts'
import { openAssemblyTab, readAssembly } from './support/assembly.ts'
import { closeAll, idOf } from './support/docs.ts'
import { mateDialog, mateRows } from './support/mates.ts'
import { desktopMode } from './support/mode.ts'

// Slice S10, FS-78: the Instances list shows each instance's mate connectors as rows under it, as the desktop's does (PR #61):
// a caret before an instance that offers any, shut at first; open, one row per connector named as the desktop names it. A click
// on a row while a mate is being made is one end of it (as a click on its triad); otherwise it selects its instance. Two
// connectors are made by edits of the hinge's Part Studio first. Every check polls the page.
test.afterEach(async ({ page }) => closeAll(page.request))

/** A Mate connector at the origin of part `owner`, added to Part Studio T1 of the open Document by an edit. */
async function addConnector(page: Page, doc: string, owner: string, fid: string, name: string): Promise<void> {
  const params = { name, ref: { origin: true }, kind: 'face', click: null, snap: null, x_ref: null, flip: false, owner }
  const res = await page.request.post(`/documents/${doc}/tabs/T1/edit`, { data: { op: 'add_feature', feature: { id: fid, type: 'mate_connector', name, suppressed: false, params } } })
  expect(res.ok()).toBe(true)
}

/** The hinge's Assembly on screen with connector "Top" on the Base plate's part and "Hub" on the Arm's; returns the instance of each. */
async function hingeWithConnectors(page: Page): Promise<{ top: string; hub: string }> {
  await openApp(page, { document: 'Hinge', model: false })
  const doc = await idOf(page.request, 'Hinge')
  await addConnector(page, doc, 'F2/1', 'F90', 'Top')
  await addConnector(page, doc, 'F4/1', 'F91', 'Hub')
  await openAssemblyTab(page, 2)
  await expect.poll(async () => page.locator('button[data-instance-caret]').count()).toBeGreaterThanOrEqual(2)
  // every caret is shut at first: no connector row
  await expect(page.locator('[data-connector-row]')).toHaveCount(0)
  for (const caret of await page.locator('button[data-instance-caret]').all()) await caret.click()
  const of = async (name: string) => (await page.locator('button[data-connector]', { hasText: name }).getAttribute('data-connector-of'))!
  await expect(page.locator('button[data-connector]', { hasText: 'Top' })).toBeVisible()
  await expect(page.locator('button[data-connector]', { hasText: 'Hub' })).toBeVisible()
  return { top: await of('Top'), hub: await of('Hub') }
}

const selectedInstance = (page: Page) => page.getByTestId('assembly-panel').getAttribute('data-selected-instance')

test.describe('desktop', () => {
  // 1920 x 1080: the mate dialog floats over the view and the panel stays in reach
  test.use({ ...desktopMode, viewport: { width: 1920, height: 1080 } })

  test('a connector row sits under its instance; a click selects the instance, and during a mate it is one end', async ({ page }) => {
    const { top, hub } = await hingeWithConnectors(page)
    expect(top).not.toBe(hub)
    // the row is straight under its instance, among the instance's own rows
    const order = await page.getByTestId('instance-list').locator(':scope > li').evaluateAll((ls) => ls.map((l) => (l as HTMLElement).dataset['instanceRow'] ?? (l as HTMLElement).dataset['connectorRow']))
    const at = order.indexOf(`${top}/F90`)
    expect(at).toBeGreaterThan(0)
    expect(order.slice(order.indexOf(top) + 1, at).every((r) => r!.startsWith(`${top}/`))).toBe(true)
    // no menu on a connector row, as on the desktop
    await page.locator('button[data-connector]', { hasText: 'Top' }).click({ button: 'right' })
    await expect(page.getByRole('menu')).toHaveCount(0)
    // a click selects its instance
    await page.locator('button[data-connector]', { hasText: 'Hub' }).click()
    await expect.poll(() => selectedInstance(page)).toBe(hub)

    // a Fastened mate whose two ends are the two rows
    const mates = await mateRows(page).count()
    await page.keyboard.press('Shift+F')
    await expect(mateDialog(page)).toBeVisible()
    await expect(mateDialog(page).getByRole('group', { name: 'First mate connector' })).toHaveAttribute('data-active', '')
    await page.locator('button[data-connector]', { hasText: 'Top' }).click()
    await expect(mateDialog(page).getByRole('group', { name: 'First mate connector' }).getByTestId('sel-chip')).toBeVisible()
    await expect(mateDialog(page).getByRole('group', { name: 'Second mate connector' })).toHaveAttribute('data-active', '')
    await page.locator('button[data-connector]', { hasText: 'Hub' }).click()
    await expect(mateDialog(page).getByRole('group', { name: 'Second mate connector' }).getByTestId('sel-chip')).toBeVisible()
    await expect.poll(async () => (await readAssembly(page)).mateEnds).toBeGreaterThanOrEqual(2)
    await mateDialog(page).getByRole('button', { name: 'Accept', exact: true }).click()
    await expect(mateDialog(page)).toHaveCount(0)
    await expect(mateRows(page)).toHaveCount(mates + 1)
  })
})

test.describe('tablet', () => {
  test('the caret and the connector rows are touch-sized; a tap on a row selects its instance', async ({ page }) => {
    const { top } = await hingeWithConnectors(page)
    const caret = (await page.locator(`button[data-instance-caret="${top}"]`).boundingBox())!
    expect(caret.width).toBeGreaterThanOrEqual(44)
    expect(caret.height).toBeGreaterThanOrEqual(44)
    const row = (await page.locator('button[data-connector]', { hasText: 'Top' }).boundingBox())!
    expect(row.height).toBeGreaterThanOrEqual(44)
    await page.locator('button[data-connector]', { hasText: 'Top' }).tap()
    await expect.poll(() => selectedInstance(page)).toBe(top)
    // the caret shuts them again
    await page.locator(`button[data-instance-caret="${top}"]`).tap()
    await expect(page.locator(`[data-connector-row^="${top}/"]`)).toHaveCount(0)
  })
})
