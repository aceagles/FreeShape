import type { APIRequestContext, Page } from '@playwright/test'
import { expect, test } from '@playwright/test'
import { decodeOutputs, isStudio } from '../src/wire/index.ts'
import { openApp } from './support/app.ts'
import { closeAll, idOf } from './support/docs.ts'
import { featureMenu } from './support/features.ts'
import { readViewport } from './support/viewport.ts'

// FS-78: a new Part Studio made after a feature dialog was accepted drew the first Part Studio's part, while its own
// panel said Parts (0). After Accept the shell keeps the dialog's last preview until the revision the accept made
// arrives; it compared that revision with the tab on screen whichever tab that was, and a new Part Studio starts at 0.
// Here, in the real client against `freeshape serve`: the Bracket's Slot cut is set to Add and accepted, then a Part
// Studio is added, straight from the Bracket's tab and by way of a new Assembly. The new tab draws no part, and the
// server's outputs for it have none either.

test.afterEach(async ({ page }) => closeAll(page.request))

const SLOT = 'Slot cut'
type Tab = { id: string; kind: string; revision: number }
const tabsOf = async (request: APIRequestContext): Promise<Tab[]> => (await (await request.get(`/documents/${await idOf(request, 'Bracket')}/tabs`)).json()).tabs as Tab[]

/** The parts and features the server's outputs carry for a tab of the Bracket. */
async function onServer(request: APIRequestContext, tab: string): Promise<{ parts: number; features: number }> {
  const res = await request.get(`/documents/${await idOf(request, 'Bracket')}/tabs/${tab}/outputs`)
  expect(res.status()).toBe(200)
  const body = await res.body()
  const out = decodeOutputs(body.buffer.slice(body.byteOffset, body.byteOffset + body.byteLength) as ArrayBuffer)
  if (!isStudio(out)) throw new Error(`${tab} is not a Part Studio`)
  return { parts: out.parts.length, features: out.features.length }
}

/** Edit the Slot cut to Add and accept it: the accepted revision is drawn and no preview is left on screen. */
async function acceptAnEdit(page: Page): Promise<void> {
  const rev = (await tabsOf(page.request))[0]!.revision
  await featureMenu(page, SLOT, 'Edit')
  const dialog = page.getByRole('dialog', { name: SLOT })
  await expect(dialog).toBeVisible()
  const before = (await readViewport(page)).preview ?? 0
  await dialog.getByRole('radio', { name: 'Add', exact: true }).click()
  await page.waitForFunction((n) => (window.__freeshapeViewport?.preview ?? 0) > n, before)
  await page.locator('.dialog-header').getByRole('button', { name: 'Accept', exact: true }).click()
  await expect(page.getByRole('dialog')).toHaveCount(0)
  await page.waitForFunction((r) => (window.__freeshapeViewport?.revision ?? 0) > r && window.__freeshapeViewport?.preview === null, rev)
}

async function addTab(page: Page, kind: 'Part Studio' | 'Assembly'): Promise<void> {
  const count = await page.locator('.tab-button').count()
  await page.getByRole('button', { name: 'Add tab' }).click()
  await page.getByRole('menuitem', { name: kind, exact: true }).click()
  await expect(page.locator('.tab-button')).toHaveCount(count + 1)
}

/** The Part Studio just added is on screen and empty: in the view, in the panel and on the server. */
async function newStudioIsEmpty(page: Page): Promise<void> {
  await expect(page.locator('.tab-button').last()).toHaveAttribute('aria-current', 'page')
  await expect(page.getByText('Parts (0)')).toBeVisible()
  await expect.poll(async () => (await readViewport(page)).planes).toBeGreaterThanOrEqual(3)
  const view = await readViewport(page)
  console.log(`new Part Studio: parts ${view.parts} faces ${view.faces} preview ${view.preview} revision ${view.revision}`)
  expect([view.parts, view.faces, view.preview, view.tintedFeature, view.emptyKind]).toEqual([0, 0, null, null, null])
  const made = (await tabsOf(page.request)).at(-1)!
  expect(made.kind).toBe('studio')
  expect(await onServer(page.request, made.id)).toEqual({ parts: 0, features: 0 })
  // the first Part Studio still has its part, there and here
  expect((await onServer(page.request, 'T1')).parts).toBe(1)
  await page.locator('.tab-button').first().click()
  await expect.poll(async () => (await readViewport(page)).parts).toBe(1)
  // until its outputs are back the first tab may draw its own held preview (the model that was accepted); then the outputs
  await expect.poll(async () => (await readViewport(page)).preview).toBeNull()
}

test('a Part Studio added from a Part Studio after an accepted edit draws no part of it', async ({ page }) => {
  await openApp(page)
  await acceptAnEdit(page)
  await addTab(page, 'Part Studio')
  await newStudioIsEmpty(page)
})

test('a Part Studio added from a new Assembly after an accepted edit draws no part of the first Part Studio', async ({ page }) => {
  await openApp(page)
  await acceptAnEdit(page)
  await addTab(page, 'Assembly')
  await expect(page.getByTestId('assembly-panel')).toBeVisible()
  await addTab(page, 'Part Studio')
  await newStudioIsEmpty(page)
})
