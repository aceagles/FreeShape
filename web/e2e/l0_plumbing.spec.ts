import { expect, test } from '@playwright/test'
import { makeRepeatedDocument } from './repeated.ts'
import { idOf } from './support/docs.ts'

// Large Assembly Loading, folder mode: the l runner works. The Documents page loads, and the repeated-parts fixture
// helper (repeated.ts) makes a Document the server then lists.
test('the Documents page loads', async ({ page }) => {
  await page.goto('/')
  await expect(page.getByTestId('home')).toBeVisible()
})

test('repeated.ts makes a Document with the fixture imported', async ({ request }) => {
  const id = await makeRepeatedDocument(request, 'Repeated l0', { shapes: 2, copies: 3 })
  expect(await idOf(request, 'Repeated l0')).toBe(id)
})
