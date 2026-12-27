import { expect, test } from '@playwright/test'
import type { Page } from '@playwright/test'
import { openApp } from './support/app.ts'
import { dropFixture, FIXTURE, makeFixture } from './support/create.ts'
import { idOf } from './support/docs.ts'
import { project } from './support/pick.ts'
import { fingerTap } from './support/pointer.ts'
import { readViewport, settled } from './support/viewport.ts'

// FS-78: a Mate connector on sketch geometry, in Tablet mode with a finger, on a Document the spec builds through the
// server: a rectangle sketch and a layout sketch with one construction circle, and no solid (the case reported: a dashed
// circle, nothing to pick, no centre to see). The tool's field takes a tap on a sketch line (the end or middle nearest
// the tap), on the circle and on the circle's centre, which is drawn while the field is active; Accept puts the triad
// on the centre.
test.afterEach(async ({ page }) => dropFixture(page.request))

const CENTRE: [number, number, number] = [70, 12, 0]
const LAYOUT = {
  points: { origin: [0, 0], p1: [CENTRE[0], CENTRE[1]] },
  entities: { c2: { type: 'circle', c: 'p1', r: 9, construction: true } },
  constraints: [],
}
const dialog = (page: Page) => page.getByRole('dialog', { name: /^Mate connector/ })
const chip = (page: Page) => dialog(page).getByTestId('sel-chip')

test('Tablet mode: a tap on a sketch line, on a construction circle and on its centre fills the Mate connector field; Accept puts the triad on the centre', async ({ page }) => {
  await makeFixture(page.request, { solid: false })
  await openApp(page, { document: FIXTURE, model: false })
  await expect.poll(() => page.getByTestId('shell').getAttribute('data-mode')).toBe('tablet')
  const id = await idOf(page.request, FIXTURE)
  const sketch = { id: 'F2', type: 'sketch', name: 'Layout', suppressed: false, params: { plane: { kind: 'std', name: 'Top' }, sketch: LAYOUT } }
  expect((await page.request.post(`/documents/${id}/tabs/T1/edit`, { data: { op: 'add_feature', feature: sketch } })).ok()).toBe(true)
  await expect.poll(async () => (await page.evaluate(() => window.__freeshapeViewport!.sketchCurveScreens())).some((s) => s.sketch === 'F2' && s.construction)).toBe(true)
  // no centre is drawn until a field can take one
  expect((await readViewport(page)).sketchCentres).toBe(0)
  expect((await readViewport(page)).connectors).toBe(0)

  await page.locator('.tool-strip [data-tool="mate_connector"]').click()
  await expect(dialog(page)).toBeVisible()
  await expect(dialog(page).getByText('Face, edge or sketch geometry (click it in the view)')).toBeVisible()
  await expect(page.getByTestId('shell-viewport')).toHaveAttribute('data-dialog-base', '')
  await expect.poll(async () => (await readViewport(page)).sketchCentres).toBe(1)
  const cam = (await settled(page)).camera
  const at = (p: [number, number, number]) => project(cam, p)

  // Two taps within 400 ms and 40 px are a double tap, which takes the first back (input/pointer.ts). The line's start
  // and middle are under 40 px apart on screen, so a tap far away (the circle) comes between them; back to back, they
  // pass only when the browser is slow enough to put 400 ms between the taps.
  // a line of the rectangle (from (0, 0) to (40, 0)), near its start
  await fingerTap(page, at([4, 0, 0]))
  await expect(chip(page)).toHaveText(/Start of line in Sketch 1/)
  // the circle's rim: a finger's width off it still takes it, and the connector is at the centre
  const rim = at([CENTRE[0] + 9, CENTRE[1], 0])
  await fingerTap(page, { x: rim.x + 8, y: rim.y })
  await expect(chip(page)).toHaveCount(1)
  await expect(chip(page)).toHaveText(/Centre of circle in Layout/)
  await expect(dialog(page).getByText('Same as the picked sketch geometry')).toBeVisible()
  // back to the line, at its middle, then the centre dot itself
  await fingerTap(page, at([20, 0, 0]))
  await expect(chip(page)).toHaveText(/Middle of line in Sketch 1/)
  const centre = at(CENTRE)
  await fingerTap(page, { x: centre.x + 5, y: centre.y - 4 })
  await expect(chip(page)).toHaveText(/Centre of circle in Layout/)
  await expect(page.getByTestId('preview-error')).toHaveCount(0)

  await page.locator('.dialog-header').getByRole('button', { name: 'Accept', exact: true }).click()
  await expect(dialog(page)).toHaveCount(0)
  await expect.poll(async () => (await readViewport(page)).connectors).toBe(1)
  const triad = await page.evaluate(() => window.__freeshapeViewport!.connectorScreens()[0]!)
  const after = project((await settled(page)).camera, CENTRE)
  expect(Math.hypot(triad.x - after.x, triad.y - after.y)).toBeLessThan(2)
  // the centre dots go with the field
  expect((await readViewport(page)).sketchCentres).toBe(0)
})
