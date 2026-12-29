import { mkdtempSync, readFileSync, rmSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join, resolve } from 'node:path'
import type { APIRequestContext } from '@playwright/test'
import { execFileSync } from 'node:child_process'
import { closeAll } from './support/docs.ts'
import { buildRepeatedStep, pythonCommand } from './support/docs.ts'

/**
 * A new, open Document with one empty Part Studio: the first half of makeRepeatedDocument, for the specs that import the fixture
 * themselves (h24, l4: through the Import dialog, as a person does). Returns the Document and Part Studio ids.
 */
export async function makeEmptyStudioDocument(request: APIRequestContext, name: string): Promise<{ doc: string; tab: string }> {
  const made = await request.post('/documents', { data: { name } })
  if (made.status() !== 201) throw new Error(`creating the Document failed: ${made.status()}`)
  const id = (await made.json()).id as string
  let opened = await request.post(`/documents/${id}/open`, { data: {} })
  // The folder server holds one open Document and answers 409 while another is open (an earlier slice of the shard left it):
  // close that one, throwing away what was not saved, and open this one.
  if (opened.status() === 409) {
    await closeAll(request)
    opened = await request.post(`/documents/${id}/open`, { data: {} })
  }
  if (!opened.ok()) throw new Error(`opening the Document failed: ${opened.status()}`)
  // A new Document starts with a Part Studio (T1); make one only if the open reply lists none.
  const tabs = ((await opened.json()) as { tabs?: { id: string; kind: string }[] }).tabs ?? []
  let tabId = tabs.find((t) => t.kind === 'studio')?.id
  if (!tabId) {
    const added = await request.post(`/documents/${id}/tabs`, { data: { kind: 'studio' } })
    if (added.status() !== 201) throw new Error(`adding the Part Studio failed: ${added.status()}`)
    tabId = ((await added.json()) as { tab: { id: string } }).tab.id
  }
  return { doc: id, tab: tabId }
}

/**
 * A new Document whose Part Studio holds the generated repeated-parts fixture (tests/fixtures/repeated_parts.py, I0.1),
 * for the Large Assembly Loading specs (l<n> in folder mode, h2<n> hosted). The STEP is built in a temp folder by
 * `scripts/web/doc_tools.py repeated`, the Document is made and opened through `request`, and the STEP is imported into
 * its first Part Studio the way a person's Import does (POST .../tabs/<tab>/import). Returns the Document id. The Document
 * stays open on the server, as the hosted specs leave theirs (a hosted tab-list change is not a Microversion yet).
 * `request` is the context's: a hosted spec passes the person's (asPerson(...).request).
 */
export async function makeRepeatedDocument(request: APIRequestContext, name: string, opts: { shapes?: number; copies?: number; seed?: number } = {}): Promise<string> {
  const dir = mkdtempSync(join(tmpdir(), 'fs-repeated-'))
  try {
    const step = join(dir, 'repeated_parts.step')
    buildRepeatedStep(step, opts.shapes, opts.copies, opts.seed)
    const bytes = readFileSync(step)
    const { doc: id, tab: tabId } = await makeEmptyStudioDocument(request, name)
    const imported = await request.post(`/documents/${id}/tabs/${tabId}/import?name=repeated_parts.step`, { data: bytes, headers: { 'Content-Type': 'application/octet-stream' }, timeout: 300_000 })
    if (imported.status() !== 202) throw new Error(`importing the fixture failed: ${imported.status()} ${(await imported.text()).slice(0, 200)}`)
    // I4.7: the import is a job; the Document has the fixture's parts once it is done
    const job = (await imported.json()) as { id: string }
    for (const started = Date.now(); ; await new Promise((r) => setTimeout(r, 300))) {
      const listed = (await (await request.get(`/documents/${id}/import-jobs`)).json()) as { jobs: Array<{ id: string; state: string; reason?: string }> }
      const found = listed.jobs.find((j) => j.id === job.id)
      if (found?.state === 'done') break
      if (found === undefined || found.state === 'failed' || found.state === 'cancelled') throw new Error(`importing the fixture failed: ${found?.state ?? 'job gone'} ${found?.reason ?? ''}`)
      if (Date.now() - started > 300_000) throw new Error('importing the fixture took over 300 s')
    }
    return id
  } finally {
    rmSync(dir, { recursive: true, force: true })
  }
}

/** The fixture's distance between copy 0 and copy 1 of a shape, mm: tests/fixtures/repeated_parts.py spacing(), read through doc_tools.py spacing. */
export function repeatedSpacing(): number {
  const repo = resolve(import.meta.dirname, '../..')
  const out = execFileSync(pythonCommand(), ['scripts/web/doc_tools.py', 'spacing'], { cwd: repo, encoding: 'utf8', env: { ...process.env, PYTHONDONTWRITEBYTECODE: '1' } })
  return Number(out.trim())
}
