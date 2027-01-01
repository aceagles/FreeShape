import { expect, test } from '@playwright/test'
import type { APIRequestContext, Page } from '@playwright/test'
import { decodeOutputs, isStudio } from '../src/wire/index.ts'
import type { StudioOutputs } from '../src/wire/index.ts'
import { asPerson } from './hosted.ts'

// Slice V2, Workspaces, against `serve --hosted` in dev identity mode (scripts/web/e2e-hosted.sh v2): A branches alt from
// a Version in the picker, edits it, goes back to an unchanged main, loads alt by its URL, then renames and deletes
// another Workspace and branches one from the Versions panel. No request of any page may fail. Whole-screen shots go to
// test-results/hosted/<spec folder>/.
const ALICE = 'alice-v2@example.test'
const NAME = 'Branching bracket'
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

const path = (doc: string, tab: string, tail: string, workspace = 'main') => `/documents/${doc}/tabs/${tab}/${tail}${workspace === 'main' ? '' : `?workspace=${workspace}`}`

async function outputs(request: APIRequestContext, doc: string, tab: string, workspace = 'main'): Promise<StudioOutputs> {
  const r = await request.get(path(doc, tab, 'outputs', workspace))
  expect(r.status()).toBe(200)
  const body = await r.body()
  const out = decodeOutputs(body.buffer.slice(body.byteOffset, body.byteOffset + body.byteLength) as ArrayBuffer)
  if (!isStudio(out)) throw new Error('not a Part Studio')
  return out
}

/** The (id, hash) of every part of a Workspace. */
const parts = async (request: APIRequestContext, doc: string, tab: string, workspace = 'main') => (await outputs(request, doc, tab, workspace)).parts.map((p) => [p.id, p.hash])

async function edit(request: APIRequestContext, doc: string, tab: string, op: object, workspace = 'main'): Promise<void> {
  const r = await request.post(path(doc, tab, 'edit', workspace), { data: op })
  expect(r.status(), await r.text()).toBe(200)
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

const address = (page: Page) => {
  const q = new URL(page.url()).searchParams
  return { doc: q.get('doc'), w: q.get('w') }
}
const visibleParts = (page: Page) => page.evaluate(() => window.__freeshapeViewport?.visibleParts ?? -1)
const workspaceButton = (page: Page, name: string) => page.getByRole('button', { name: `Workspace ${name}`, exact: true })
const features = (page: Page) => page.locator('.panel-row[data-feature]')

/** The shell of an open Document, on the Workspace `name`, connected and with its model drawn. */
async function onWorkspace(page: Page, name: string, count: number) {
  await expect(page.getByTestId('shell')).toBeVisible({ timeout: 30_000 })
  await expect(workspaceButton(page, name)).toBeVisible({ timeout: 30_000 })
  await expect(page.getByTestId('link-status')).toHaveText('Connected', { timeout: 30_000 })
  await expect(features(page)).toHaveCount(count, { timeout: 30_000 })
  await expect.poll(() => visibleParts(page), { timeout: 30_000 }).toBe(1)
}

/** Open the picker from the top bar; `current` is the Workspace on screen. */
async function picker(page: Page, current: string) {
  await workspaceButton(page, current).click()
  const dialog = page.getByRole('dialog', { name: 'Workspaces' })
  await expect(dialog.getByTestId('workspace-row').first()).toBeVisible({ timeout: 30_000 })
  const row = (name: string) => dialog.getByTestId('workspace-row').filter({ has: page.locator('.versions-name', { hasText: new RegExp(`^${name}$`) }) })
  return { dialog, row }
}

/** Fill the New Workspace dialog and wait for it to go; `from` is the option's label, absent for the preset one. */
async function makeWorkspace(page: Page, name: string, from?: string) {
  const form = page.getByRole('dialog', { name: 'New Workspace' })
  await form.getByLabel('Name').fill(name)
  if (from !== undefined) await form.getByLabel('From').selectOption({ label: from })
  await form.getByRole('button', { name: 'Create' }).click()
  await expect(form).toBeHidden({ timeout: 30_000 })
}

test('branch a Workspace from a Version, edit it, leave main unchanged, and manage the others', async ({ browser }, testInfo) => {
  test.setTimeout(240_000)
  const alice = await asPerson(browser, ALICE)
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
    expect((await alice.request.post(`/documents/${doc}/versions`, { data: { name: 'v1' } })).status()).toBe(201)
    const extrude = (await outputs(alice.request, doc, tab)).features.find((f) => f.name === 'Extrude 1')!.id
    // main moves past v1, so a branch from v1 is told apart from one of main as it is
    await edit(alice.request, doc, tab, { op: 'set_param', feature: extrude, key: 'depth', value: 15 })
    const onMain = await parts(alice.request, doc, tab)
    expect(onMain).not.toEqual(atV1)

    const a = await alice.newPage()
    const failed = watch(a)
    // the one open Document resumes by itself; with more than one, its row is tapped
    await a.goto('/')
    const home = a.getByTestId('home')
    await expect(home.or(a.getByTestId('shell'))).toBeVisible({ timeout: 30_000 })
    if (await home.isVisible()) await a.locator('.doc-row', { has: a.locator('.doc-name', { hasText: new RegExp(`^${NAME}$`) }) }).click()
    await onWorkspace(a, 'main', 2)
    expect(address(a)).toEqual({ doc, w: null })

    // branch alt from v1 in the picker: it opens, and holds v1
    let pick = await picker(a, 'main')
    await expect(pick.row('main').getByRole('button', { name: /^(Rename|Delete) / })).toHaveCount(0)
    await pick.dialog.getByRole('button', { name: 'New Workspace' }).click()
    await makeWorkspace(a, 'alt', 'Version v1')
    await onWorkspace(a, 'alt', 2)
    expect(address(a)).toEqual({ doc, w: 'alt' })
    await expect.poll(() => parts(alice.request, doc, tab, 'alt')).toEqual(atV1)

    // edit in alt; the page follows
    await edit(alice.request, doc, tab, { op: 'add_feature', feature: feature('sketch', 'Only in alt', { plane: TOP, sketch: RECTANGLE }) }, 'alt')
    await edit(alice.request, doc, tab, { op: 'set_param', feature: extrude, key: 'depth', value: 30 }, 'alt')
    await expect(features(a)).toHaveCount(3, { timeout: 30_000 })
    await expect(features(a).filter({ hasText: 'Only in alt' })).toBeVisible()
    await a.screenshot({ path: testInfo.outputPath('alt-edited.png') })

    // back to main through the picker: unchanged
    pick = await picker(a, 'alt')
    await expect(pick.row('alt')).toContainText(`by ${ALICE.split('@')[0]}`)
    await a.screenshot({ path: testInfo.outputPath('picker.png') })
    await pick.row('main').locator('.versions-open').click()
    await onWorkspace(a, 'main', 2)
    expect(address(a)).toEqual({ doc, w: null })
    await expect(features(a).filter({ hasText: 'Only in alt' })).toHaveCount(0)
    expect(await parts(alice.request, doc, tab)).toEqual(onMain)

    // the URL with w=alt, in a page of its own, opens alt
    const b = await alice.newPage()
    const bFailed = watch(b)
    await b.goto(`/?doc=${doc}&w=alt`)
    await onWorkspace(b, 'alt', 3)
    await expect(features(b).filter({ hasText: 'Only in alt' })).toBeVisible()
    await expect(b.getByRole('toolbar', { name: 'Tools' }).getByRole('button', { name: 'Create' })).toBeEnabled({ timeout: 30_000 })
    await b.screenshot({ path: testInfo.outputPath('url-alt.png') })
    await b.reload()
    await onWorkspace(b, 'alt', 3)
    expect(bFailed).toEqual([])
    await b.close()

    // another Workspace from the current state of main: made, left, renamed, deleted
    pick = await picker(a, 'main')
    await pick.dialog.getByRole('button', { name: 'New Workspace' }).click()
    await makeWorkspace(a, 'scratch')
    await onWorkspace(a, 'scratch', 2)
    await expect.poll(() => parts(alice.request, doc, tab, 'scratch')).toEqual(onMain)
    pick = await picker(a, 'scratch')
    await expect(pick.row('scratch').getByRole('button', { name: 'Delete scratch' })).toBeDisabled()
    await pick.row('main').locator('.versions-open').click()
    await onWorkspace(a, 'main', 2)
    pick = await picker(a, 'main')
    await pick.row('scratch').getByRole('button', { name: 'Rename scratch' }).click()
    const rename = a.getByRole('dialog', { name: 'Rename "scratch"' })
    await rename.getByLabel('Name').fill('spare')
    await rename.getByRole('button', { name: 'Rename' }).click()
    await expect(pick.row('spare')).toBeVisible({ timeout: 30_000 })
    await expect(pick.row('scratch')).toHaveCount(0)
    await pick.row('spare').getByRole('button', { name: 'Delete spare' }).click()
    await a.getByRole('dialog', { name: 'Delete "spare"?' }).getByRole('button', { name: 'Delete' }).click()
    await expect(pick.row('spare')).toHaveCount(0, { timeout: 30_000 })
    await expect(pick.dialog.getByRole('alert')).toHaveCount(0)
    await expect(pick.dialog.getByTestId('workspace-row')).toHaveCount(2)
    await pick.dialog.getByRole('button', { name: 'Close' }).click()

    // Branch from here, on the Version's row in the Versions panel
    await a.getByRole('button', { name: 'Versions', exact: true }).click()
    const panel = a.getByRole('complementary', { name: 'Versions and history' })
    await panel.getByRole('button', { name: /^Branch from here: Version "v1"/ }).click()
    await makeWorkspace(a, 'from-panel')
    await onWorkspace(a, 'from-panel', 2)
    expect(address(a)).toEqual({ doc, w: 'from-panel' })
    await expect.poll(() => parts(alice.request, doc, tab, 'from-panel')).toEqual(atV1)
    await a.screenshot({ path: testInfo.outputPath('from-panel.png') })
    // main was closed when the page left it (nobody else is on it): open it again to read it
    expect((await alice.request.post(`/documents/${doc}/open`, { data: {} })).status()).toBe(200)
    expect(await parts(alice.request, doc, tab)).toEqual(onMain)
    expect(failed).toEqual([])
  } finally {
    await alice.close()
  }
})
