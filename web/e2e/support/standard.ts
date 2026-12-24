import type { APIRequestContext, Page } from '@playwright/test'
import { expect } from '@playwright/test'
import { openApp } from './app.ts'
import { openAssemblyTab, settledAssembly } from './assembly.ts'
import { closeAll, removeDocument } from './docs.ts'
import { sendPointer } from './pointer.ts'
import { project } from './pick.ts'
import type { Spot } from './pick.ts'

/**
 * The fixture of the Standard parts specs (cards I2.8 on): a Document made from scratch through the server, with a Part Studio
 * "plate" (a 40 x 20 x 5 mm plate with two 5.5 mm holes, the clearance of an M5 screw, at (10, 10) and (30, 10)) and an
 * Assembly that holds the plate, fixed at the origin. The Document is left closed and saved; the spec opens it from the home screen.
 */
export const STANDARD_FIXTURE = 'Standard holes fixture'
const CLIENT = 'client-p2-standard-setup'
/** The holes, in the plate's own coordinates: the circle of this radius about each centre, on the top face (z = 5). */
export const HOLES = [[10, 10, 5], [30, 10, 5]] as const
export const HOLE_RADIUS = 2.75

const SKETCH = {
  points: { origin: [0, 0], p1: [0, 0], p2: [40, 0], p3: [40, 20], p4: [0, 20], p9: [10, 10], p11: [30, 10] },
  entities: {
    l5: { type: 'line', p1: 'p1', p2: 'p2', construction: false },
    l6: { type: 'line', p1: 'p2', p2: 'p3', construction: false },
    l7: { type: 'line', p1: 'p3', p2: 'p4', construction: false },
    l8: { type: 'line', p1: 'p4', p2: 'p1', construction: false },
    c10: { type: 'circle', c: 'p9', r: HOLE_RADIUS, construction: false },
    c12: { type: 'circle', c: 'p11', r: HOLE_RADIUS, construction: false },
  },
  constraints: [],
}

async function ok(res: Awaited<ReturnType<APIRequestContext['post']>>, what: string): Promise<unknown> {
  if (!res.ok()) throw new Error(`${what} failed: ${res.status()} ${await res.text()}`)
  return res.json()
}

export async function makeStandardFixture(request: APIRequestContext): Promise<string> {
  await dropStandardFixture(request)
  const made = (await ok(await request.post('/documents', { data: { name: STANDARD_FIXTURE } }), 'create the Document')) as { id: string }
  const id = made.id
  await ok(await request.post(`/documents/${id}/open`, { data: {} }), 'open')
  const tab = `/documents/${id}/tabs/T1`
  const sketch = { id: 'F1', type: 'sketch', name: 'Sketch 1', suppressed: false, params: { plane: { kind: 'std', name: 'Top' }, sketch: SKETCH } }
  await ok(await request.post(`${tab}/edit`, { data: { op: 'add_feature', feature: sketch } }), 'add the sketch')
  const headers = { 'X-Client-Id': CLIENT }
  // the plate is the first region of the sketch: the rectangle less the two discs
  const dialog = (await ok(await request.post(`${tab}/features/dialog`, { data: { type: 'extrude', picks: [{ part: 'F1', kind: 'region', index: 1 }] }, headers }), 'open Extrude')) as { dialog: string }
  await ok(await request.post(`${tab}/dialog/${dialog.dialog}/update`, { data: { values: { depth: 5 } }, headers }), 'set the depth')
  await ok(await request.post(`${tab}/dialog/${dialog.dialog}/accept`, { data: {}, headers }), 'accept')
  const added = (await ok(await request.post(`/documents/${id}/tabs`, { data: { kind: 'assembly', name: 'Plate assembly' } }), 'add the Assembly')) as { tab: { id: string } }
  await ok(await request.post(`/documents/${id}/tabs/${added.tab.id}/edit`, { data: { op: 'insert', tab: 'T1' } }), 'insert the plate')
  await ok(await request.post(`/documents/${id}/save`, { data: {} }), 'save')
  await ok(await request.post(`/documents/${id}/close`, { data: {} }), 'close')
  return id
}

/** Close every Document and delete the fixture's folder, if there is one. */
export async function dropStandardFixture(request: APIRequestContext): Promise<void> {
  await closeAll(request)
  removeDocument(STANDARD_FIXTURE)
}

/** The fixture's Assembly open in its tab, the plate drawn. */
export async function openPlateAssembly(page: Page): Promise<void> {
  await openApp(page, { document: STANDARD_FIXTURE, model: false })
  await openAssemblyTab(page, 1)
  await expect(page.locator('[data-instance-row]')).toHaveCount(1)
}

/** The Insert panel's Standard parts pane, on the socket head cap screw at M5 x 16. */
export async function openScrewPane(page: Page, desktop: boolean): Promise<void> {
  if (desktop) await page.keyboard.press('i')
  else await page.locator('[data-strip="assembly"] [data-tool="insert"]').click()
  await page.locator('[data-insert-source="Standard parts"]').click()
  await page.getByTestId('standard-pane').waitFor()
  await page.locator('[data-std-type="sp:fasteners/iso4762"]').click()
  await page.locator('[data-std-field="size"]').click()
  await page.locator('[data-std-option="M5"]').click()
}

/**
 * Where a hole's rim is on screen: the point of the circle about `centre` (the plate's own coordinates) at `angle` degrees, found
 * through the pick hook, which of the spots around it picks an edge of the instance. Not at 0 degrees: the seam of the hole's wall
 * is there.
 */
export async function rimSpot(page: Page, instance: string, centre: readonly [number, number, number], angle = 90): Promise<Spot> {
  const view = await settledAssembly(page)
  const T = view.placements[instance]!
  const cam = view.camera as Parameters<typeof project>[0]
  const a = (angle * Math.PI) / 180
  const local = [centre[0] + HOLE_RADIUS * Math.cos(a), centre[1] + HOLE_RADIUS * Math.sin(a), centre[2]]
  const world = [0, 1, 2].map((row) => T[row]![0]! * local[0]! + T[row]![1]! * local[1]! + T[row]![2]! * local[2]! + T[row]![3]!) as unknown as [number, number, number]
  const at = project(cam, world)
  const grid: Spot[] = []
  for (let dy = -5; dy <= 5; dy++) for (let dx = -5; dx <= 5; dx++) grid.push({ x: Math.round(at.x) + dx, y: Math.round(at.y) + dy })
  const hits = await page.evaluate((g) => g.map((s) => window.__freeshapeAssembly!.pickAt(s.x, s.y, 'pen', ['face', 'edge'])), grid)
  let best = -1
  hits.forEach((h, i) => {
    if (h?.kind !== 'edge' || (h as { instance?: string }).instance !== instance) return
    if (best < 0 || Math.hypot(grid[i]!.x - at.x, grid[i]!.y - at.y) < Math.hypot(grid[best]!.x - at.x, grid[best]!.y - at.y)) best = i
  })
  expect(best, `an edge of ${instance} near ${JSON.stringify(at)}`).toBeGreaterThanOrEqual(0)
  return grid[best]!
}

/** The pen touches down on a spot of the view and lifts: in Multi mode the item under it is added to (or taken from) the selection. */
export async function penTap(page: Page, at: Spot): Promise<void> {
  await sendPointer(page, [
    { phase: 'down', kind: 'pen', id: 11, ...at },
    { phase: 'move', kind: 'pen', id: 11, ...at },
    { phase: 'up', kind: 'pen', id: 11, ...at, pressure: 0 },
  ])
}

/** Both holes' rims picked, one after the other. */
export async function pickBothRims(page: Page): Promise<void> {
  for (const centre of HOLES) await penTap(page, await rimSpot(page, 'I1', centre))
}
