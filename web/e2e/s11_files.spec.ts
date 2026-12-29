import { readdirSync, readFileSync, rmSync } from 'node:fs'
import { join } from 'node:path'
import { expect, test } from '@playwright/test'
import type { Download, Page } from '@playwright/test'
import { waitForModel } from './support/viewport.ts'
import { closeAll, idOf, listRows, removeDocument } from './support/docs.ts'
import { mockLibrary } from './support/library.ts'
import type { Library } from './support/library.ts'
import { desktopMode } from './support/mode.ts'
import { partRow } from './support/parts.ts'

// Slice S11, gate card I11.12: files from end to end, in both modes. A part is found in a library by search and added to the
// Part Studio; the Part Studio is exported as a download and saved into an export root; the Document is carried as one .fsdoc and
// opened again as a second Document that holds the same parts.
//
// What runs against the real server here: the device-free parts of the flow (the Part Studio's import route fed the library file's
// bytes, the export download, the archive download with its "Save and download?" step, and Open file / Open Document archive, which
// upload the archive). What does not: the e2e server (scripts/web/common.sh) has no --file-root and no --export-root, so
//   - GET /files and GET /files/lib are answered from web/e2e/fixtures/library/ (support/library.ts), and the import by
//     { root, entry } is turned into an upload of the same bytes;
//   - the export root `out` is listed by a mock and the save into it (POST .../export with { root }) is answered by a mock, unless
//     FS_EXPORT_DIR names the folder of a server started with `--export-root out=<folder>`, when the real routes are used and the
//     saved file is read back. The real by-reference import and the real save are proved in scripts/smoke/sw11_files.py.
// The work is done on a copy of the bracket (made from its archive and opened with Open file…), so the Document the other specs
// share is never saved to; the copies are deleted afterwards.
const COPY = 'Files spec copy'
const CARRIED = 'Files spec carried'
const real = process.env.FS_EXPORT_DIR ?? ''
const removeCopies = () => {
  for (const name of [COPY, `${COPY} 2`, CARRIED, `${CARRIED} 2`]) removeDocument(name)
}
test.beforeEach(removeCopies)
test.afterEach(async ({ page }) => {
  await closeAll(page.request)
  removeCopies()
  if (real !== '') for (const f of readdirSync(real)) rmSync(join(real, f), { force: true })
})

const explorer = (page: Page) => page.getByRole('dialog', { name: 'Files' })
const dialog = (page: Page) => page.getByRole('dialog', { name: 'Export' })
const partNames = (page: Page): Promise<string[]> => partRow(page, /./).allTextContents()
const archiveInput = (page: Page) => page.getByTestId('archive-input')

/** The listing of the file roots: the library, and the export root `out` (the real one when FS_EXPORT_DIR is set); saves into `out` are answered here unless real. */
async function mockRoots(page: Page): Promise<{ saves: Array<{ root: string; format: string }> }> {
  const log: { saves: Array<{ root: string; format: string }> } = { saves: [] }
  await page.route('**/files', async (route) => {
    const out = real !== '' ? ((await (await route.fetch()).json()) as { export_roots: unknown[] }).export_roots : [{ name: 'out', max_bytes: 268435456 }]
    await route.fulfill({ json: { roots: [{ name: 'lib', files: 2, max_upload: 67108864 }], export_roots: out } })
  })
  if (real === '') {
    await page.route(/\/tabs\/[^/]+\/export(\?|$)/, (route) => {
      const body = route.request().postDataJSON() as { root?: string; format?: string } | null
      if (route.request().method() !== 'POST' || body === null || body.root === undefined) return route.fallback()
      log.saves.push({ root: body.root, format: body.format ?? '' })
      return route.fulfill({ status: 201, json: { root: body.root, name: 'bracket.stl', bytes: 1234, replaced: false, skipped: [] } })
    })
  }
  return log
}

/** A binary STL: an 80 byte header, a triangle count, and 50 bytes for each triangle, and nothing more. */
function expectBinaryStl(d: Download, path: string | null): void {
  if (path === null) throw new Error(`download ${d.suggestedFilename()} has no file`)
  const file = readFileSync(path)
  expect(file.length).toBeGreaterThan(84)
  const triangles = file.readUInt32LE(80)
  expect(triangles).toBeGreaterThan(0)
  expect(file.length).toBe(84 + 50 * triangles)
}

/** The bytes of a .fsdoc download, checked to be a zip whose first entry is the marker. */
async function archiveOf(d: Download): Promise<Buffer> {
  expect(d.suggestedFilename()).toMatch(/\.fsdoc$/)
  const path = await d.path()
  if (path === null) throw new Error('the download has no file')
  const file = readFileSync(path)
  expect(file.subarray(0, 4).toString('latin1')).toBe('PK\x03\x04')
  expect(file.subarray(30, 30 + file.readUInt16LE(26)).toString('utf8')).toBe('freeshape-archive.json')
  return file
}

/** The home screen, and the bracket's archive from the server taken to open as a copy of it with Open file… (so no edit reaches the shared bracket). */
async function openCopy(page: Page): Promise<void> {
  await closeAll(page.request)
  const res = await page.request.get(`/documents/${await idOf(page.request, 'Bracket')}/archive`)
  expect(res.ok()).toBe(true)
  await page.goto('/')
  await expect(page.getByRole('button', { name: 'Open file…' })).toBeVisible()
  await archiveInput(page).setInputFiles({ name: `${COPY}.fsdoc`, mimeType: 'application/octet-stream', buffer: await res.body() })
  await expect(page.getByTestId('shell')).toBeVisible({ timeout: 30_000 })
  await expect(page.getByTestId('link-status')).toHaveText('Connected', { timeout: 30_000 })
  await waitForModel(page)
}

/** With the explorer's search done (by the caller) the licence shows, the entry is added and the Part Studio has one more part. */
async function addFound(page: Page, library: Library, before: number): Promise<void> {
  const row = explorer(page).getByRole('button', { name: /skate-608/ })
  await expect(row).toContainText('CC-BY-4.0')
  await row.click()
  await expect(explorer(page).getByTestId('ex-detail')).toContainText('Ann Author, Bo Writer')
  await explorer(page).getByRole('button', { name: 'Add to this Part Studio' }).click()
  await expect(explorer(page).getByTestId('ex-status')).toHaveText('Importing skate-608 in the background.')
  expect(library.imports).toHaveLength(1)
  expect(library.imports[0]!.body.root).toBe('lib')
  await explorer(page).getByRole('button', { name: 'Close dialog' }).click()
  await expect(explorer(page)).toHaveCount(0)
  await expect.poll(async () => (await partNames(page)).length, { timeout: 60_000 }).toBe(before + 1)   // I4.7: the import is a job that lands in the background
}

/** After a save into `out`: the note says where it went, nothing was downloaded, and (a real export root) the folder holds the STL. */
async function expectSaved(page: Page, saves: { saves: Array<{ root: string; format: string }> }, downloads: () => number): Promise<void> {
  await expect(page.getByTestId('export-saved').locator('span')).toHaveText(/^Saved .+\.stl to out$/)
  expect(downloads()).toBe(0)
  if (real === '') expect(saves.saves).toEqual([{ root: 'out', format: 'stl' }])
  else {
    const names = readdirSync(real).filter((f) => f.endsWith('.stl'))
    expect(names).toHaveLength(1)
    const file = readFileSync(join(real, names[0]!))
    expect(file.length).toBe(84 + 50 * file.readUInt32LE(80))
  }
}

/** Confirm "Save and download?" (the copy has an unsaved import) and take the download. */
async function confirmDownload(page: Page, download: Promise<Download>): Promise<Buffer> {
  const ask = page.getByRole('dialog', { name: 'Save and download?' })
  await expect(ask).toBeVisible()
  await ask.getByRole('button', { name: 'Save and download' }).click()
  return archiveOf(await download)
}

/** The Documents the server lists called Bracket: the original, the copy opened here, and the carried one. */
const bracketRows = async (page: Page) => (await listRows(page.request)).filter((r) => r.name === 'Bracket')

test.describe('Desktop mode', () => {
  test.use({ ...desktopMode, viewport: { width: 1440, height: 900 } })

  test('find a part in the library, add it, export STL as a download and into a folder, carry the Document as one file', async ({ page }) => {
    test.setTimeout(120_000)                       // I4.7: the import is a job; it lands some seconds after the click
    const library = await mockLibrary(page)
    const roots = await mockRoots(page)
    await openCopy(page)
    await expect.poll(() => partNames(page)).not.toEqual([])
    const before = (await partNames(page)).length

    // Ctrl+Shift+L, search in the box, add the entry
    await page.keyboard.press('Control+Shift+L')
    await expect(explorer(page)).toBeVisible()
    await explorer(page).getByRole('textbox', { name: 'Search' }).fill('skate')
    await expect(explorer(page).getByText('1 match')).toBeVisible()
    await addFound(page, library, before)
    const carried = await partNames(page)

    // Export STL from the Document menu, as a download
    const bar = page.locator('[data-region="top-bar"]')
    await bar.getByRole('button', { name: 'Document', exact: true }).click()
    await page.getByRole('menuitem', { name: 'Export STL…' }).click()
    await expect(dialog(page)).toBeVisible()
    const download = page.waitForEvent('download')
    await dialog(page).getByRole('button', { name: 'Export', exact: true }).click()
    const stl = await download
    expect(stl.suggestedFilename()).toMatch(/\.stl$/)
    expectBinaryStl(stl, await stl.path())
    await expect(dialog(page)).toHaveCount(0)

    // and again, saved into the export root: no download
    let downloads = 0
    page.on('download', () => (downloads += 1))
    await bar.getByRole('button', { name: 'Document', exact: true }).click()
    await page.getByRole('menuitem', { name: 'Export STL…' }).click()
    await expect(dialog(page)).toBeVisible()
    if ((await dialog(page).getByRole('button', { name: /^Destination, Save to out/ }).count()) === 0) {
      await dialog(page).getByRole('button', { name: /^Destination/ }).click()
      await page.getByRole('menuitemcheckbox', { name: 'Save to out' }).click()
    }
    await dialog(page).getByRole('button', { name: 'Save to out', exact: true }).click()
    await expectSaved(page, roots, () => downloads)

    // Save Document archive…, then Open Document archive… with the file: a second Document with the same parts
    await bar.getByRole('button', { name: 'Document', exact: true }).click()
    const archived = page.waitForEvent('download')
    await page.getByRole('menuitem', { name: 'Save Document archive…' }).click()
    const file = await confirmDownload(page, archived)
    await bar.getByRole('button', { name: 'Document', exact: true }).click()
    await expect(page.getByRole('menuitem', { name: 'Open Document archive…' })).toBeEnabled()
    const chooser = page.waitForEvent('filechooser')
    await page.getByRole('menuitem', { name: 'Open Document archive…' }).click()
    await (await chooser).setFiles({ name: `${CARRIED}.fsdoc`, mimeType: 'application/octet-stream', buffer: file })
    await expect.poll(async () => (await bracketRows(page)).length).toBe(3)
    await expect(page.getByTestId('shell')).toBeVisible({ timeout: 30_000 })
    await waitForModel(page)
    await expect.poll(() => partNames(page)).toEqual(carried)
  })
})

test.describe('Tablet mode', () => {
  test("the strip's Import, the top bar's Export and the home screen's row menu: library part, STL, folder, one file", async ({ page }) => {
    test.setTimeout(120_000)                       // I4.7: the import is a job; it lands some seconds after the click
    const library = await mockLibrary(page)
    const roots = await mockRoots(page)
    await openCopy(page)
    await expect.poll(() => partNames(page)).not.toEqual([])
    const before = (await partNames(page)).length

    // the strip's Import: search in a prompt, add the entry
    await page.locator('.tool-strip').getByRole('button', { name: /^Create/ }).tap()
    await page.getByRole('menuitem', { name: /^Import/ }).tap()
    await expect(explorer(page)).toBeVisible()
    await explorer(page).getByRole('button', { name: 'Search', exact: true }).tap()
    const field = page.getByRole('dialog', { name: 'Search' }).getByRole('textbox')
    await field.fill('skate')
    await field.press('Enter')
    await expect(explorer(page).getByText('1 match')).toBeVisible()
    await addFound(page, library, before)
    const carried = await partNames(page)

    // the top bar's Export: STL as a download
    await page.getByRole('button', { name: 'Export', exact: true }).tap()
    await page.getByRole('menuitem', { name: 'Export STEP / STL…' }).tap()
    await expect(dialog(page)).toBeVisible()
    await dialog(page).getByRole('radio', { name: 'STL' }).tap()
    const download = page.waitForEvent('download')
    await dialog(page).getByRole('button', { name: 'Export', exact: true }).tap()
    const stl = await download
    expect(stl.suggestedFilename()).toMatch(/\.stl$/)
    expectBinaryStl(stl, await stl.path())
    await expect(dialog(page)).toHaveCount(0)

    // and saved into the export root
    let downloads = 0
    page.on('download', () => (downloads += 1))
    await page.getByRole('button', { name: 'Export', exact: true }).tap()
    await page.getByRole('menuitem', { name: 'Export STEP / STL…' }).tap()
    await dialog(page).getByRole('radio', { name: 'STL' }).tap()
    await dialog(page).getByRole('radio', { name: 'Save to out' }).tap()
    await dialog(page).getByRole('button', { name: 'Save to out', exact: true }).tap()
    await expectSaved(page, roots, () => downloads)

    // the home screen's row menu on the Document just left (the copy: leaving closed it, so it has no "open" badge, and
    // the original and the carried one are called Bracket too: found by its id), then Open file… with what it gave
    const open = (await listRows(page.request)).filter((r) => r.open)
    expect(open).toHaveLength(1)
    const copyId = open[0]!.id
    await page.getByRole('button', { name: 'Back to Documents' }).tap()
    const leave = page.getByRole('dialog', { name: /^Save changes to / })
    await expect(leave).toBeVisible()
    await leave.getByRole('button', { name: 'Save', exact: true }).tap()
    await expect(page.getByTestId('home')).toBeVisible()
    const row = page.locator('li.doc-item', { has: page.locator(`[id="doc-name-${copyId}"]`) })
    await expect(row).toHaveCount(1)
    await row.getByRole('button', { name: 'Document menu' }).tap()
    const archived = page.waitForEvent('download')
    await page.getByRole('menuitem', { name: 'Download (.fsdoc)' }).tap()
    const file = await archiveOf(await archived)           // saved on the way out: nothing left to ask
    await archiveInput(page).setInputFiles({ name: `${CARRIED}.fsdoc`, mimeType: 'application/octet-stream', buffer: file })
    await expect(page.getByTestId('shell')).toBeVisible({ timeout: 30_000 })
    await waitForModel(page)
    await expect.poll(() => partNames(page)).toEqual(carried)
    expect(await bracketRows(page)).toHaveLength(3)
  })
})
