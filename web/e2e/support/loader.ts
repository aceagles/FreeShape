import { readFileSync, existsSync } from 'node:fs'
import { mkdtempSync, rmSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import type { BrowserContext, Page, Request } from '@playwright/test'
import { devices, expect, webkit } from '@playwright/test'
import { decodeDisplay, isStudioModel } from '../../src/wire/index.ts'
import type { DisplayPart } from '../../src/wire/index.ts'
import type { PickHit } from '../../src/viewport/pick.ts'
import { mouseWheel, sendPointer } from './pointer.ts'
import { project } from './pick.ts'
import { readViewport, settled, viewCanvas } from './viewport.ts'

// The checks of Large Assembly Loading slice S2 (cards I2.1 to I2.7) as a person sees them, shared by the folder spec
// (l2_loader.spec.ts) and the hosted one (h22_loader.spec.ts) so both run the same checks. The Document is the generated
// repeated-parts fixture (repeated.ts): 12 distinct shapes, 20 copies each, 240 parts.

export const SHAPES = 12
export const COPIES = 20
export const PARTS = SHAPES * COPIES

/**
 * A WebKit context with a disk cache. Playwright's ordinary contexts are ephemeral, and an ephemeral WebKit session has no
 * HTTP cache at all (a plain `fetch` of an immutable reply goes to the server again on every load), so the reload check
 * needs a persistent one: its own folder, 1024 x 768 with touch as the project's, `headers` on every request (a hosted
 * person's X-Dev-Person). `close` closes it and deletes the folder.
 */
export async function cachingContext(headers: Record<string, string> = {}): Promise<{ context: BrowserContext; close: () => Promise<void> }> {
  const dir = mkdtempSync(join(tmpdir(), 'fs-webkit-'))
  const context = await webkit.launchPersistentContext(dir, {
    ...devices['Desktop Safari'],
    viewport: { width: 1024, height: 768 },
    hasTouch: true,
    baseURL: process.env.FS_BASE_URL ?? 'http://127.0.0.1:8765',
    extraHTTPHeaders: headers,
  })
  return {
    context,
    close: async () => {
      await context.close()
      rmSync(dir, { recursive: true, force: true })
    },
  }
}

/** What the page asked for while a tab loaded: every request URL in order, and the mesh keys among them in the order asked. */
export interface Watch {
  urls: string[]
  meshKeys: string[]
  /** The decoded display manifest of the first display reply. */
  display: Promise<DisplayPart[]> | null
}

/** Start recording the page's requests (from now on, across reloads). */
export function watchRequests(page: Page): Watch {
  const w: Watch = { urls: [], meshKeys: [], display: null }
  page.on('request', (r: Request) => {
    const path = new URL(r.url()).pathname
    w.urls.push(`${r.method()} ${path}`)
    const m = /\/meshes\/([^/]+)$/.exec(path)
    if (m) w.meshKeys.push(m[1]!)
  })
  page.on('response', (res) => {
    const path = new URL(res.url()).pathname
    if (w.display === null && /\/tabs\/[^/]+\/display$/.test(path) && res.status() === 200) {
      w.display = res.body().then((b) => {
        const d = decodeDisplay(b.buffer.slice(b.byteOffset, b.byteOffset + b.byteLength) as ArrayBuffer)
        if (!isStudioModel(d)) throw new Error('the display manifest is not a Part Studio')
        return [...d.parts]
      })
    }
  })
  return w
}

/** The server's record of the mesh blocks it served (serve.py FREESHAPE_MESH_LOG), as {status, bytes, doc} lines. */
export function serverMeshLog(): {
  status: number
  bytes: number
  doc: string
}[] {
  const file = process.env.FS_MESH_LOG
  if (!file) throw new Error('FS_MESH_LOG is not set: run this through scripts/web/e2e.sh or e2e-hosted.sh')
  if (!existsSync(file)) return []
  return readFileSync(file, 'utf8')
    .split('\n')
    .filter((l) => l !== '')
    .map((l) => {
      const m = /^(\d+) (\d+) \/documents\/([^/]+)\/meshes\//.exec(l)
      if (!m) throw new Error(`unreadable mesh log line: ${l}`)
      return { status: Number(m[1]), bytes: Number(m[2]), doc: m[3]! }
    })
}

/** Open the Document by name: from the home screen, unless the page goes straight to the open Document's shell. */
export async function openDocument(page: Page, name: string): Promise<void> {
  await page.goto('/')
  const home = page.getByTestId('home')
  const shell = page.getByTestId('shell')
  await expect(home.or(shell)).toBeVisible({ timeout: 30_000 })
  if (await home.isVisible())
    await page
      .locator('.doc-row', {
        has: page.locator('.doc-name', { hasText: new RegExp(`^${name}$`) }),
      })
      .click()
  await expect(shell).toBeVisible({ timeout: 30_000 })
}

/** Wait until all parts are in the scene and the count line is gone. */
export async function waitForAllParts(page: Page, n = PARTS): Promise<void> {
  await expect.poll(async () => (await readViewport(page)).parts, { timeout: 120_000 }).toBe(n)
  await expect(page.getByTestId('parts-loading')).toHaveCount(0)
  await expect.poll(() => page.evaluate(() => window.__fsLoadTimings?.parts ?? 0)).toBe(n)
}

/** The mesh requests the page made (document-wide, in order asked), each as its key. */
const tris = (parts: DisplayPart[]) => new Map(parts.map((p) => [p.mesh, p.tris]))

/**
 * The first load: no /outputs request, one request per distinct shape and in descending size, the first part drawn
 * before the last mesh arrived, and every part in the end. Returns the manifest.
 */
export async function checkFirstLoad(page: Page, watch: Watch, doc: string): Promise<DisplayPart[]> {
  await waitForAllParts(page)
  // the browser never receives exact geometry: no outputs (BREP) reply is asked for
  expect(watch.urls.filter((u) => /\/outputs(\?|$)/.test(u) || /\.brep/.test(u))).toEqual([])
  const parts = await watch.display!
  expect(parts).toHaveLength(PARTS)
  // a part repeated many times is downloaded once: 12 shapes, 12 mesh requests, every key asked once
  const size = tris(parts)
  expect(size.size).toBe(SHAPES)
  expect(watch.meshKeys).toHaveLength(SHAPES)
  expect(new Set(watch.meshKeys).size).toBe(SHAPES)
  expect(new Set(watch.meshKeys)).toEqual(new Set(size.keys()))
  // largest first: the requests go out in descending triangle count (ties in any order)
  const order = watch.meshKeys.map((k) => size.get(k)!)
  expect(order).toEqual([...order].sort((a, b) => b - a))
  expect(order[0]!).toBeGreaterThan(order[order.length - 1]!)
  // the server's own view agrees: 12 mesh blocks served for this Document, as 200s
  const served = serverMeshLog().filter((l) => l.doc === doc)
  expect(served.map((l) => l.status)).toEqual(Array(SHAPES).fill(200))
  // the first part is drawn before the last mesh response has arrived (both on the page's performance.now clock)
  const t = await page.evaluate(() => {
    const ends = performance
      .getEntriesByType('resource')
      .filter((e) => /\/meshes\/[^/]+$/.test(new URL(e.name).pathname))
      .map((e) => (e as PerformanceResourceTiming).responseEnd)
      .sort((a, b) => a - b)
    return {
      firstPart: window.__fsLoadTimings!.firstPart,
      lastPart: window.__fsLoadTimings!.lastPart,
      ends,
    }
  })
  expect(t.ends).toHaveLength(SHAPES)
  expect(t.firstPart).not.toBeNull()
  expect(t.firstPart!).toBeLessThan(t.ends[SHAPES - 1]!)
  expect(t.lastPart!).toBeGreaterThanOrEqual(t.firstPart!)
  // the scene ends with every part
  const v = await readViewport(page)
  expect(v.parts).toBe(PARTS)
  expect(v.visiblePartIds).toHaveLength(PARTS)
  return parts
}

/** After a reload: every mesh from the browser's cache (no 200 from the server for this Document), every part drawn. */
export async function checkReload(page: Page, doc: string, before: number): Promise<void> {
  await page.reload()
  await expect(page.getByTestId('shell')).toBeVisible({ timeout: 30_000 })
  await waitForAllParts(page)
  const after = serverMeshLog().filter((l) => l.doc === doc)
  expect(after.slice(before).filter((l) => l.status === 200)).toEqual([])
}

const inBox = (p: readonly number[], box: readonly [readonly number[], readonly number[]], eps = 0.05) => p.every((c, i) => c >= box[0][i]! - eps && c <= box[1][i]! + eps)

const centreOf = (p: DisplayPart): [number, number, number] => [0, 1, 2].map((i) => (p.bbox[0][i]! + p.bbox[1][i]!) / 2) as [number, number, number]

/** Face hits (part, index, point) in a square of the view round a part's centre on screen. */
async function hitsAround(page: Page, p: DisplayPart, half: number): Promise<PickHit[]> {
  const cam = (await settled(page)).camera
  const c = project(cam, centreOf(p))
  const spots: { x: number; y: number }[] = []
  for (let dy = -half; dy <= half; dy += 2) for (let dx = -half; dx <= half; dx += 2) spots.push({ x: c.x + dx, y: c.y + dy })
  const hits = await page.evaluate((spots) => spots.map((s) => window.__freeshapeViewport!.pickAt(s.x, s.y, 'mouse', ['face'])), spots)
  return hits.filter((h): h is PickHit => h !== null)
}

/** Copy 0 and copy 1 of the shape with the most triangles: its two parts with the lowest y, and in them the lower x first. */
export function firstTwoCopies(parts: DisplayPart[]): [DisplayPart, DisplayPart] {
  const biggest = parts.reduce((a, b) => (b.tris > a.tris ? b : a))
  const copies = parts.filter((p) => p.mesh === biggest.mesh)
  expect(copies).toHaveLength(COPIES)
  copies.sort((a, b) => centreOf(a)[1] - centreOf(b)[1] || centreOf(a)[0] - centreOf(b)[0])
  return [copies[0]!, copies[1]!]
}

/**
 * Picks land on the right copy: every face hit in the view names a part, and the point the ray met is inside that
 * part's own box (where it sits), which no other copy's box shares.
 */
export async function checkPicksLandOnTheirCopy(page: Page, parts: DisplayPart[]): Promise<void> {
  const [c0, c1] = firstTwoCopies(parts)
  let landed = 0
  const seen = new Set<string>()
  for (const p of [c0, c1]) {
    const hits = await hitsAround(page, p, 6)
    for (const h of hits) {
      if (h.kind !== 'face') continue
      const owner = parts.find((q) => q.id === h.part)
      expect(owner, `part ${h.part}`).toBeDefined()
      expect(inBox(h.point, owner!.bbox), `the pick at ${h.point.join(',')} is on ${owner!.id}`).toBe(true)
      const others = parts.filter((q) => q.id !== h.part && inBox(h.point, q.bbox, 0))
      expect(others.map((q) => q.id)).toEqual([])
      seen.add(h.part)
      landed++
    }
  }
  expect(landed).toBeGreaterThan(0)
  // both copies of the shape were hit, each as itself
  expect(seen.has(c0.id)).toBe(true)
  expect(seen.has(c1.id)).toBe(true)
}

const SPACING_ROWS = ['Plane to plane', 'Axis to axis', 'Centre to centre']

/**
 * Measure copy 0 against copy 1 of the biggest shape through the UI: pick the same face on each, read the measure
 * readout, and find a distance row (plane to plane, axis to axis or centre to centre) that equals the fixture's spacing.
 * Every pair of the same face on both copies gives a distance that is no more than the spacing.
 */
export async function checkSpacingByMeasure(page: Page, parts: DisplayPart[], spacing: number): Promise<void> {
  const [c0, c1] = firstTwoCopies(parts)
  const mode = await page.getByTestId('shell').getAttribute('data-mode')
  const canvas = (await viewCanvas(page).boundingBox())!
  const pointer = mode === 'tablet' ? 'pen' : 'mouse'
  // zoom in on the two copies (the wheel, about the point between them) until they are 160 px apart on screen
  await expect
    .poll(
      async () => {
        const cam = (await settled(page)).camera
        const a = project(cam, centreOf(c0))
        const b = project(cam, centreOf(c1))
        if (Math.hypot(a.x - b.x, a.y - b.y) >= 160) return true
        await mouseWheel(page, { x: (a.x + b.x) / 2, y: (a.y + b.y) / 2 }, -120)
        return false
      },
      { timeout: 30_000 },
    )
    .toBe(true)
  // the spots where this pointer picks a face with no filter (an edge or vertex near by would win the pick otherwise)
  const faces = async (p: DisplayPart) => {
    const byFace = new Map<number, { x: number; y: number }>()
    const cam = (await settled(page)).camera
    const c = project(cam, centreOf(p))
    const spots: { x: number; y: number }[] = []
    for (let dy = -60; dy <= 60; dy += 2) for (let dx = -60; dx <= 60; dx += 2) spots.push({ x: c.x + dx, y: c.y + dy })
    const hits = await page.evaluate(({ spots, pointer }) => spots.map((s) => window.__freeshapeViewport!.pickAt(s.x, s.y, pointer)), { spots, pointer } as const)
    hits.forEach((h, i) => {
      if (h && h.kind === 'face' && h.part === p.id && !byFace.has(h.index)) byFace.set(h.index, spots[i]!)
    })
    return byFace
  }
  const f0 = await faces(c0)
  const f1 = await faces(c1)
  const shared = [...f0.keys()].filter((i) => f1.has(i))
  expect(shared.length, 'a face of copy 0 and the same face of copy 1 are both in view').toBeGreaterThan(0)

  const pick = async (at: { x: number; y: number }) => {
    if (mode === 'tablet') {
      await sendPointer(page, [{ phase: 'down', kind: 'pen', id: 10, x: at.x, y: at.y }])
      await sendPointer(page, [{ phase: 'up', kind: 'pen', id: 10, x: at.x, y: at.y, pressure: 0 }])
    } else {
      await page.mouse.click(canvas.x + at.x, canvas.y + at.y)
    }
  }
  if (mode === 'tablet') await page.getByTestId('selection-multi').click()
  const readout = page.getByTestId('measure-readout')
  let found: number | null = null
  const seen: string[] = []
  for (const face of shared) {
    await pick(f0.get(face)!)
    await pick(f1.get(face)!)
    await expect(page.getByTestId('selection-count')).toHaveText('2 faces')
    await expect(page.getByTestId('measure-title')).toHaveText('Measurement')
    await expect(readout).not.toHaveAttribute('aria-busy', 'true')
    const rows = await page.getByTestId('measure-row').evaluateAll((els) => els.map((e) => [e.querySelector('dt')?.textContent ?? '', e.querySelector('dd')?.textContent ?? '']))
    seen.push(`face ${face}: ${rows.map((r) => r.join(' ')).join('; ')}`)
    const min = rows.find((r) => r[0] === 'Minimum distance')
    if (min) expect(parseFloat(min[1]!)).toBeLessThanOrEqual(spacing + 0.01)
    for (const [label, value] of rows) {
      if (SPACING_ROWS.includes(label!) && Math.abs(parseFloat(value!) - spacing) <= 0.01) found = parseFloat(value!)
    }
    await page.getByTestId('selection-clear').click()
    await expect(readout).toHaveCount(0)
    if (found !== null) break
  }
  expect(found, `a distance row equals the spacing ${spacing} mm; the readouts were: ${seen.join(' | ')}`).not.toBeNull()
  expect(Math.abs(found! - spacing)).toBeLessThanOrEqual(0.01)
}
