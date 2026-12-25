import type { APIRequestContext, Page } from '@playwright/test'
import { FIXTURE, makeFixture } from './create.ts'
import { idOf } from './docs.ts'
import type { P3 } from './pick.ts'
import { pickAll, project } from './pick.ts'
import { settled } from './viewport.ts'

/**
 * The fixture of the Fill specs and shots (card I3.13), built through the server: the create fixture (a 40 x 25 x 10 mm
 * block) with a 20 x 10 mm rectangular hole cut through it. The Document is left closed and saved; open it by name (FIXTURE)
 * from the home screen. Nothing here decodes the model, so the screenshot script (plain Node) can use it too.
 */
const CLIENT = 'client-i3-13-setup'

const HOLE = {
  points: { origin: [0, 0], p1: [10, 7.5], p2: [30, 7.5], p3: [30, 17.5], p4: [10, 17.5] },
  entities: {
    l5: { type: 'line', p1: 'p1', p2: 'p2', construction: false },
    l6: { type: 'line', p1: 'p2', p2: 'p3', construction: false },
    l7: { type: 'line', p1: 'p3', p2: 'p4', construction: false },
    l8: { type: 'line', p1: 'p4', p2: 'p1', construction: false },
  },
  constraints: [],
}

async function ok(res: Awaited<ReturnType<APIRequestContext['post']>>, what: string): Promise<unknown> {
  if (!res.ok()) throw new Error(`${what} failed: ${res.status()} ${await res.text()}`)
  return res.json()
}

export async function makeHoleFixture(request: APIRequestContext): Promise<void> {
  const id = await makeFixture(request, { solid: true })
  const tab = `/documents/${id}/tabs/T1`
  const headers = { 'X-Client-Id': CLIENT }
  await ok(await request.post(`/documents/${id}/open`, { data: {} }), 'open')
  const sketch = { id: 'F3', type: 'sketch', name: 'Hole sketch', suppressed: false, params: { plane: { kind: 'std', name: 'Top' }, sketch: HOLE } }
  await ok(await request.post(`${tab}/edit`, { data: { op: 'add_feature', feature: sketch } }), 'add the hole sketch')
  const dialog = (await ok(await request.post(`${tab}/features/dialog`, { data: { type: 'extrude', picks: [{ part: 'F3', kind: 'region', index: 1 }] }, headers }), 'open Extrude')) as { dialog: string }
  await ok(await request.post(`${tab}/dialog/${dialog.dialog}/update`, { data: { values: { depth: 10, op: 'remove' } }, headers }), 'cut the hole')
  await ok(await request.post(`${tab}/dialog/${dialog.dialog}/accept`, { data: {}, headers }), 'accept the cut')
  await ok(await request.post(`/documents/${id}/save`, { data: {} }), 'save')
  await ok(await request.post(`/documents/${id}/close`, { data: {} }), 'close')
}

/** The middle of each edge of the hole's top, in model mm (the block is 40 x 25 x 10, the hole 20 x 10 centred in it). */
const RIM: ReadonlyArray<P3> = [[20, 7.5, 10], [30, 12.5, 10], [20, 17.5, 10], [10, 12.5, 10]]

/**
 * With the fixture open in the view: add a Fill over the four edges of the hole's top, edge `tangent` at Tangency and the rest
 * at Position. Each edge is found where a pen picks it at the middle of its edge on screen, and named by the refs route.
 */
export async function addFill(page: Page, opts: { tangent: number }): Promise<void> {
  const cam = (await settled(page)).camera
  const spots = RIM.map((p) => project(cam, p))
  const hits = await pickAll(page, spots, 'pen', ['edge'])
  const picks = hits.map((h, i) => {
    if (h?.kind !== 'edge') throw new Error(`no edge is picked at the middle of rim edge ${i + 1}`)
    return { part: h.part, kind: 'edge', index: h.index + 1, want: ['edge'] }
  })
  if (new Set(picks.map((p) => p.index)).size !== 4) throw new Error('the four rim spots do not pick four edges')
  const id = await idOf(page.request, FIXTURE)
  const tab = `/documents/${id}/tabs/T1`
  const headers = { 'X-Client-Id': CLIENT }
  const got = (await ok(await page.request.post(`${tab}/refs`, { data: { picks }, headers }), 'resolve the edges')) as { items: Array<{ ok: boolean; kind: string; ref: unknown }> }
  const edges = got.items.map((it, i) => ({ ref: { kind: 'edge', edge: it.ref }, continuity: i === opts.tangent ? 'tangency' : 'position', faces: [] }))
  const fill = { id: 'F5', type: 'fill', name: 'Fill 1', suppressed: false, params: { edges, guides: [], op: 'new', scope: [] } }
  await ok(await page.request.post(`${tab}/edit`, { data: { op: 'add_feature', feature: fill } }), 'add the Fill')
}

export { FIXTURE }
