import { expect, test } from '@playwright/test'
import { readdirSync, readFileSync } from 'node:fs'
import { join } from 'node:path'
import { openApp } from './support/app.ts'
import { emptyDocument } from './support/canvas.ts'
import { closeAll, removeDocument } from './support/docs.ts'

// Browser Parity P1, card I1.2: the add-tab menu makes a Variable Studio and a Drawing. The Variable Studio draws an
// empty read-only table, not the "not drawn here yet" line; a Drawing still says "Drawings are not drawn here yet."
// (until I4.2). Tablet mode, 1024 x 768, touch: the add-tab menu is the Popover of the top bar's tab strip.

test.afterEach(async ({ page }) => closeAll(page.request))

/** I1.10: the add (+) button is whole (inside the top bar, not scrolled out of it) and at least 44 x 44. */
async function expectAddWhole(page: import('@playwright/test').Page): Promise<void> {
  const add = page.getByRole('button', { name: 'Add tab' })
  const box = (await add.boundingBox())!
  const bar = (await page.locator('.top-bar').boundingBox())!
  expect(box.width).toBeGreaterThanOrEqual(44)
  expect(box.height).toBeGreaterThanOrEqual(44)
  expect(box.x).toBeGreaterThanOrEqual(bar.x)
  expect(box.x + box.width).toBeLessThanOrEqual(bar.x + bar.width + 0.5)
}

test('a Variable Studio is added from the tab menu and shows an empty table; a Drawing says it is not drawn yet', async ({ page }) => {
  await openApp(page)
  const tabs = page.locator('.tab-button')
  const before = await tabs.count()

  await page.getByRole('button', { name: 'Add tab' }).click()
  await page.getByRole('menuitem', { name: 'Variable Studio' }).click()
  await expect(tabs).toHaveCount(before + 1)
  await expect(tabs.last()).toHaveAttribute('aria-current', 'page')
  await expectAddWhole(page)
  await expect(page.getByTestId('variables-table')).toBeVisible()
  await expect(page.getByRole('columnheader')).toHaveText(['Name', 'Expression', 'Value', 'Error', 'Row actions'])
  await expect(page.getByTestId('variables-row')).toHaveCount(0)
  await expect(page.getByText('Variable Studios are not drawn here yet.')).toHaveCount(0)

  await page.getByRole('button', { name: 'Add tab' }).click()
  await page.getByRole('menuitem', { name: 'Drawing' }).click()
  // I4.1: a Drawing asks what to draw first
  await page.getByRole('dialog', { name: 'New drawing' }).getByRole('button', { name: 'Create', exact: true }).click()
  await expect(tabs).toHaveCount(before + 2)
  await expect(tabs.last()).toHaveAttribute('aria-current', 'page')
  await expectAddWhole(page)
  await expect(page.getByTestId('viewport-empty')).toHaveText('Drawings are not drawn here yet.')
  await expect(page.getByTestId('variables-table')).toHaveCount(0)
})

// Card I1.3: the table is editable. A text field for the name (never under the pen path in the view), the pad for an
// expression, a confirm before a delete. Its own Document, so it depends on no example Document or other spec.

const NAME = 'Studio edit spec'

/** The rows of the first Variable Studio tab in the saved folder of Document `name` (found by the name in its document.json). */
function savedVariableRows(name: string): unknown {
  const root = process.env.FS_DOCS_ROOT ?? ''
  for (const entry of readdirSync(root, { withFileTypes: true })) {
    if (!entry.isDirectory()) continue
    const folder = join(root, entry.name)
    let manifest: { name?: string; tabs?: { kind: string; file: string }[] }
    try {
      manifest = JSON.parse(readFileSync(join(folder, 'document.json'), 'utf8'))
    } catch {
      continue
    }
    if (manifest.name !== name) continue
    const tab = manifest.tabs?.find((t) => t.kind === 'variables')
    if (tab) return (JSON.parse(readFileSync(join(folder, tab.file), 'utf8')) as { rows?: unknown }).rows
  }
  return undefined
}

async function typeOnPad(page: import('@playwright/test').Page, row: number, text: string): Promise<void> {
  await page.getByRole('button', { name: `Expression of row ${row}` }).click()
  await expect(page.getByTestId('variables-pad')).toBeVisible()
  await page.keyboard.type(text)
  await page.keyboard.press('Enter')
  await expect(page.getByTestId('variables-pad')).toHaveCount(0)
}

async function rename(page: import('@playwright/test').Page, row: number, name: string): Promise<void> {
  const field = page.getByRole('textbox', { name: `Name of row ${row}` })
  await field.fill(name)
  await field.press('Enter')
}

test('rows are added, renamed, evaluated, shown with their error, deleted and saved', async ({ page }) => {
  try {
    await emptyDocument(page, NAME)
    await openApp(page, { document: NAME, model: false })
    await page.getByRole('button', { name: 'Add tab' }).click()
    await page.getByRole('menuitem', { name: 'Variable Studio' }).click()
    const rows = page.getByTestId('variables-row')
    await expect(rows).toHaveCount(0)
    await expect(page.getByRole('toolbar', { name: 'Variable Studio' })).toHaveAttribute('title', /cannot be undone/)

    await page.getByRole('button', { name: 'Add row', exact: true }).click()
    await expect(rows).toHaveCount(1)
    await rename(page, 1, 'a')
    await typeOnPad(page, 1, '10')
    await expect(rows.nth(0).getByTestId('variables-value')).toHaveText('10')

    await page.getByRole('button', { name: 'Add row after row 1' }).click()
    await expect(rows).toHaveCount(2)
    await rename(page, 2, 'b')
    await typeOnPad(page, 2, '#a * 2')
    await expect(rows.nth(1).getByTestId('variables-value')).toHaveText('20')

    await typeOnPad(page, 1, '15')
    await expect(rows.nth(0).getByTestId('variables-value')).toHaveText('15')
    await expect(rows.nth(1).getByTestId('variables-value')).toHaveText('30')

    // a row between the two, then gone again
    await page.getByRole('button', { name: 'Add row after row 1' }).click()
    await expect(rows).toHaveCount(3)
    await expect(page.getByRole('textbox', { name: 'Name of row 3' })).toHaveValue('b')

    await page.getByRole('button', { name: 'Delete row 2' }).click()
    await page.getByRole('dialog').getByRole('button', { name: 'Cancel' }).click()
    await expect(rows).toHaveCount(3)
    await page.getByRole('button', { name: 'Delete row 2' }).click()
    await page.getByRole('dialog').getByRole('button', { name: 'Delete' }).click()
    await expect(rows).toHaveCount(2)

    await typeOnPad(page, 2, '#nope')
    await expect(rows.nth(1).getByTestId('variables-error')).toContainText('nope')
    await expect(rows.nth(1)).toHaveAttribute('data-error', '')
    await expect(rows.nth(0)).not.toHaveAttribute('data-error', '')

    await typeOnPad(page, 2, '#a * 2')
    await expect(rows.nth(1).getByTestId('variables-value')).toHaveText('30')
    await page.getByRole('button', { name: 'Delete row 2' }).click()
    await page.getByRole('dialog').getByRole('button', { name: 'Delete' }).click()
    await expect(rows).toHaveCount(1)

    await page.getByRole('button', { name: /^Save/ }).click()
    await expect(page.getByTestId('dirty-dot')).toHaveCount(0)
    const saved = savedVariableRows(NAME)
    expect(saved).toEqual([{ name: 'a', expression: '15' }])
  } finally {
    await closeAll(page.request)
    removeDocument(NAME)
  }
})
