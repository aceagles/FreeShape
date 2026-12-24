import type { Page } from '@playwright/test'
import { expect, test } from '@playwright/test'
import { openApp } from './support/app.ts'
import { dropFixture, FIXTURE, makeFixture } from './support/create.ts'
import { edgeSpot } from './support/pick.ts'
import { sendPointer } from './support/pointer.ts'
import type { Point } from './support/pointer.ts'
import { readViewport } from './support/viewport.ts'

// FS-78 item 22: a Chamfer (and a Fillet of a convex edge) cuts inside the part it changes, and the dialog's preview is drawn
// over that part, so nothing of it showed. Its preview now carries the material it takes off, and the view draws it as it draws
// a cut: the part see-through, the result solid, the corner it loses in red. On the box the spec builds through the server
// (40 x 25 x 10): an edge picked first and Chamfer started shows the preview with no change made; so does the accepted
// Chamfer opened again; a distance too big says so and draws no cut; Cancel takes everything away.

test.afterEach(async ({ page }) => dropFixture(page.request))

const PEN = 10
const penPick = async (page: Page, at: Point) => {
  await sendPointer(page, [{ phase: 'down', kind: 'pen', id: PEN, ...at }])
  await sendPointer(page, [{ phase: 'up', kind: 'pen', id: PEN, ...at, pressure: 0 }])
}
const header = (page: Page, name: string) => page.locator('.dialog-header').getByRole('button', { name, exact: true })
const key = async (page: Page, ...names: string[]) => {
  for (const n of names) await page.getByTestId('pad').getByRole('button', { name: n, exact: true }).click()
}
const cutLook = async (page: Page) => {
  const v = await readViewport(page)
  return { cut: v.cutParts, removed: v.removedTriangles > 0, ghost: v.ghostParts }
}
const CUT = { cut: 1, removed: true, ghost: 1 }
const NONE = { cut: 0, removed: false, ghost: 0 }

async function startTool(page: Page, tool: RegExp): Promise<void> {
  await page.locator('.tool-strip').getByRole('button', { name: /^Modify/ }).click()
  await page.getByRole('menu', { name: 'Modify' }).getByRole('menuitem', { name: tool }).click()
  await expect(page.getByRole('dialog')).toBeVisible()
}

for (const [tool, row, number] of [
  [/^Chamfer/, 'Chamfer 1', /^Distance/],
  [/^Fillet/, 'Fillet 1', /^Radius/],
] as const) {
  test(`${row}: an edge picked first shows the cut at once, a size too big says so, and the accepted one opened again shows it`, async ({ page, request }) => {
    await makeFixture(request, { solid: true })
    await openApp(page, { document: FIXTURE })
    const spot = await edgeSpot(page, request, 'pen')
    await penPick(page, spot)
    await expect(page.getByTestId('selection-count')).toHaveText('1 edge')
    await startTool(page, tool)
    // nothing was changed in the dialog: the edge it opened with is enough for a preview
    await expect(page.getByRole('dialog').getByTestId('sel-chip')).toHaveCount(1)
    await expect.poll(() => cutLook(page), { timeout: 20_000 }).toEqual(CUT)
    await expect(page.getByTestId('preview-error')).toHaveCount(0)

    // a size that cannot be built: the dialog says so and the view draws the part as it was
    await key(page, 'Backspace', '5', '0', '0', 'Enter')
    await expect(page.getByTestId('preview-error')).toContainText('too large')
    await expect.poll(() => cutLook(page)).toEqual(NONE)

    // 2 mm builds again; Accept makes the feature and the view goes back to the plain model, one face more
    await page.getByRole('dialog').getByRole('button', { name: number }).click()
    await key(page, 'Backspace', 'Backspace', 'Backspace', '2', 'Enter')
    await expect.poll(() => cutLook(page), { timeout: 20_000 }).toEqual(CUT)
    const before = await readViewport(page)
    await header(page, 'Accept').click()
    await expect(page.getByRole('dialog')).toHaveCount(0)
    await page.waitForFunction((r) => (window.__freeshapeViewport?.revision ?? 0) > r && window.__freeshapeViewport?.preview === null, before.revision!)
    await expect.poll(async () => ({ ...(await cutLook(page)), faces: (await readViewport(page)).faces })).toEqual({ ...NONE, faces: 7 })

    // opened for edit, the view draws the model before the feature: the preview is there without a change, and goes on Cancel
    await page.locator('.panel-row[data-feature]', { hasText: row }).dblclick()
    await expect(page.getByRole('dialog', { name: row })).toBeVisible()
    await expect.poll(() => cutLook(page), { timeout: 20_000 }).toEqual(CUT)
    await header(page, 'Cancel').click()
    await expect(page.getByRole('dialog')).toHaveCount(0)
    await expect.poll(async () => ({ ...(await cutLook(page)), faces: (await readViewport(page)).faces })).toEqual({ ...NONE, faces: 7 })
  })
}

test('a Chamfer started with nothing picked asks for no preview: no error shows until an edge is picked', async ({ page, request }) => {
  await makeFixture(request, { solid: true })
  await openApp(page, { document: FIXTURE })
  await startTool(page, /^Chamfer/)
  await page.locator('[data-dialog-base]').waitFor()
  await expect(page.getByRole('dialog').getByTestId('dialog-form')).toContainText('Pick in the view')
  expect((await readViewport(page)).preview).toBeNull()
  await expect(page.getByTestId('preview-error')).toHaveCount(0)
  const spot = await edgeSpot(page, request, 'pen')
  await penPick(page, spot)
  await expect.poll(() => cutLook(page), { timeout: 20_000 }).toEqual(CUT)
  await header(page, 'Cancel').click()
  await expect.poll(() => cutLook(page)).toEqual(NONE)
})
