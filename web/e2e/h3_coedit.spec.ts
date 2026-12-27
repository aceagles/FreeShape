import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { expect, test } from '@playwright/test'
import type { Page } from '@playwright/test'
import { asPerson } from './hosted.ts'
import { featureMenu } from './support/features.ts'
import { readViewport, waitForModel } from './support/viewport.ts'

// Slice H3, co-editing, against `serve --hosted` in dev identity mode (scripts/web/e2e-hosted.sh 3): two people open one
// Document and each sees the other's avatar in the "People present" strip. A sets the extrude's depth while B sets the
// fillet's radius, both on the revision they last saw (the HTTP edit route with X-Base-Revision, which is what the dialog's
// Accept sends; driving two dialogs would test the dialog, not co-editing). Both changes stand, and each person's view shows
// both: its model revision moves, and the feature's own dialog, opened from the row menu, reads the new value.
const ALICE = 'alice-h3@example.test'
const BOB = 'bob-h3@example.test'
const NAME = 'Co-edited bracket'
const BRACKET = resolve(import.meta.dirname, '../../examples/documents/bracket/bracket.fshape')

async function openFromHome(page: Page, name: string) {
  await page.goto('/')
  const home = page.getByTestId('home')
  const shell = page.getByTestId('shell')
  await expect(home.or(shell)).toBeVisible({ timeout: 30_000 })
  if (await home.isVisible()) await page.locator('.doc-row', { has: page.locator('.doc-name', { hasText: new RegExp(`^${name}$`) }) }).click()
  await expect(shell).toBeVisible({ timeout: 30_000 })
  await expect(page.getByTestId('link-status')).toHaveText('Connected', { timeout: 30_000 })
}

/** The feature's dialog from its row menu; `read` looks at it, then Cancel closes it (the claim goes with it). */
async function peek(page: Page, feature: string, read: () => Promise<void>) {
  await featureMenu(page, feature, 'Edit')
  await expect(page.getByRole('dialog', { name: feature })).toBeVisible()
  await read()
  await page.locator('.dialog-header').getByRole('button', { name: 'Cancel', exact: true }).click()
  await expect(page.getByRole('dialog')).toHaveCount(0)
}

test('two people edit different features at once, each sees the other and both changes', async ({ browser }, testInfo) => {
  const alice = await asPerson(browser, ALICE)
  const bob = await asPerson(browser, BOB)
  try {
    // A's Document: the Bracket's sketch, extrude and fillet, added through the API, shared with B at edit
    const made = await alice.request.post('/documents', { data: { name: NAME } })
    expect(made.status()).toBe(201)
    const doc = (await made.json()).id as string
    expect((await alice.request.post(`/documents/${doc}/open`, { data: {} })).status()).toBe(200)
    const added = await alice.request.post(`/documents/${doc}/tabs`, { data: { kind: 'studio' } })
    expect(added.status()).toBe(201)
    const tab = (await added.json()).tab.id as string
    const edit = `/documents/${doc}/tabs/${tab}/edit`
    const features = JSON.parse(readFileSync(BRACKET, 'utf8')).features.slice(0, 3)
    for (const feature of features) expect((await alice.request.post(edit, { data: { op: 'add_feature', feature } })).status()).toBe(200)
    const shared = await alice.request.put(`/documents/${doc}/shares`, { data: { grants: [{ kind: 'person', email: BOB, role: 'edit' }] } })
    expect(shared.status()).toBe(200)

    const a = await alice.newPage()
    const b = await bob.newPage()
    await openFromHome(a, NAME)
    await openFromHome(b, NAME)
    await waitForModel(a)
    await waitForModel(b)

    // each sees the other's avatar: two avatars, the person's own first (marked data-self)
    for (const [page, own, other] of [[a, ALICE, BOB], [b, BOB, ALICE]] as const) {
      const strip = page.getByRole('group', { name: 'People present' })
      await expect(strip.getByTestId('presence-avatar')).toHaveCount(2, { timeout: 30_000 })
      await expect(strip.locator('[data-self]')).toHaveAttribute('title', `${own.split('@')[0]} (you)`)
      await expect(strip.locator('[data-testid="presence-avatar"]:not([data-self])')).toHaveAttribute('title', other.split('@')[0]!)
    }
    await a.screenshot({ path: testInfo.outputPath('presence-a.png') })

    // both edit on the revision they last saw
    const revision = async () => ((await (await alice.request.get(`/documents/${doc}/tabs`)).json()).tabs as Array<{ id: string; revision: number }>).find((t) => t.id === tab)!.revision
    const base = await revision()
    const seenA = (await readViewport(a)).revision!
    const seenB = (await readViewport(b)).revision!
    const headers = (client: string) => ({ 'X-Client-Id': client, 'X-Base-Revision': String(base) })
    const [depth, radius] = await Promise.all([
      alice.request.post(edit, { headers: headers('client-alice-h3'), data: { op: 'set_param', feature: 'F2', key: 'depth', value: 25 } }),
      bob.request.post(edit, { headers: headers('client-bob-h3'), data: { op: 'set_param', feature: 'F3', key: 'radius', value: 2.5 } }),
    ])
    expect(depth.status()).toBe(200)
    expect(radius.status()).toBe(200)

    // each view takes both changes in: its model revision moves past both (two Microversions, so two revisions)
    for (const [page, seen] of [[a, seenA], [b, seenB]] as const) {
      await page.waitForFunction((r) => (window.__freeshapeViewport?.revision ?? 0) >= r + 2, seen, { timeout: 30_000 })
    }
    expect(await revision()).toBeGreaterThanOrEqual(base + 2)
    for (const page of [a, b]) {
      await peek(page, 'Extrude 1', async () => {
        await expect(page.getByTestId('pad-field')).toContainText('25')
      })
      await peek(page, 'Fillet 1', async () => {
        await expect(page.getByTestId('pad-field')).toContainText('2.5')
      })
    }
    await b.screenshot({ path: testInfo.outputPath('both-changes-b.png') })
  } finally {
    await alice.close()
    await bob.close()
  }
})
