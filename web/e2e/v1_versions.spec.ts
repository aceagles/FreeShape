import { expect, test } from '@playwright/test'
import type { APIRequestContext, Page } from '@playwright/test'
import { decodeOutputs, isStudio } from '../src/wire/index.ts'
import type { StudioOutputs } from '../src/wire/index.ts'
import { asPerson } from './hosted.ts'

// Slice V1, Versions and history, against `serve --hosted` in dev identity mode (scripts/web/e2e-hosted.sh v1): A names a
// Version in the panel, changes the model, opens the Version read-only, goes back and restores it; then restores from
// inside a past state, leaves from one, and B with view looks without changing. No request of any page may fail.
// Whole-screen shots go to test-results/hosted/<spec folder>/.
const ALICE = 'alice-v1@example.test'
const BOB = 'bob-v1@example.test'
const NAME = 'Versions and history'
const TOP = { kind: 'std', name: 'Top' }

/** A 40 x 25 rectangle, as the sketch param of a sketch feature. */
const RECTANGLE = {
  points: { p1: [0, 0], p2: [40, 0], p3: [40, 25], p4: [0, 25] },
  entities: {
    l1: { type: 'line', p1: 'p1', p2: 'p2', construction: false },
    l2: { type: 'line', p1: 'p2', p2: 'p3', construction: false },
    l3: { type: 'line', p1: 'p3', p2: 'p4', construction: false },
    l4: { type: 'line', p1: 'p4', p2: 'p1', construction: false },
  },
  constraints: [],
}

const url = (doc: string, tab: string, tail: string) => `/documents/${doc}/tabs/${tab}/${tail}`

/** A Part Studio's outputs on the Workspace main, or (`at`) on a past state. */
async function outputs(request: APIRequestContext, doc: string, tab: string, at?: string): Promise<StudioOutputs> {
  const r = await request.get(url(doc, tab, `outputs${at === undefined ? '' : `?workspace=%40${at}`}`))
  expect(r.status()).toBe(200)
  const body = await r.body()
  const out = decodeOutputs(body.buffer.slice(body.byteOffset, body.byteOffset + body.byteLength) as ArrayBuffer)
  if (!isStudio(out)) throw new Error('not a Part Studio')
  return out
}

/** The (id, hash) of every part. */
const parts = async (request: APIRequestContext, doc: string, tab: string, at?: string) =>
  (await outputs(request, doc, tab, at)).parts.map((p) => [p.id, p.hash])

async function edit(request: APIRequestContext, doc: string, tab: string, op: object): Promise<void> {
  const r = await request.post(url(doc, tab, 'edit'), { data: op })
  expect(r.status(), await r.text()).toBe(200)
}

/** From the home screen: tap the Document's row and wait for the shell. */
async function openFromHome(page: Page, name: string) {
  await page.goto('/')
  const home = page.getByTestId('home')
  const shell = page.getByTestId('shell')
  await expect(home.or(shell)).toBeVisible({ timeout: 30_000 })
  if (await home.isVisible()) await page.locator('.doc-row', { has: page.locator('.doc-name', { hasText: new RegExp(`^${name}$`) }) }).click()
  await expect(shell).toBeVisible({ timeout: 30_000 })
  await expect(page.getByTestId('link-status')).toHaveText('Connected', { timeout: 30_000 })
}

/** Collect every request of the page the server refused, and the paths it asked for. */
function watch(page: Page) {
  const failed: string[] = []
  const asked: string[] = []
  page.on('response', (r) => {
    const u = new URL(r.url())
    asked.push(u.pathname + u.search)
    // a Document with no picture yet answers its thumbnail 404
    // (so may the home page's probe of the archive upload route, which posts nothing on purpose)
    if (r.status() >= 400 && !u.pathname.endsWith('/thumbnail') && u.search !== '?name=probe') failed.push(`${r.status()} ${r.request().method()} ${u.pathname}${u.search}`)
  })
  page.on('pageerror', (e) => failed.push(e.message))
  return { failed, asked }
}

const visibleParts = (page: Page) => page.evaluate(() => window.__freeshapeViewport?.visibleParts ?? -1)
const createTool = (page: Page) => page.getByRole('toolbar', { name: 'Tools' }).getByRole('button', { name: 'Create' })

test('name a Version, open past states read-only, and restore them through the panel', async ({ browser }, testInfo) => {
  test.setTimeout(240_000)
  const alice = await asPerson(browser, ALICE)
  const bob = await asPerson(browser, BOB)
  try {
    const made = await alice.request.post('/documents', { data: { name: NAME } })
    expect(made.status()).toBe(201)
    const doc = (await made.json()).id as string
    expect((await alice.request.post(`/documents/${doc}/open`, { data: {} })).status()).toBe(200)
    const added = await alice.request.post(`/documents/${doc}/tabs`, { data: { kind: 'studio' } })
    expect(added.status()).toBe(201)
    const tab = (await added.json()).tab.id as string
    const feature = (type: string, name: string, params: object) => ({ type, name, suppressed: false, params })
    await edit(alice.request, doc, tab, { op: 'add_feature', feature: feature('sketch', 'Sketch 1', { plane: TOP, sketch: RECTANGLE }) })
    const sketch = (await outputs(alice.request, doc, tab)).sketches[0]!
    const region = { sketch: sketch.id, ...sketch.regions[0]!, ...(sketch.regionNames?.[0] ? { name: sketch.regionNames[0] } : {}) }
    await edit(alice.request, doc, tab, {
      op: 'add_feature',
      feature: feature('extrude', 'Extrude 1', { regions: [region], faces: [], end: 'blind', depth: 10, depth2: 10, second: false, flip: false, op: 'new' }),
    })
    const atV1 = await parts(alice.request, doc, tab)
    expect(atV1).toHaveLength(1)
    const extrudeId = (await outputs(alice.request, doc, tab)).features.find((f) => f.name === 'Extrude 1')!.id
    const depth = (value: number) => edit(alice.request, doc, tab, { op: 'set_param', feature: extrudeId, key: 'depth', value })

    const a = await alice.newPage()
    const seen = watch(a)
    await openFromHome(a, NAME)
    await expect.poll(() => visibleParts(a), { timeout: 30_000 }).toBe(1)

    // create v1 in the panel
    await a.getByRole('button', { name: 'Versions', exact: true }).click()
    const panel = a.getByRole('complementary', { name: 'Versions and history' })
    await expect(panel.getByTestId('history-row').first()).toBeVisible({ timeout: 30_000 })
    await panel.getByRole('button', { name: 'Create Version' }).click()
    const dialog = a.getByRole('dialog', { name: 'Create Version' })
    await dialog.getByLabel('Name').fill('v1')
    await dialog.getByLabel('Note').fill('first cut')
    await dialog.getByRole('button', { name: 'Create' }).click()
    await expect(dialog).toBeHidden()
    const version = panel.getByTestId('version-row')
    await expect(version).toHaveCount(1)
    await expect(version).toContainText('first cut')
    await expect(version).toContainText(ALICE.split('@')[0]!)
    const v1 = (await (await alice.request.get(`/documents/${doc}/versions`)).json()).versions[0] as { id: string; microversion: string }

    // the model moves on; the history follows
    const rows = await panel.getByTestId('history-row').count()
    await depth(25)
    await expect(panel.getByTestId('history-row')).toHaveCount(rows + 1, { timeout: 30_000 })
    const deeper = await parts(alice.request, doc, tab)
    expect(deeper).not.toEqual(atV1)
    await a.screenshot({ path: testInfo.outputPath('panel.png') })

    // open v1 read-only
    const banner = a.getByTestId('past-banner')
    await version.locator('.versions-open').click()
    await expect(banner).toContainText('Version "v1"', { timeout: 30_000 })
    await expect(a.getByTestId('link-status')).toHaveText('Connected', { timeout: 30_000 })
    await expect.poll(() => visibleParts(a), { timeout: 30_000 }).toBe(1)
    await expect(createTool(a)).toBeDisabled()
    await expect(a.locator('.panel-row[data-feature]')).toHaveCount(2)
    await expect(version).toHaveAttribute('data-current', '')
    const past = `workspace=%40${v1.microversion}`
    await expect.poll(() => seen.asked.some((p) => p.includes('/display') && p.includes(past))).toBe(true)
    expect(await parts(alice.request, doc, tab, v1.microversion)).toEqual(atV1)
    await a.waitForTimeout(2000) // as below
    await a.screenshot({ path: testInfo.outputPath('past-v1.png') })
    // the Workspace moving on does not move the past state on screen
    const from = seen.asked.length
    await depth(30)
    await a.waitForTimeout(1500)
    expect(seen.asked.slice(from).filter((p) => p.includes(`/tabs/${tab}/`))).toEqual([])
    await expect(banner).toBeVisible()

    // back to the Workspace: live again, and it hears the next edit
    await banner.getByRole('button', { name: 'Back to Workspace' }).click()
    await expect(banner).toBeHidden({ timeout: 30_000 })
    await expect(createTool(a)).toBeEnabled({ timeout: 30_000 })
    await expect.poll(() => visibleParts(a), { timeout: 30_000 }).toBe(1)
    await expect(panel.getByTestId('history-row')).toHaveCount(rows + 2, { timeout: 30_000 }) // the edit made while away
    await depth(35)
    await expect(panel.getByTestId('history-row')).toHaveCount(rows + 3, { timeout: 30_000 })

    // restore v1 through the panel
    const count = await panel.getByTestId('history-row').count()
    await version.getByRole('button', { name: /^Restore/ }).click()
    await a.getByRole('dialog', { name: 'Restore?' }).getByRole('button', { name: 'Restore' }).click()
    await expect(panel.getByTestId('history-row')).toHaveCount(count + 1, { timeout: 30_000 })
    await expect(panel.getByTestId('history-row').first()).toContainText('Restored')
    await expect(panel.getByTestId('history-row').first()).toContainText('Restore to v1')
    await expect.poll(() => parts(alice.request, doc, tab)).toEqual(atV1)
    await expect.poll(() => visibleParts(a), { timeout: 30_000 }).toBe(1)
    await a.screenshot({ path: testInfo.outputPath('restored.png') })

    // from inside a past state: open one history row, then another, then restore the state before the restore
    const before = panel.getByTestId('history-row').nth(1)
    await panel.getByTestId('history-row').nth(2).locator('.versions-open').click()
    await expect(banner).toBeVisible({ timeout: 30_000 })
    await before.locator('.versions-open').click()
    await expect(before).toHaveAttribute('data-current', '', { timeout: 30_000 })
    const final = await panel.getByTestId('history-row').count()
    await before.getByRole('button', { name: /^Restore/ }).click()
    await a.getByRole('dialog', { name: 'Restore?' }).getByRole('button', { name: 'Restore' }).click()
    await expect(banner).toBeHidden({ timeout: 30_000 })
    await expect(panel.getByTestId('history-row')).toHaveCount(final + 1, { timeout: 30_000 })
    await expect.poll(() => parts(alice.request, doc, tab)).not.toEqual(atV1)
    await expect(createTool(a)).toBeEnabled({ timeout: 30_000 })

    // leaving from a past state, and opening the Document again, is on the Workspace
    await version.locator('.versions-open').click()
    await expect(banner).toBeVisible({ timeout: 30_000 })
    await expect.poll(() => visibleParts(a), { timeout: 30_000 }).toBe(1) // loaded, so no request is cut off by leaving
    await a.getByRole('button', { name: /^(Home|Back to Documents)$/ }).click()
    await expect(a.getByTestId('home')).toBeVisible({ timeout: 30_000 })
    await openFromHome(a, NAME)
    await expect(banner).toBeHidden()
    await expect(createTool(a)).toBeEnabled({ timeout: 30_000 })
    expect(seen.failed).toEqual([])

    // B, with view, opens the Version but can neither create nor restore
    const shared = await alice.request.put(`/documents/${doc}/shares`, { data: { grants: [{ kind: 'person', email: BOB, role: 'view' }] } })
    expect(shared.status()).toBe(200)
    const b = await bob.newPage()
    const bSeen = watch(b)
    await openFromHome(b, NAME)
    await b.getByRole('button', { name: 'Versions', exact: true }).click()
    const bPanel = b.getByRole('complementary', { name: 'Versions and history' })
    await expect(bPanel.getByTestId('version-row')).toHaveCount(1, { timeout: 30_000 })
    await expect(bPanel.getByRole('button', { name: /Create Version|^Restore/ })).toHaveCount(0)
    await bPanel.getByTestId('version-row').locator('.versions-open').click()
    await expect(b.getByTestId('past-banner')).toBeVisible({ timeout: 30_000 })
    await expect.poll(() => visibleParts(b), { timeout: 30_000 }).toBe(1)
    await b.waitForTimeout(2000) // the mesh is drawn a moment after the part is counted
    await b.screenshot({ path: testInfo.outputPath('view-only-past.png') })
    await b.getByTestId('past-banner').getByRole('button', { name: 'Back to Workspace' }).click()
    await expect(b.getByTestId('past-banner')).toBeHidden({ timeout: 30_000 })
    expect(bSeen.failed).toEqual([])
  } finally {
    await alice.close()
    await bob.close()
  }
})
