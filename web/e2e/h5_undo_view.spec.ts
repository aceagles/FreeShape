import { expect, test } from '@playwright/test'
import type { APIRequestContext, Page } from '@playwright/test'
import { decodeOutputs, isStudio } from '../src/wire/index.ts'
import type { StudioOutputs } from '../src/wire/index.ts'
import { asPerson } from './hosted.ts'
import { dragRollbackTo } from './support/features.ts'

// Slice H5, per-person undo and view, against `serve --hosted` in dev identity mode (scripts/web/e2e-hosted.sh 5): A rolls
// the Part Studio back and hides its part while B's view stays whole; then A and B change the same depth, A taps Undo and
// the message modal says the undo skipped it, naming B. Whole-screen shots go to test-results/hosted/<spec folder>/.
const ALICE = 'alice-h5@example.test'
const BOB = 'bob-h5@example.test'
const NAME = 'Undo and view'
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

async function outputs(request: APIRequestContext, doc: string, tab: string): Promise<StudioOutputs> {
  const body = await (await request.get(url(doc, tab, 'outputs'))).body()
  const out = decodeOutputs(body.buffer.slice(body.byteOffset, body.byteOffset + body.byteLength) as ArrayBuffer)
  if (!isStudio(out)) throw new Error('not a Part Studio')
  return out
}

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

/** How many parts the page's viewport draws (its test hook). */
const visibleParts = (page: Page) => page.evaluate(() => window.__freeshapeViewport?.visibleParts ?? -1)

/** What a person sees of the model, decoded: the parts (id, hash, hidden), the features (id, hidden) and the bar. */
const seen = (o: StudioOutputs) => ({
  parts: o.parts.map((p) => [p.id, p.hash, p.hidden]),
  features: o.features.map((f) => [f.id, f.hidden]),
  rollback: o.rollback,
})

test('A rolls back and hides a part, B sees it whole; A undoes and sees the skipped notice', async ({ browser }, testInfo) => {
  const alice = await asPerson(browser, ALICE)
  const bob = await asPerson(browser, BOB)
  try {
    const made = await alice.request.post('/documents', { data: { name: NAME } })
    expect(made.status()).toBe(201)
    const doc = (await made.json()).id as string
    expect((await alice.request.post(`/documents/${doc}/open`, { data: {} })).status()).toBe(200)
    const shared = await alice.request.put(`/documents/${doc}/shares`, { data: { grants: [{ kind: 'person', email: BOB, role: 'edit' }] } })
    expect(shared.status()).toBe(200)
    const added = await alice.request.post(`/documents/${doc}/tabs`, { data: { kind: 'studio' } })
    expect(added.status()).toBe(201)
    const tab = (await added.json()).tab.id as string

    // a sketch, an extrude of it and two variables, all B's, so A's undo stack starts empty
    const feature = (type: string, name: string, params: object) => ({ type, name, suppressed: false, params })
    await edit(bob.request, doc, tab, { op: 'add_feature', feature: feature('sketch', 'Sketch 1', { plane: TOP, sketch: RECTANGLE }) })
    const sketch = (await outputs(bob.request, doc, tab)).sketches[0]!
    const region = { sketch: sketch.id, ...sketch.regions[0]!, ...(sketch.regionNames?.[0] ? { name: sketch.regionNames[0] } : {}) }
    await edit(bob.request, doc, tab, {
      op: 'add_feature',
      feature: feature('extrude', 'Extrude 1', { regions: [region], faces: [], end: 'blind', depth: 10, depth2: 10, second: false, flip: false, op: 'new' }),
    })
    for (const [n, v] of [['w', '1'], ['h', '2']] as const) {
      await edit(bob.request, doc, tab, { op: 'add_feature', feature: feature('variable', `#${n} = ${v}`, { name: n, expr: v }) })
    }
    const start = await outputs(alice.request, doc, tab)
    expect(start.features.map((f) => f.type)).toEqual(['sketch', 'extrude', 'variable', 'variable'])
    expect(start.features[1]!.error).toBeNull()
    expect(start.parts).toHaveLength(1)
    const extrude = start.features[1]!.id
    const bBefore = seen(await outputs(bob.request, doc, tab))
    expect(bBefore.rollback).toBe(4)

    // A opens it, drags the bar above the last feature and hides the part
    const a = await alice.newPage()
    await openFromHome(a, NAME)
    const rows = a.locator('.panel-row[data-feature]')
    await expect(rows).toHaveCount(4)
    await dragRollbackTo(a, /#h = 2/)
    await expect.poll(async () => (await outputs(alice.request, doc, tab)).rollback).toBe(3)
    await expect.poll(() => visibleParts(a), { timeout: 30_000 }).toBe(1)
    await a.locator(`[data-part-eye="${start.parts[0]!.id}"]`).click()
    await expect.poll(async () => (await outputs(alice.request, doc, tab)).parts[0]!.hidden).toBe(true)
    // the page draws from /display: A's hide is laid over it, so the viewport drops the part and the row shows it hidden
    await expect.poll(() => visibleParts(a), { timeout: 30_000 }).toBe(0)
    await expect(a.locator(`[data-part-row="${start.parts[0]!.id}"]`)).toHaveAttribute('data-hidden', '')
    await a.screenshot({ path: testInfo.outputPath('a-rolled-back-and-hidden.png') })

    // B's view, the API and the page, is whole
    expect(seen(await outputs(bob.request, doc, tab))).toEqual(bBefore)
    const b = await bob.newPage()
    await openFromHome(b, NAME)
    await expect(b.locator('.panel-row[data-feature]')).toHaveCount(4)
    await expect(b.locator(`[data-part-row="${start.parts[0]!.id}"]`)).not.toHaveAttribute('data-hidden', '')
    await expect.poll(() => visibleParts(b), { timeout: 30_000 }).toBe(1)
    const barY = (await b.getByTestId('rollback-bar').boundingBox())!.y
    const lastY = (await b.locator('.panel-row[data-feature]').last().boundingBox())!.y
    expect(barY, "B's bar is below the last feature").toBeGreaterThan(lastY)
    await b.screenshot({ path: testInfo.outputPath('b-whole.png') })

    // A edits the depth, B edits it too, and A taps Undo: the notice names B and the depth stays B's
    await edit(alice.request, doc, tab, { op: 'set_param', feature: extrude, key: 'depth', value: 20 })
    await edit(bob.request, doc, tab, { op: 'set_param', feature: extrude, key: 'depth', value: 30 })
    await a.reload()
    await expect(a.getByTestId('shell')).toBeVisible({ timeout: 30_000 })
    await expect(a.getByTestId('link-status')).toHaveText('Connected', { timeout: 30_000 })
    const undo = a.getByRole('button', { name: 'Undo' })
    await expect(undo).toBeEnabled({ timeout: 30_000 })
    await undo.click()
    const modal = a.getByRole('dialog', { name: /Undo skipped/ })
    await expect(modal).toBeVisible({ timeout: 30_000 })
    await expect(modal).toContainText('depth')
    await expect(modal).toContainText(BOB.split('@')[0]!)
    await a.screenshot({ path: testInfo.outputPath('undo-skipped.png') })
    // the undo changed nothing: A's model (at its bar, which still has the extrude) is B's, built with B's depth
    const [pa, pb] = [(await outputs(alice.request, doc, tab)).parts[0]!, (await outputs(bob.request, doc, tab)).parts[0]!]
    expect(pa.hash).toBe(pb.hash)
    expect(pa.hash).not.toBe(bBefore.parts[0]![1])
  } finally {
    await alice.close()
    await bob.close()
  }
})
