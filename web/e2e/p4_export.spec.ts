import { readFileSync } from 'node:fs'
import { expect, test } from '@playwright/test'
import type { Page } from '@playwright/test'
import { openApp } from './support/app.ts'
import { closeAll } from './support/docs.ts'

// Browser Parity P4, card I4.10: a Drawing tab's menu has Export SVG and Export DXF; each saves a file whose name ends .svg or
// .dxf, made by the server's drawing.svg / drawing.dxf routes. Tablet mode, 1024 x 768, on the Bracket.
test.afterEach(async ({ page }) => closeAll(page.request))

/** Add a Drawing of the bracket's first part on an A4 sheet, with the standard views. */
async function addDrawing(page: Page): Promise<void> {
  await openApp(page)
  await page.getByRole('button', { name: 'Add tab' }).click()
  await page.getByRole('menuitem', { name: 'Drawing' }).click()
  const dialog = page.getByRole('dialog', { name: 'New drawing' })
  await expect(dialog.getByTestId('new-drawing-part').locator('option').first()).not.toHaveText('Loading parts…')
  await dialog.getByTestId('new-drawing-size').selectOption('A4')
  await dialog.getByRole('button', { name: 'Create', exact: true }).click()
  await expect(dialog).toHaveCount(0)
  await expect(page.getByTestId('drawing-menu')).toBeVisible()
}

async function exportAs(page: Page, item: string) {
  await page.getByTestId('drawing-menu').click()
  const download = page.waitForEvent('download')
  await page.getByRole('menuitem', { name: item }).click()
  const d = await download
  const path = await d.path()
  if (path === null) throw new Error(`download ${d.suggestedFilename()} has no file`)
  return { name: d.suggestedFilename(), file: readFileSync(path) }
}

test('Export SVG downloads the sheet as a .svg in millimetres', async ({ page }) => {
  await addDrawing(page)
  const { name, file } = await exportAs(page, 'Export SVG')
  expect(name).toMatch(/\.svg$/)
  const text = file.toString('utf-8')
  expect(text).toContain('<svg')
  expect(text).toMatch(/width="297mm" height="210mm"/)
})

test('Export DXF downloads the sheet as a .dxf', async ({ page }) => {
  await addDrawing(page)
  const { name, file } = await exportAs(page, 'Export DXF')
  expect(name).toMatch(/\.dxf$/)
  expect(file.length).toBeGreaterThan(100)
  expect(file.toString('latin1')).toContain('SECTION')
})

test('a Part Studio tab has no Drawing menu', async ({ page }) => {
  await openApp(page)
  await expect(page.getByTestId('drawing-menu')).toHaveCount(0)
})
