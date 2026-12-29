import { expect, test } from '@playwright/test'
import { makeEmptyStudioDocument } from './repeated.ts'
import { closeAll } from './support/docs.ts'
import { importFromDevice, importJobs, repeatedStepFile, sawPlaceholder, watchPlaceholder } from './support/importJob.ts'
import { PARTS, openDocument, waitForAllParts } from './support/loader.ts'

// Large Assembly Loading, slice S4, folder mode (card I4.8): a person picks the 240-part fixture from this device. The file goes up
// through the chunked upload routes, an Import job shows in the feature list at once (a placeholder row with its progress and Cancel),
// and when the job is done the Part Studio holds the 240 parts and the placeholder is gone. hosted, with two people: h24_import_job.spec.ts.
test.afterEach(async ({ request }) => closeAll(request))

test('a device import of the 240-part fixture shows an Import job and ends with 240 parts', async ({ page, request }) => {
  test.setTimeout(420_000)
  const name = 'Import job l4'
  const { doc } = await makeEmptyStudioDocument(request, name)
  const step = repeatedStepFile()
  try {
    const puts: string[] = []
    page.on('request', (r) => {
      if (r.method() === 'PUT' && /\/uploads\/[^/]+\/\d+$/.test(r.url())) puts.push(r.url().split('/').pop()!)
    })
    await openDocument(page, name)
    await watchPlaceholder(page)
    await importFromDevice(page, step.path)

    // at once: the placeholder row with its progress bar and Cancel
    const row = page.getByTestId('import-job')
    await expect(row).toBeVisible({ timeout: 15_000 })
    await expect(row).toContainText('repeated_parts.step')
    await expect(row.locator('progress')).toBeVisible()
    await expect(row.getByRole('button', { name: 'Cancel', exact: true })).toBeVisible()

    // the job ends done, the parts are in, the placeholder is replaced by the Import feature
    await expect.poll(async () => (await importJobs(request, doc)).map((j) => j.state), { timeout: 300_000 }).toEqual(['done'])
    await waitForAllParts(page, PARTS)
    await expect(page.getByTestId('import-job')).toHaveCount(0)
    expect(await sawPlaceholder(page)).toBe(true)
    expect(puts).toContain('0')                                  // the bytes went up as chunks
  } finally {
    step.remove()
  }
})
