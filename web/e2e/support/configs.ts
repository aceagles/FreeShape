import type { APIRequestContext } from '@playwright/test'
import { closeAll, measureTab, removeDocument } from './docs.ts'

/**
 * The fixture of the configuration specs (I1.6), built from scratch through the server: a Document with a Variable w = 10, a
 * 40 x 25 mm sketch on the Top plane and an Extrude of depth #w, and two configurations, A (w = 10) and B (w = 30), A active.
 * The Document is left closed and saved; the spec opens it from the home screen.
 */
export const CONFIG_FIXTURE = 'Config picker fixture'
const CLIENT = 'client-p1-configs-setup'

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

async function ok(res: Awaited<ReturnType<APIRequestContext['post']>>, what: string): Promise<unknown> {
  if (!res.ok()) throw new Error(`${what} failed: ${res.status()} ${await res.text()}`)
  return res.json()
}

export async function makeConfigFixture(request: APIRequestContext): Promise<string> {
  await dropConfigFixture(request)
  const made = (await ok(await request.post('/documents', { data: { name: CONFIG_FIXTURE } }), 'create the Document')) as { id: string }
  const id = made.id
  await ok(await request.post(`/documents/${id}/open`, { data: {} }), 'open')
  const tab = `/documents/${id}/tabs/T1`
  const edit = (data: Record<string, unknown>, what: string) => request.post(`${tab}/edit`, { data }).then((r) => ok(r, what))
  const variable = { id: 'F1', type: 'variable', name: 'w', suppressed: false, params: { name: 'w', expr: '10' } }
  const sketch = { id: 'F2', type: 'sketch', name: 'Sketch 1', suppressed: false, params: { plane: { kind: 'std', name: 'Top' }, sketch: RECTANGLE } }
  await edit({ op: 'add_feature', feature: variable }, 'add the variable')
  await edit({ op: 'add_feature', feature: sketch }, 'add the sketch')
  const headers = { 'X-Client-Id': CLIENT }
  const dialog = (await ok(await request.post(`${tab}/features/dialog`, { data: { type: 'extrude', picks: [{ part: 'F2', kind: 'region', index: 1 }] }, headers }), 'open Extrude')) as { dialog: string }
  // the depth is the expression #w, so it follows the active configuration
  await ok(await request.post(`${tab}/dialog/${dialog.dialog}/update`, { data: { values: { depth: '#w' } }, headers }), 'set the depth to #w')
  await ok(await request.post(`${tab}/dialog/${dialog.dialog}/accept`, { data: {}, headers }), 'accept')
  await edit({ op: 'set_configs', rows: [{ name: 'A', vars: { w: '10' }, suppress: [] }, { name: 'B', vars: { w: '30' }, suppress: [] }], active: 0 }, 'set the configurations')
  await ok(await request.post(`/documents/${id}/save`, { data: {} }), 'save')
  await ok(await request.post(`/documents/${id}/close`, { data: {} }), 'close')
  return id
}

/** Close every Document and delete the fixture's folder, if there is one. */
export async function dropConfigFixture(request: APIRequestContext): Promise<void> {
  await closeAll(request)
  removeDocument(CONFIG_FIXTURE)
}

/**
 * The fixture of the Configurations table spec (I1.7): the Document of makeConfigFixture without its configurations, and a
 * 2 mm Fillet on one vertical edge of the extrusion, so a part has 7 faces and 6 once the Fillet is suppressed.
 */
export const CONFIG_TABLE_FIXTURE = 'Config table fixture'

export async function makeConfigTableFixture(request: APIRequestContext): Promise<string> {
  await dropConfigTableFixture(request)
  const made = (await ok(await request.post('/documents', { data: { name: CONFIG_TABLE_FIXTURE } }), 'create the Document')) as { id: string }
  const id = made.id
  await ok(await request.post(`/documents/${id}/open`, { data: {} }), 'open')
  const tab = `/documents/${id}/tabs/T1`
  const edit = (data: Record<string, unknown>, what: string) => request.post(`${tab}/edit`, { data }).then((r) => ok(r, what))
  const headers = { 'X-Client-Id': CLIENT }
  const accept = async (type: string, picks: unknown[], values: Record<string, unknown>, what: string) => {
    const dialog = (await ok(await request.post(`${tab}/features/dialog`, { data: { type, picks }, headers }), `open ${what}`)) as { dialog: string }
    await ok(await request.post(`${tab}/dialog/${dialog.dialog}/update`, { data: { values }, headers }), `set ${what}`)
    await ok(await request.post(`${tab}/dialog/${dialog.dialog}/accept`, { data: {}, headers }), `accept ${what}`)
  }
  await edit({ op: 'add_feature', feature: { id: 'F1', type: 'variable', name: 'w', suppressed: false, params: { name: 'w', expr: '10' } } }, 'add the variable')
  await edit({ op: 'add_feature', feature: { id: 'F2', type: 'sketch', name: 'Sketch 1', suppressed: false, params: { plane: { kind: 'std', name: 'Top' }, sketch: RECTANGLE } } }, 'add the sketch')
  await accept('extrude', [{ part: 'F2', kind: 'region', index: 1 }], { depth: '#w' }, 'Extrude')
  const [part] = await measureTab(request, CONFIG_TABLE_FIXTURE)
  const vertical = part!.edges.find((e) => Math.abs(Math.abs(e.direction[2]) - 1) < 1e-6)
  if (vertical === undefined) throw new Error('the extrusion has no vertical edge to fillet')
  await accept('fillet', [{ part: part!.id, kind: 'edge', index: vertical.index }], { radius: '2' }, 'Fillet')
  await ok(await request.post(`/documents/${id}/save`, { data: {} }), 'save')
  await ok(await request.post(`/documents/${id}/close`, { data: {} }), 'close')
  return id
}

export async function dropConfigTableFixture(request: APIRequestContext): Promise<void> {
  await closeAll(request)
  removeDocument(CONFIG_TABLE_FIXTURE)
}
