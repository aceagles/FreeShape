import { expect, test } from '@playwright/test'
import type { APIRequestContext, Page } from '@playwright/test'
import { decodeOutputs, isStudio } from '../src/wire/index.ts'
import type { StudioOutputs } from '../src/wire/index.ts'
import { asPerson } from './hosted.ts'

// Slice V3, Merge, against `serve --hosted` in dev identity mode (scripts/web/e2e-hosted.sh v3): alt is branched from v1
// and both it and main are edited over the API. A then merges alt into main in the dialog, which shows the clash and the
// skip, and a page left on main shows the Fillet without a reload. The Compare panel reads the result against v1. No
// request of any page may fail. Whole-screen shots go to test-results/hosted/<spec folder>/.
const ALICE = 'alice-v3@example.test'
const NAME = 'Merging bracket'
const TOP = { kind: 'std', name: 'Top' }

/** A w x h rectangle at (x, 0), as the sketch param of a sketch feature. */
const rectangle = (x: number, w: number, h: number) => ({
  points: { p1: [x, 0], p2: [x + w, 0], p3: [x + w, h], p4: [x, h] },
  entities: {
    l1: { type: 'line', p1: 'p1', p2: 'p2', construction: false },
    l2: { type: 'line', p1: 'p2', p2: 'p3', construction: false },
    l3: { type: 'line', p1: 'p3', p2: 'p4', construction: false },
    l4: { type: 'line', p1: 'p4', p2: 'p1', construction: false },
  },
  constraints: [],
})

const path = (doc: string, tab: string, tail: string, workspace = 'main') => `/documents/${doc}/tabs/${tab}/${tail}${workspace === 'main' ? '' : `?workspace=${workspace}`}`

async function outputs(request: APIRequestContext, doc: string, tab: string, workspace = 'main'): Promise<StudioOutputs> {
  const r = await request.get(path(doc, tab, 'outputs', workspace))
  expect(r.status()).toBe(200)
  const body = await r.body()
  const out = decodeOutputs(body.buffer.slice(body.byteOffset, body.byteOffset + body.byteLength) as ArrayBuffer)
  if (!isStudio(out)) throw new Error('not a Part Studio')
  return out
}

async function edit(request: APIRequestContext, doc: string, tab: string, op: object, workspace = 'main'): Promise<void> {
  const r = await request.post(path(doc, tab, 'edit', workspace), { data: op })
  expect(r.status(), await r.text()).toBe(200)
}

const add = (request: APIRequestContext, doc: string, tab: string, type: string, name: string, params: object, workspace = 'main') =>
  edit(request, doc, tab, { op: 'add_feature', feature: { type, name, suppressed: false, params } }, workspace)

const featureId = async (request: APIRequestContext, doc: string, tab: string, name: string, workspace = 'main') => (await outputs(request, doc, tab, workspace)).features.find((f) => f.name === name)!.id

async function extrude(request: APIRequestContext, doc: string, tab: string, name: string, sketchName: string, depth: number, flip = false, workspace = 'main') {
  const id = await featureId(request, doc, tab, sketchName, workspace)
  const sketch = (await outputs(request, doc, tab, workspace)).sketches.find((s) => s.id === id)!
  const region = { sketch: sketch.id, ...sketch.regions[0]!, ...(sketch.regionNames?.[0] ? { name: sketch.regionNames[0] } : {}) }
  await add(request, doc, tab, 'extrude', name, { regions: [region], faces: [], end: 'blind', depth, depth2: 10, second: false, flip, op: 'new' }, workspace)
}

/** The stored reference to the upright edge through the origin, of a box `height` deep. */
async function cornerEdge(request: APIRequestContext, doc: string, tab: string, height: number, workspace: string) {
  for (const part of (await outputs(request, doc, tab, workspace)).parts) {
    for (let index = 1; index <= 12; index++) {
      const r = await request.post(path(doc, tab, 'refs', workspace), { data: { picks: [{ part: part.id, kind: 'edge', index, want: ['edge'] }] } })
      if (r.status() !== 200) break
      const ref = (await r.json()).items[0].ref as { c: number[] }
      if ([0, 0, height / 2].every((want, i) => Math.abs(ref.c[i]! - want) < 0.01)) return ref
    }
  }
  throw new Error('no upright edge at the origin')
}

/** Collect every request of the page the server refused. */
function watch(page: Page) {
  const failed: string[] = []
  page.on('response', (r) => {
    const u = new URL(r.url())
    // a Document with no picture yet answers its thumbnail 404
    // (so may the home page's probe of the archive upload route, which posts nothing on purpose)
    if (r.status() >= 400 && !u.pathname.endsWith('/thumbnail') && u.search !== '?name=probe') failed.push(`${r.status()} ${r.request().method()} ${u.pathname}${u.search}`)
  })
  page.on('pageerror', (e) => failed.push(e.message))
  return failed
}

const features = (page: Page) => page.locator('.panel-row[data-feature]')
const workspaceButton = (page: Page, name: string) => page.getByRole('button', { name: `Workspace ${name}`, exact: true })

/** The shell of the Document on Workspace `name`, connected, with `count` features listed. */
async function onWorkspace(page: Page, name: string, count: number) {
  await expect(page.getByTestId('shell')).toBeVisible({ timeout: 30_000 })
  await expect(workspaceButton(page, name)).toBeVisible({ timeout: 30_000 })
  await expect(page.getByTestId('link-status')).toHaveText('Connected', { timeout: 30_000 })
  await expect(features(page)).toHaveCount(count, { timeout: 30_000 })
}

test('merge alt into main in the dialog, then compare the result with v1', async ({ browser }, testInfo) => {
  test.setTimeout(240_000)
  const alice = await asPerson(browser, ALICE)
  try {
    const request = alice.request
    const made = await request.post('/documents', { data: { name: NAME } })
    expect(made.status()).toBe(201)
    const doc = (await made.json()).id as string
    expect((await request.post(`/documents/${doc}/open`, { data: {} })).status()).toBe(200)
    const added = await request.post(`/documents/${doc}/tabs`, { data: { kind: 'studio' } })
    expect(added.status()).toBe(201)
    const tab = (await added.json()).tab.id as string
    await add(request, doc, tab, 'sketch', 'Sketch 1', { plane: TOP, sketch: rectangle(0, 40, 25) })
    await add(request, doc, tab, 'sketch', 'Sketch 2', { plane: TOP, sketch: rectangle(60, 20, 25) })
    await extrude(request, doc, tab, 'Extrude 1', 'Sketch 1', 10)
    await extrude(request, doc, tab, 'Extrude 2', 'Sketch 2', 8)
    const one = await featureId(request, doc, tab, 'Extrude 1')
    const two = await featureId(request, doc, tab, 'Extrude 2')
    const version = await request.post(`/documents/${doc}/versions`, { data: { name: 'v1' } })
    expect(version.status()).toBe(201)
    const branched = await request.post(`/documents/${doc}/workspaces`, { data: { name: 'alt', from: { version: (await version.json()).id } } })
    expect(branched.status()).toBe(201)
    expect((await request.post(`/documents/${doc}/open?workspace=alt`, { data: {} })).status()).toBe(200)

    await edit(request, doc, tab, { op: 'set_param', feature: one, key: 'depth', value: 20 }, 'alt')
    await add(request, doc, tab, 'fillet', 'Fillet 1', { edges: [await cornerEdge(request, doc, tab, 20, 'alt')], radius: 2 }, 'alt')
    await edit(request, doc, tab, { op: 'set_param', feature: two, key: 'depth', value: 12 }, 'alt')
    await extrude(request, doc, tab, 'Extrude alt', 'Sketch 2', 5, true, 'alt')
    await edit(request, doc, tab, { op: 'set_param', feature: one, key: 'depth', value: 15 })
    await edit(request, doc, tab, { op: 'delete_features', ids: [two] })
    await extrude(request, doc, tab, 'Extrude main', 'Sketch 1', 6, true)

    // one page on alt, which merges, and one left on main, which hears of it
    const watching = await alice.newPage()
    const watchingFailed = watch(watching)
    await watching.goto(`/?doc=${doc}`)
    await onWorkspace(watching, 'main', 4)
    const a = await alice.newPage()
    const failed = watch(a)
    await a.goto(`/?doc=${doc}&w=alt`)
    await onWorkspace(a, 'alt', 6)

    await workspaceButton(a, 'alt').click()
    await a.getByRole('dialog', { name: 'Workspaces' }).getByRole('button', { name: 'Merge into…' }).click()
    const dialog = a.getByRole('dialog', { name: 'Merge into…' })
    await expect(dialog.getByLabel('From')).toHaveValue('alt')
    await expect(dialog.getByLabel('Into')).toHaveValue('main')
    const clashes = dialog.getByRole('region', { name: 'Clashes' })
    await expect(clashes.getByRole('listitem')).toHaveCount(1, { timeout: 30_000 })
    await expect(clashes).toContainText('Extrude 1 · Depth')
    await expect(clashes.locator('[data-wins]')).toContainText('alt: 20 mm')
    await expect(clashes).toContainText('main: 15 mm')
    const skipped = dialog.getByRole('region', { name: 'Skipped' })
    await expect(skipped.getByRole('listitem')).toHaveCount(1)
    await expect(skipped).toContainText('Extrude 2')
    const changes = dialog.getByRole('region', { name: 'Changes' })
    await expect(changes).toContainText('Add Fillet 1')
    await expect(changes).toContainText('Add Extrude alt')
    await a.screenshot({ path: testInfo.outputPath('preview.png') })
    await dialog.getByRole('button', { name: 'Apply' }).click()
    const report = a.getByRole('dialog', { name: 'Merged alt into main' })
    await expect(report).toContainText('applied', { timeout: 60_000 })
    await expect(report.getByRole('region', { name: 'Failed' })).toHaveCount(0)
    await a.screenshot({ path: testInfo.outputPath('report.png') })
    await report.getByRole('button', { name: 'Close' }).last().click()
    await expect(report).toBeHidden()

    // the page on main follows without a reload
    await onWorkspace(watching, 'main', 6)
    for (const name of ['Fillet 1', 'Extrude alt', 'Extrude main']) await expect(features(watching).filter({ hasText: name })).toBeVisible()
    await expect(features(watching).filter({ hasText: 'Extrude 2' })).toHaveCount(0)
    await watching.screenshot({ path: testInfo.outputPath('main-merged.png') })

    // and so does the merger, going to main through the picker
    await workspaceButton(a, 'alt').click()
    await a.getByRole('dialog', { name: 'Workspaces' }).getByTestId('workspace-row').filter({ hasText: 'main' }).locator('.versions-open').click()
    await onWorkspace(a, 'main', 6)
    await expect(features(a).filter({ hasText: 'Fillet 1' })).toBeVisible()

    // Compare, from the Versions panel: v1 (preset) with main
    await a.getByRole('button', { name: 'Versions', exact: true }).click()
    await a.getByRole('complementary', { name: 'Versions and history' }).getByRole('button', { name: 'Compare…' }).click()
    const compare = a.getByRole('dialog', { name: 'Compare' })
    await expect(compare.getByLabel('New')).toHaveValue('w:main')
    const row = (name: string) => compare.getByTestId('compare-feature').filter({ has: a.locator('.merge-subject-inline', { hasText: new RegExp(`^${name}$`) }) })
    for (const name of ['Fillet 1', 'Extrude alt', 'Extrude main']) await expect(row(name)).toHaveAttribute('data-kind', 'added', { timeout: 30_000 })
    await expect(row('Extrude 2')).toHaveAttribute('data-kind', 'removed')
    await expect(row('Extrude 1')).toHaveAttribute('data-kind', 'changed')
    await expect(row('Extrude 1')).toContainText(/depth/i)
    await a.screenshot({ path: testInfo.outputPath('compare.png') })

    expect(failed).toEqual([])
    expect(watchingFailed).toEqual([])
  } finally {
    await alice.close()
  }
})
