import { expect, test } from '@playwright/test'
import { asPerson } from './hosted.ts'
import { makeRepeatedDocument } from './repeated.ts'

// Large Assembly Loading, hosted: the h2x runner works (h20 and up are this plan's; h0 to h5 are Hosted Mode's).
// The Documents page loads for a person, and repeated.ts makes the fixture Document as that person (l0_plumbing does the
// same in folder mode).
test('the Documents page loads', async ({ browser }) => {
  const person = await asPerson(browser, 'alice-h20@example.test')
  try {
    const page = await person.newPage()
    await page.goto('/')
    await expect(page.getByTestId('home')).toBeVisible()
  } finally {
    await person.close()
  }
})

test('repeated.ts makes the fixture Document as a person', async ({ browser }) => {
  const person = await asPerson(browser, 'alice-h20@example.test')
  try {
    const id = await makeRepeatedDocument(person.request, 'Repeated h20', { shapes: 2, copies: 3 })
    const rows = (await (await person.request.get('/documents')).json()).documents as { id: string }[]
    expect(rows.map((r) => r.id)).toContain(id)
  } finally {
    await person.close()
  }
})
