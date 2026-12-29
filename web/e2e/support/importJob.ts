import { mkdtempSync, rmSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { expect } from '@playwright/test'
import type { APIRequestContext, Page } from '@playwright/test'
import { buildRepeatedStep } from './docs.ts'

// Shared by the Large Assembly Loading slice S4 specs (l4_import_job.spec.ts in folder mode, h24_import_job.spec.ts hosted).

export interface ImportJobInfo {
  id: string
  name: string
  state: string
  stage?: string
  reason?: string
}

/** The generated repeated-parts STEP (tests/fixtures/repeated_parts.py: 12 shapes x 20 copies = 240 parts) in a temp folder; `remove()` deletes it. */
export function repeatedStepFile(): { path: string; remove: () => void } {
  const dir = mkdtempSync(join(tmpdir(), 'fs-import-job-'))
  const path = join(dir, 'repeated_parts.step')
  buildRepeatedStep(path)
  return { path, remove: () => rmSync(dir, { recursive: true, force: true }) }
}

/** The Import jobs of a Document (GET /documents/<id>/import-jobs, I4.3), oldest first. */
export async function importJobs(request: APIRequestContext, doc: string): Promise<ImportJobInfo[]> {
  const res = await request.get(`/documents/${doc}/import-jobs`)
  expect(res.status()).toBe(200)
  return ((await res.json()) as { jobs: ImportJobInfo[] }).jobs
}

/** Open Create > Import and choose `file` through "From this device…" (the explorer's hidden file input, as a person's picker does). The dialog closes: the file is queued. */
export async function importFromDevice(page: Page, file: string): Promise<void> {
  const explorer = page.getByRole('dialog', { name: 'Files' })
  await page.locator('.tool-strip').getByRole('button', { name: /^Create/ }).click()
  await page.getByRole('menuitem', { name: /^Import/ }).click()
  await expect(explorer).toBeVisible()
  await expect(explorer.getByRole('button', { name: 'From this device…', exact: true })).toBeEnabled()
  await explorer.getByTestId('ex-device-input').setInputFiles(file)
  await expect(explorer).toHaveCount(0)
}

/** From now on, note whether the placeholder row of an Import job was ever in the page (a job can end between two polls). Read it with `sawPlaceholder`. */
export function watchPlaceholder(page: Page): Promise<void> {
  return page.evaluate(() => {
    const w = window as unknown as { __jobRow?: boolean }
    w.__jobRow = false
    const look = () => {
      if (document.querySelector('[data-testid="import-job"]')) w.__jobRow = true
    }
    new MutationObserver(look).observe(document.body, { childList: true, subtree: true })
    look()
  })
}
export const sawPlaceholder = (page: Page): Promise<boolean> => page.evaluate(() => (window as unknown as { __jobRow?: boolean }).__jobRow === true)
