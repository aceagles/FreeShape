import { expect, test } from '@playwright/test'
import { openApp } from './support/app.ts'
import { closeAll, idOf } from './support/docs.ts'

// Browser Parity P4, card I4.1: adding a Drawing opens the new-drawing dialog (source, sheet size and orientation, "Lay
// out standard views"); Create makes a Drawing tab whose outputs list the views. Tablet mode, 1024 x 768, on the Bracket.

test.afterEach(async ({ page }) => closeAll(page.request))

test('adding a Drawing asks for the part and the sheet, and Create lays out the bracket on an A3 sheet', async ({ page }) => {
  await openApp(page)
  const tabs = page.locator('.tab-button')
  const before = await tabs.count()

  await page.getByRole('button', { name: 'Add tab' }).click()
  await page.getByRole('menuitem', { name: 'Drawing' }).click()
  const dialog = page.getByRole('dialog', { name: 'New drawing' })
  await expect(dialog).toBeVisible()
  await expect(tabs).toHaveCount(before)       // nothing is made until Create

  // Cancel makes no tab
  await dialog.getByRole('button', { name: 'Cancel', exact: true }).click()
  await expect(dialog).toHaveCount(0)
  await expect(tabs).toHaveCount(before)

  await page.getByRole('button', { name: 'Add tab' }).click()
  await page.getByRole('menuitem', { name: 'Drawing' }).click()
  await expect(dialog).toBeVisible()
  const part = dialog.getByTestId('new-drawing-part')
  await expect(part.locator('option')).not.toHaveText(['Loading parts…'])
  const parts = await part.locator('option').allTextContents()
  expect(parts.at(-1)).toBe('Whole Part Studio')
  await part.selectOption({ index: 0 })
  await dialog.getByTestId('new-drawing-size').selectOption('A3')
  await dialog.getByTestId('new-drawing-orientation').selectOption('landscape')
  await expect(dialog.getByTestId('new-drawing-layout')).toBeChecked()
  await dialog.getByRole('button', { name: 'Create', exact: true }).click()

  await expect(dialog).toHaveCount(0)
  await expect(tabs).toHaveCount(before + 1)
  await expect(tabs.last()).toHaveAttribute('aria-current', 'page')
  await expect(page.getByTestId('viewport-empty')).toHaveText('Drawings are not drawn here yet.')

  // the new tab's outputs: the bracket's part as the source, an A3 landscape sheet and the standard views
  const doc = await idOf(page.request, 'Bracket')
  const info = (await (await page.request.get(`/documents/${doc}/tabs`)).json()).tabs as { id: string; kind: string }[]
  const drawing = info.filter((t) => t.kind === 'drawing').at(-1)!
  const wire = (await (await page.request.get(`/documents/${doc}/tabs/${drawing.id}/outputs`)).body()).toString('latin1')
  expect(wire).toMatch(/"size":\s*"A3"/)
  expect(wire).toMatch(/"portrait":\s*false/)
  expect(wire.match(/"id":\s*"V\d+"/g)?.length ?? 0).toBeGreaterThanOrEqual(3)
})

test('without "Lay out standard views" the new drawing has a source and a sheet but no views', async ({ page }) => {
  await openApp(page)
  await page.getByRole('button', { name: 'Add tab' }).click()
  await page.getByRole('menuitem', { name: 'Drawing' }).click()
  const dialog = page.getByRole('dialog', { name: 'New drawing' })
  await expect(dialog.getByTestId('new-drawing-part').locator('option').first()).not.toHaveText('Loading parts…')
  await dialog.getByTestId('new-drawing-size').selectOption('A4')
  await dialog.getByTestId('new-drawing-orientation').selectOption('portrait')
  await dialog.getByTestId('new-drawing-layout').uncheck()
  await dialog.getByRole('button', { name: 'Create', exact: true }).click()
  await expect(dialog).toHaveCount(0)

  const doc = await idOf(page.request, 'Bracket')
  const info = (await (await page.request.get(`/documents/${doc}/tabs`)).json()).tabs as { id: string; kind: string }[]
  const drawing = info.filter((t) => t.kind === 'drawing').at(-1)!
  const wire = (await (await page.request.get(`/documents/${doc}/tabs/${drawing.id}/outputs`)).body()).toString('latin1')
  expect(wire).toMatch(/"size":\s*"A4"/)
  expect(wire).toMatch(/"portrait":\s*true/)
  expect(wire.match(/"id":\s*"V\d+"/g) ?? []).toHaveLength(0)
})
