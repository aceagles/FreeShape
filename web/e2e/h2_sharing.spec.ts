import { expect, test } from '@playwright/test'
import type { Page } from '@playwright/test'
import { asPerson } from './hosted.ts'

// Slice H2, identity and sharing, against `serve --hosted` in dev identity mode (scripts/web/e2e-hosted.sh 2): A makes a
// Document and shares it with B at view; B sees the banner and no enabled edit tool; A changes the share to edit and B's
// tools enable. Whole-screen shots of the Share dialog and the banner go to test-results/hosted/<spec folder>/.
//
// A role change reaches an open Document only when it is reopened (the known I2.5 limit: the role comes in the open reply),
// so after A changes B to edit this spec loads B's page again and opens the Document before it checks B's tools.
const ALICE = 'alice-h2@example.test'
const BOB = 'bob-h2@example.test'
const NAME = 'Shared bracket'

/** From the home screen: tap the Document's row and wait for the shell. */
async function openFromHome(page: Page, name: string) {
  await page.goto('/')
  // after a reload the app may reopen the Document it had open; the home screen then never shows
  const home = page.getByTestId('home')
  const shell = page.getByTestId('shell')
  await expect(home.or(shell)).toBeVisible({ timeout: 30_000 })
  if (await home.isVisible()) await page.locator('.doc-row', { has: page.locator('.doc-name', { hasText: new RegExp(`^${name}$`) }) }).click()
  await expect(shell).toBeVisible({ timeout: 30_000 })
  await expect(page.getByTestId('link-status')).toHaveText('Connected', { timeout: 30_000 })
}

/** The edit tools of the open Document: every tool button of the toolbar except the ones that only look. */
const LOOK_ONLY = ['undo', 'redo', 'fit', 'iso', 'export', 'import']
async function editTools(page: Page) {
  const buttons = await page.locator('[role="toolbar"][aria-label="Tools"] button[data-tool], [role="toolbar"][aria-label="Tools"] button[data-group]').all()
  const tools = []
  for (const b of buttons) {
    const tool = (await b.getAttribute('data-tool')) ?? (await b.getAttribute('data-group')) ?? ''
    if (!LOOK_ONLY.includes(tool)) tools.push({ tool, disabled: await b.isDisabled() })
  }
  return tools
}

test('A shares with B at view, B cannot edit; A changes it to edit, B can', async ({ browser }, testInfo) => {
  const alice = await asPerson(browser, ALICE)
  const bob = await asPerson(browser, BOB)
  try {
    // A's Document, made through the API: a Document with a Part Studio
    const made = await alice.request.post('/documents', { data: { name: NAME } })
    expect(made.status()).toBe(201)
    const doc = (await made.json()).id as string
    expect((await alice.request.post(`/documents/${doc}/open`, { data: {} })).status()).toBe(200)
    // The tab stays in the open session: a hosted tab-list change is not stored as a Microversion yet, so closing the
    // Document would lose it. Nobody closes it here, and B's page only reloads, which does not close it.
    expect((await alice.request.post(`/documents/${doc}/tabs`, { data: { kind: 'studio' } })).status()).toBe(201)

    // B sees nothing until it is shared
    const before = await (await bob.request.get('/documents')).json()
    expect(before.documents.map((d: { id: string }) => d.id)).not.toContain(doc)

    // A shares it with B at view
    const a = await alice.newPage()
    await openFromHome(a, NAME) // the Document is open on the server, so the page may go straight into it
    await a.getByRole('button', { name: 'Share' }).click()
    const dialog = a.getByRole('dialog')
    await expect(dialog).toBeVisible()
    await dialog.getByRole('textbox', { name: 'Email' }).fill(BOB)
    await dialog.getByRole('combobox', { name: 'Access to give' }).selectOption('view')
    await dialog.getByRole('button', { name: 'Add' }).click()
    await expect(dialog.getByTestId('share-grant')).toHaveCount(1)
    await expect(dialog.getByLabel(`Access for ${BOB.split('@')[0]}`)).toHaveValue('view')
    await a.screenshot({ path: testInfo.outputPath('share-dialog.png') })
    // the owner's top bar must still show the tab and the add-tab button whole beside Share and the person chip
    const clipped = await a.evaluate(() => {
      const t = document.querySelector('.top-bar-tabs')!
      return t.scrollWidth - t.clientWidth
    })
    expect(clipped).toBeLessThanOrEqual(2) // px of the tab strip that scrolls out of sight; the tab and + are whole

    // B opens it: the banner, and no enabled edit tool
    const b = await bob.newPage()
    await openFromHome(b, NAME)
    await expect(b.getByTestId('view-only-banner')).toBeVisible()
    await expect(b.getByTestId('view-only-banner')).toContainText('You can only view this Document')
    const viewTools = await editTools(b)
    expect(viewTools.length).toBeGreaterThan(3)
    expect(viewTools.filter((t) => !t.disabled)).toEqual([])
    await b.screenshot({ path: testInfo.outputPath('view-only-banner.png') })

    // A changes B to edit
    await dialog.getByLabel(`Access for ${BOB.split('@')[0]}`).selectOption('edit')
    await expect(dialog.getByLabel(`Access for ${BOB.split('@')[0]}`)).toHaveValue('edit')
    await dialog.getByRole('button', { name: 'Done' }).click()
    await expect(dialog).toHaveCount(0)

    // B reopens the Document (the role comes with the open reply): no banner, and the tools are on
    await openFromHome(b, NAME)
    await expect(b.getByTestId('view-only-banner')).toHaveCount(0)
    await expect.poll(async () => (await editTools(b)).filter((t) => !t.disabled).length).toBeGreaterThan(3)
    expect(await b.locator('[data-tool="sketch"]').isDisabled()).toBe(false)
  } finally {
    await alice.close()
    await bob.close()
  }
})
