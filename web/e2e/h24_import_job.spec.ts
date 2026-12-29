import { execFileSync } from 'node:child_process'
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { expect, test } from '@playwright/test'
import type { Response } from '@playwright/test'
import { asPerson } from './hosted.ts'
import { makeEmptyStudioDocument } from './repeated.ts'
import { pythonCommand } from './support/docs.ts'
import { featureRow } from './support/features.ts'
import { importFromDevice, importJobs, repeatedStepFile, sawPlaceholder, watchPlaceholder } from './support/importJob.ts'
import { PARTS, openDocument, waitForAllParts } from './support/loader.ts'

// Large Assembly Loading, slice S4, hosted (card I4.8), two people. Alice picks the 240-part fixture from her device. The server cuts
// the upload into 3 chunks (FS_UPLOAD_SPLIT=3, set by scripts/web/e2e-hosted.sh for this slice) and holds the done job, still running,
// for 12 s before it lands (FS_IMPORT_JOB_DELAY=12). The spec aborts the request for chunk 1 once, after chunk 0 has been taken; the
// client resends it and the upload completes. Bob, who has the Document open, sees the placeholder row, adds a sketch while the job
// runs, and in the end both see the 240 parts and the sketch. The Document's history has one Microversion for the Import, by Alice.
const ALICE = 'alice-h24@example.test'
const BOB = 'bob-h24@example.test'
const NAME = 'Import job h24'
const SKETCH = 'Bob sketch'
const BRACKET = resolve(import.meta.dirname, '../../examples/documents/bracket/bracket.fshape')

/** The Document's Microversions, oldest first, from the database the server runs on (scripts/web/doc_tools.py microversions; FS_PG_DSN comes from e2e-hosted.sh). */
function microversions(doc: string): Array<{ person: string; ops: string[] }> {
  const repo = resolve(import.meta.dirname, '../..')
  try {
    const out = execFileSync(pythonCommand(), ['scripts/web/doc_tools.py', 'microversions', doc], { cwd: repo, encoding: 'utf8', env: { ...process.env, PYTHONDONTWRITEBYTECODE: '1' } })
    return JSON.parse(out) as Array<{ person: string; ops: string[] }>
  } catch (e) {
    throw new Error(`doc_tools.py microversions failed: ${String((e as { stderr?: unknown }).stderr ?? e).slice(-800)}`, { cause: e })
  }
}

test('two people: an upload cut after chunk 0 resumes, the Import job runs beside Bob\'s sketch and lands as one change by Alice', async ({ browser }) => {
  test.setTimeout(420_000)
  const alice = await asPerson(browser, ALICE)
  const bob = await asPerson(browser, BOB)
  const step = repeatedStepFile()
  try {
    const { doc, tab } = await makeEmptyStudioDocument(alice.request, NAME)
    const shared = await alice.request.put(`/documents/${doc}/shares`, { data: { grants: [{ kind: 'person', email: BOB, role: 'edit' }] } })
    expect(shared.status()).toBe(200)
    const before = microversions(doc).length

    const a = await alice.newPage()
    const b = await bob.newPage()
    await openDocument(a, NAME)
    await openDocument(b, NAME)
    await expect(a.getByTestId('link-status')).toHaveText('Connected', { timeout: 30_000 })
    await expect(b.getByTestId('link-status')).toHaveText('Connected', { timeout: 30_000 })
    await watchPlaceholder(b)

    // the connection is cut once: the first request for chunk 1 fails after chunk 0 has been taken
    const sent: Record<string, number> = {}
    let chunk0Taken: () => void = () => {}
    const taken0 = new Promise<void>((r) => { chunk0Taken = r })
    a.on('response', (r: Response) => {
      if (r.request().method() === 'PUT' && /\/uploads\/[^/]+\/0$/.test(r.url()) && r.ok()) chunk0Taken()
    })
    await a.route(/\/uploads\/[^/]+\/\d+$/, async (route) => {
      const request = route.request()
      const n = request.url().split('/').pop()!
      if (request.method() !== 'PUT') return route.continue()
      sent[n] = (sent[n] ?? 0) + 1
      if (n === '1' && sent[n] === 1) {
        await taken0
        return route.abort('connectionreset')
      }
      return route.continue()
    })

    await importFromDevice(a, step.path)

    // Alice's Import shows at once with progress and Cancel; Bob sees it too
    const mine = a.getByTestId('import-job')
    await expect(mine).toBeVisible({ timeout: 15_000 })
    await expect(mine.locator('progress')).toBeVisible()
    await expect(mine.getByRole('button', { name: 'Cancel', exact: true })).toBeVisible()
    const theirs = b.getByTestId('import-job')
    await expect(theirs).toBeVisible({ timeout: 60_000 })
    await expect(theirs).toContainText('repeated_parts.step')

    // Bob adds a sketch while the job runs (the HTTP edit route, as the h3 spec does; the sketch tool is not under test here)
    const sketch = { ...JSON.parse(readFileSync(BRACKET, 'utf8')).features[0], name: SKETCH }
    const added = await bob.request.post(`/documents/${doc}/tabs/${tab}/edit`, { headers: { 'X-Client-Id': 'client-bob-h24' }, data: { op: 'add_feature', feature: sketch } })
    expect(added.status()).toBe(200)
    const running = await importJobs(bob.request, doc)
    expect(running.map((j) => j.state)).toEqual(['running'])      // the job was still running when the sketch went in
    await expect(featureRow(b, SKETCH)).toBeVisible({ timeout: 30_000 })

    // the upload went up in 3 chunks, chunk 1 twice (the cut one and its resend)
    await expect.poll(() => ({ ...sent }), { timeout: 60_000 }).toEqual({ '0': 1, '1': 2, '2': 1 })

    // in the end: one done job, 240 parts and the sketch for both, no placeholder
    await expect.poll(async () => (await importJobs(alice.request, doc)).map((j) => j.state), { timeout: 240_000 }).toEqual(['done'])
    for (const page of [a, b]) {
      await waitForAllParts(page, PARTS)
      await expect(featureRow(page, SKETCH)).toBeVisible()
      await expect(page.getByTestId('import-job')).toHaveCount(0)
    }
    expect(await sawPlaceholder(b)).toBe(true)

    // the history: Bob's sketch, then exactly one Microversion for the Import, by Alice
    const added2 = microversions(doc).slice(before)
    const imports = added2.filter((m) => m.ops.includes('set_stored_build'))
    expect(imports).toEqual([{ person: ALICE, ops: ['set_stored_build', 'add_feature'] }])
    expect(added2.filter((m) => m.person === BOB)).toHaveLength(1)
    expect(added2).toHaveLength(2)
  } finally {
    step.remove()
    await alice.close()
    await bob.close()
  }
})
