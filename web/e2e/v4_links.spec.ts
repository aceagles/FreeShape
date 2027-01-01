import { expect, test } from '@playwright/test'
import type { APIRequestContext, Locator, Page } from '@playwright/test'
import { decodeOutputs, isStudio } from '../src/wire/index.ts'
import type { StudioOutputs } from '../src/wire/index.ts'
import { asPerson } from './hosted.ts'

// Slice V4, links across hosted Documents, against `serve --hosted` in dev identity mode (scripts/web/e2e-hosted.sh v4):
// in D2, A starts a Derived and picks D1 and its Version v1; after D1 gets v2 the top bar's updates notice appears, and
// Update changes the view. No request of the page may fail. Whole-screen shots go to test-results/hosted/<spec folder>/.
const ALICE = 'alice-v4@example.test'
const SOURCE = 'Links plate'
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

async function outputs(request: APIRequestContext, doc: string, tab: string): Promise<StudioOutputs> {
  const r = await request.get(`/documents/${doc}/tabs/${tab}/outputs`)
  expect(r.status()).toBe(200)
  const body = await r.body()
  const out = decodeOutputs(body.buffer.slice(body.byteOffset, body.byteOffset + body.byteLength) as ArrayBuffer)
  if (!isStudio(out)) throw new Error('not a Part Studio')
  return out
}

async function edit(request: APIRequestContext, doc: string, tab: string, op: object): Promise<void> {
  const r = await request.post(`/documents/${doc}/tabs/${tab}/edit`, { data: op })
  expect(r.status(), await r.text()).toBe(200)
}

/** A new open Document with one Part Studio. */
async function makeDocument(request: APIRequestContext, name: string) {
  const made = await request.post('/documents', { data: { name } })
  expect(made.status()).toBe(201)
  const doc = (await made.json()).id as string
  expect((await request.post(`/documents/${doc}/open`, { data: {} })).status()).toBe(200)
  const added = await request.post(`/documents/${doc}/tabs`, { data: { kind: 'studio' } })
  expect(added.status()).toBe(201)
  return { doc, tab: (await added.json()).tab.id as string }
}

const version = async (request: APIRequestContext, doc: string, name: string) => expect((await request.post(`/documents/${doc}/versions`, { data: { name } })).status()).toBe(201)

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

/** The height (z) of what the view draws, in mm, to 0.1; 0 while it draws nothing. */
const height = (page: Page) =>
  page.evaluate(() => {
    const b = window.__freeshapeViewport?.modelBounds()
    return b ? Math.round((b.hi[2]! - b.lo[2]!) * 10) / 10 : 0
  })

/** Choose `option` in the dialog's choice row `label`: segments, or a field that opens its list. */
async function choose(dialog: Locator, label: string, option: string) {
  const field = dialog.getByRole('button', { name: new RegExp(`^${label}, `) })
  const group = dialog.getByRole('radiogroup', { name: label, exact: true })
  await expect(field.or(group).first()).toBeVisible({ timeout: 30_000 })
  if (await field.isVisible()) await field.click()
  const radio = group.getByRole('radio', { name: option, exact: true })
  await radio.click()
  // a list closes on the pick; the row then names what the server answered
  await expect(field.filter({ hasText: option }).or(group.getByRole('radio', { name: option, exact: true, checked: true }))).toBeVisible({ timeout: 30_000 })
}

test('derive from another Document at v1, then update to v2 from the notice', async ({ browser }, testInfo) => {
  test.setTimeout(240_000)
  const alice = await asPerson(browser, ALICE)
  try {
    const source = await makeDocument(alice.request, SOURCE)
    const feature = (type: string, name: string, params: object) => ({ type, name, suppressed: false, params })
    await edit(alice.request, source.doc, source.tab, { op: 'add_feature', feature: feature('sketch', 'Sketch 1', { plane: TOP, sketch: RECTANGLE }) })
    const sketch = (await outputs(alice.request, source.doc, source.tab)).sketches[0]!
    const region = { sketch: sketch.id, ...sketch.regions[0]!, ...(sketch.regionNames?.[0] ? { name: sketch.regionNames[0] } : {}) }
    await edit(alice.request, source.doc, source.tab, {
      op: 'add_feature',
      feature: feature('extrude', 'Extrude 1', { regions: [region], faces: [], end: 'blind', depth: 10, depth2: 10, second: false, flip: false, op: 'new' }),
    })
    await version(alice.request, source.doc, 'v1')
    const part = (await outputs(alice.request, source.doc, source.tab)).parts[0]!
    const user = await makeDocument(alice.request, 'Links user')

    const page = await alice.newPage()
    const failed = watch(page)
    await page.goto(`/?doc=${user.doc}`)
    await expect(page.getByTestId('shell')).toBeVisible({ timeout: 30_000 })
    await expect(page.getByTestId('link-status')).toHaveText('Connected', { timeout: 30_000 })

    // Derived: Another Document, D1, v1, its Part Studio, its part
    await page.locator('.tool-strip').getByRole('button', { name: /^Create/ }).click()
    await page.getByRole('menuitem', { name: /^Derived/ }).click()
    const dialog = page.getByRole('dialog', { name: /^Derived/ })
    await expect(dialog).toBeVisible({ timeout: 30_000 })
    await choose(dialog, 'Document', 'Another Document')
    await choose(dialog, 'Document name', SOURCE)
    await choose(dialog, 'Version', 'v1')
    const studio = dialog.getByTestId('version-studios').locator(`[data-picker-studio="${source.tab}"]`)
    await studio.click()
    await expect(studio).toHaveAttribute('aria-current', 'true')
    const tick = dialog.getByRole('checkbox', { name: part.name, exact: true })
    await tick.click()
    await expect(dialog.getByRole('tab', { name: 'Parts (1)' })).toBeVisible()
    await page.screenshot({ path: testInfo.outputPath('derived-dialog.png') })
    await page.locator('.dialog-header').getByRole('button', { name: 'Accept', exact: true }).click()
    await expect(dialog).toHaveCount(0, { timeout: 30_000 })
    await expect(page.locator('.part-select[data-part]')).toHaveCount(1, { timeout: 30_000 })
    await expect.poll(() => height(page), { timeout: 30_000 }).toBe(10)
    const notice = page.getByRole('button', { name: /^Linked Documents/ })
    await expect(notice).toHaveCount(0)

    // D1 gets v2; nothing of D2 changes, so the page asks again when its window takes the focus
    const extrude = (await outputs(alice.request, source.doc, source.tab)).features.find((f) => f.name === 'Extrude 1')!.id
    await edit(alice.request, source.doc, source.tab, { op: 'set_param', feature: extrude, key: 'depth', value: 30 })
    await version(alice.request, source.doc, 'v2')
    await page.evaluate(() => window.dispatchEvent(new Event('focus')))
    await expect(notice).toBeVisible({ timeout: 30_000 })
    expect(await height(page)).toBe(10)
    // with the notice in the top bar, the open tab is still whole there (1024 px, the hosted bar's extra buttons)
    await expect(page.locator('.top-bar .tab-button[aria-current="page"]')).toBeInViewport({ ratio: 0.99 })
    await notice.click()
    const panel = page.getByRole('dialog', { name: 'Linked Documents' })
    await expect(panel).toContainText('Version v1 → v2')
    await page.screenshot({ path: testInfo.outputPath('update-offered.png') })
    await panel.getByRole('button', { name: `Update ${SOURCE}` }).click()
    await expect.poll(() => height(page), { timeout: 30_000 }).toBe(30)
    await expect(notice).toHaveCount(0, { timeout: 30_000 })
    await page.screenshot({ path: testInfo.outputPath('updated.png') })
    expect(failed).toEqual([])
  } finally {
    await alice.close()
  }
})
