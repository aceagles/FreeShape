import { expect, test } from '@playwright/test'
import type { Page } from '@playwright/test'
import { asPerson } from './hosted.ts'
import { dragSteps, sendPointer } from './support/pointer.ts'
import { openSketchFeature, readSketch, screenOf, settledSketch, uvAt } from './support/sketch.ts'

// Slice H4, Feature claims, against `serve --hosted` in dev identity mode (scripts/web/e2e-hosted.sh 4): A holds a sketch and
// drags a corner; B opens the same sketch, is refused and gets the watch view, which follows A's drag; B requests it, A does
// not answer, and Take over opens 20 s later (real time); B takes it over and its sketch is A's, as A left it. The
// claim-lost banner tells A. Whole-screen shots of both go to test-results/hosted/<spec folder>/.
const ALICE = 'alice-h4@example.test'
const BOB = 'bob-h4@example.test'
const NAME = 'Claimed bracket'
const SKETCH = 'Claim me'
const TAKE_AFTER_MS = 20_000

/** A rectangle with no constraints: every corner is free to drag. */
const CORNERS: Record<string, [number, number]> = { p1: [-20, -10], p2: [20, -10], p3: [20, 10], p4: [-20, 10] }
const LINES = [['p1', 'p2'], ['p2', 'p3'], ['p3', 'p4'], ['p4', 'p1']]
const rectangle = () => ({
  op: 'add_feature',
  feature: {
    type: 'sketch',
    name: SKETCH,
    suppressed: false,
    params: {
      plane: { kind: 'std', name: 'Top' },
      sketch: {
        points: { origin: [0, 0], ...CORNERS },
        entities: Object.fromEntries(LINES.map(([a, b], i) => [`l${i + 1}`, { type: 'line', p1: a, p2: b, construction: false }])),
        constraints: [],
      },
    },
  },
})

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

/** The watch view's drawing, as the geometry it shows: every entity's path, in order. */
const watched = (page: Page) => page.getByTestId('watch-drawing').locator('path[data-entity]').evaluateAll((ps) => ps.map((p) => p.getAttribute('d')).join('|'))

test('B watches A drag a sketch, requests it, and takes it over after 20 s', async ({ browser }, testInfo) => {
  test.setTimeout(180_000)
  const alice = await asPerson(browser, ALICE)
  const bob = await asPerson(browser, BOB)
  try {
    // A's Document with a Part Studio and one sketch, shared with B at edit
    const made = await alice.request.post('/documents', { data: { name: NAME } })
    expect(made.status()).toBe(201)
    const doc = (await made.json()).id as string
    expect((await alice.request.post(`/documents/${doc}/open`, { data: {} })).status()).toBe(200)
    const tab = (await (await alice.request.post(`/documents/${doc}/tabs`, { data: { kind: 'studio' } })).json()).tab.id as string
    expect((await alice.request.post(`/documents/${doc}/tabs/${tab}/edit`, { data: rectangle() })).status()).toBe(200)
    expect((await bob.request.get('/me')).status()).toBe(200) // B exists as a person once it has made a request
    const shared = await alice.request.put(`/documents/${doc}/shares`, { data: { grants: [{ kind: 'person', email: BOB, role: 'edit' }] } })
    expect(shared.status()).toBe(200)

    // A opens the sketch, so A holds it
    const a = await alice.newPage()
    await openFromHome(a, NAME)
    await openSketchFeature(a, SKETCH)
    await settledSketch(a)
    const aStart = await screenOf(a, 'point', 'p2')

    // B opens the same sketch: refused, and the watch view takes the place of the sketch
    const b = await bob.newPage()
    await openFromHome(b, NAME)
    await openSketchFeature(b, SKETCH).catch(() => undefined) // the sketch strip never shows for B: the open is refused
    const view = b.getByTestId('watch-view')
    await expect(view).toBeVisible({ timeout: 20_000 })
    await expect(view).toContainText('is editing')
    await expect(b.locator('[data-strip="sketch"]')).toHaveCount(0)
    // the holder's badge shows on the feature's row
    await expect(b.locator('.panel-row[data-feature]', { hasText: SKETCH }).getByTestId('claim-badge')).toBeVisible()
    // the server sends a watcher what the holder does from then on, so nothing is drawn until A's first move
    await expect(view).toContainText('Waiting for')
    await b.screenshot({ path: testInfo.outputPath('b-watching.png') })

    // A's first step is a short drag. The watch view draws a drag move only over a sketch it already has, and it gets one
    // from A's first finished step (sketch.changed), so the drag measured below is A's second.
    const slow = async (from: { x: number; y: number }, to: { x: number; y: number }, id: number) => {
      for (const s of dragSteps('mouse', id, from, to, { moves: 30, button: 0 })) {
        await sendPointer(a, [s])
        await a.waitForTimeout(70)
      }
    }
    const first = { x: aStart.x + 25, y: aStart.y }
    await slow(aStart, first, 6)
    await expect(b.getByTestId('watch-drawing')).toBeVisible({ timeout: 10_000 })
    const drawn0 = await watched(b)

    // A drags the corner on slowly with the mouse; B's view must change while it lasts, and show the new corner at the end
    const from = await screenOf(a, 'point', 'p2')
    const to = { x: from.x + 45, y: from.y - 50 }
    const seen = new Set<string>([drawn0])
    let watching = true
    const polling = (async () => {
      while (watching) {
        if ((await b.getByTestId('watch-drawing').count()) > 0) seen.add(await watched(b))
        await b.waitForTimeout(40)
      }
    })()
    await slow(from, to, 7)
    watching = false
    await polling
    const aEnd = await screenOf(a, 'point', 'p2')
    expect(Math.hypot(aEnd.x - from.x, aEnd.y - from.y)).toBeGreaterThan(40) // the drag moved the corner
    await b.waitForTimeout(500)
    const last = await watched(b)
    expect(seen.size).toBeGreaterThanOrEqual(4) // distinct drawings during the drag: B's view followed it step by step
    expect([...seen].pop()).toBe(last)
    await b.screenshot({ path: testInfo.outputPath('b-watched.png') })
    const aUv = (await uvAt(a, aEnd.x, aEnd.y))!
    await a.screenshot({ path: testInfo.outputPath('a-dragged.png') })

    // B requests it: A is asked, and Take over stays off until 20 s have passed
    const request = view.getByRole('button', { name: 'Request', exact: true })
    const take = view.getByRole('button', { name: 'Take over', exact: true })
    await expect(take).toBeDisabled()
    const askedAt = Date.now()
    await request.click()
    await expect(a.getByTestId('claim-prompt')).toBeVisible({ timeout: 10_000 })
    await expect(a.getByTestId('claim-prompt')).toContainText('would like to edit')
    await expect(request).toBeDisabled()
    await expect(take).toBeDisabled()
    await b.screenshot({ path: testInfo.outputPath('b-asked.png') })
    await b.waitForTimeout(5_000)
    await expect(take).toBeDisabled()
    await expect(take).toBeEnabled({ timeout: TAKE_AFTER_MS + 10_000 })
    expect(Date.now() - askedAt).toBeGreaterThanOrEqual(TAKE_AFTER_MS - 1_000)

    // B takes it over: A is told its sketch was saved, B's sketch opens with A's corner where A left it
    await take.click()
    await expect(a.getByTestId('claim-lost')).toBeVisible({ timeout: 20_000 })
    await expect(a.getByTestId('claim-lost')).toContainText('took over')
    await expect(a.getByTestId('claim-lost')).toContainText('Your sketch was saved')
    await a.screenshot({ path: testInfo.outputPath('a-lost.png') })
    await expect(b.locator('[data-strip="sketch"]')).toBeVisible({ timeout: 20_000 })
    await expect(b.getByTestId('watch-view')).toHaveCount(0)
    await b.waitForFunction(() => (window.__freeshapeViewport?.sketch?.paints ?? 0) > 0)
    await settledSketch(b)
    const bAt = await screenOf(b, 'point', 'p2')
    const bUv = (await uvAt(b, bAt.x, bAt.y))!
    expect(Math.hypot(bUv[0] - aUv[0], bUv[1] - aUv[1])).toBeLessThan(0.5) // mm
    expect(Math.abs(bUv[0] - CORNERS.p2![0])).toBeGreaterThan(1) // and it is not the corner as it was stored
    expect((await readSketch(b)).name).toBe(SKETCH)
    await b.screenshot({ path: testInfo.outputPath('b-took-over.png') })
    // A's sketch is closed: its page has no sketch strip
    await expect(a.locator('[data-strip="sketch"]')).toHaveCount(0)
  } finally {
    await alice.close()
    await bob.close()
  }
})
