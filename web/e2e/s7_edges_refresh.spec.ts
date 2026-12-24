import { expect, test } from '@playwright/test'
import type { Page } from '@playwright/test'
import { openApp } from './support/app.ts'
import { closeAll, idOf } from './support/docs.ts'
import { sendPointer } from './support/pointer.ts'
import type { Point } from './support/pointer.ts'
import { openNewSketch, screenOf, settledSketch, uvAt } from './support/sketch.ts'

// FS-78: the model edges Use edge picks from follow the model. The list came once, with sketch.opened. When the Part Studio was
// edited while the sketch stayed open (here by another client, through the edit route), its edges were renumbered and the next
// tap was refused: "picks[0].index: part ... has edges: it has 3 (got 7, the first is 1)". The server now sends sketch.frame
// after every rebuild and the client takes the new list. Nothing is saved: the Document is closed and its edits dropped.

test.afterEach(async ({ page }) => closeAll(page.request))

type Msg = Record<string, unknown>
type Edge = { pick: { part: string; index: number }; points: [number, number][]; height: number }

function wire(page: Page) {
  const sent: Msg[] = []
  const got: Msg[] = []
  const take = (payload: string | Buffer, into: Msg[]) => {
    if (typeof payload !== 'string') return
    try {
      const m = JSON.parse(payload) as Msg
      const about = m['type'] === 'error' ? m['for'] : m['type']
      if (typeof about === 'string' && about.startsWith('sketch.')) into.push(m)
    } catch {
      // not JSON
    }
  }
  page.on('websocket', (ws) => {
    ws.on('framesent', (f) => take(f.payload, sent))
    ws.on('framereceived', (f) => take(f.payload, got))
  })
  return { sent, got }
}

/** The screen position of a sketch point (u, v in mm). */
async function screenFor(page: Page, u: number, v: number): Promise<Point> {
  const o = await screenOf(page, 'point', 'origin')
  const a = (await uvAt(page, o.x + 100, o.y))!
  const b = (await uvAt(page, o.x, o.y + 100))!
  const m = [
    [a[0] / 100, b[0] / 100],
    [a[1] / 100, b[1] / 100],
  ]
  const det = m[0]![0]! * m[1]![1]! - m[0]![1]! * m[1]![0]!
  return { x: o.x + (m[1]![1]! * u - m[0]![1]! * v) / det, y: o.y + (-m[1]![0]! * u + m[0]![0]! * v) / det }
}

const same = (a: Edge, b: Edge) => a.points.length === b.points.length && a.points.every((p, i) => Math.hypot(p[0] - b.points[i]![0], p[1] - b.points[i]![1]) < 1e-6)
const lines = (page: Page) => page.locator('.sketch-layer path[data-kind="line"]').count()

test('Use edge after the model changed under the open sketch: the tap sends a pick from the new edge list and it is taken', async ({ page }) => {
  const w = wire(page)
  await openApp(page)
  await openNewSketch(page, 'Top')
  await page.locator('.tool-strip').getByRole('button', { name: /^Draw/ }).click()
  await page.locator('.group-row[data-tool="use_edge"]').click()
  await settledSketch(page)
  const opened = w.got.find((m) => m['type'] === 'sketch.opened')!
  const old = opened['edges'] as Edge[]

  // another client deletes the slot cut and the chamfer: the part has fewer edges, under other numbers
  const doc = await idOf(page.request, 'Bracket')
  const res = await page.request.post(`/documents/${doc}/tabs/T1/edit`, { data: { op: 'delete_features', ids: ['F7', 'F8'] } })
  expect(res.ok()).toBe(true)
  await expect.poll(() => w.got.find((m) => m['type'] === 'sketch.frame')).toBeDefined()
  const frame = w.got.find((m) => m['type'] === 'sketch.frame')!
  const now = frame['edges'] as Edge[]
  expect(frame['revision']).not.toBe(opened['revision'])
  expect(now.length).toBeLessThan(old.length)
  // the sketch is still open with Use edge on
  await expect(page.locator('[data-strip="sketch"]')).toBeVisible()

  // a straight edge in the plane that is where it was, under another number
  const e = now.find((n) => n.height < 1e-9 && n.points.length === 2 && old.some((o) => same(o, n) && o.pick.index !== n.pick.index))
  expect(e, 'an edge the edit renumbered').toBeDefined()
  const at = await screenFor(page, (e!.points[0]![0] + e!.points[1]![0]) / 2, (e!.points[0]![1] + e!.points[1]![1]) / 2)
  const before = await lines(page)
  await sendPointer(page, [
    { phase: 'down', kind: 'pen', id: 10, x: at.x - 3, y: at.y },
    { phase: 'move', kind: 'pen', id: 10, ...at },
  ])
  await expect(page.locator('.sketch-layer g[data-preview="edge"]')).toBeAttached()
  await sendPointer(page, [{ phase: 'up', kind: 'pen', id: 10, ...at, pressure: 0 }])
  await expect.poll(() => w.sent.find((m) => m['type'] === 'sketch.use_edge')).toBeDefined()
  const use = w.sent.find((m) => m['type'] === 'sketch.use_edge')!
  // edges that overlap in the plane's view share the tap: the pick is one of those listed now, stamped with their revision
  expect(now.map((x) => x.pick)).toContainEqual(use['pick'])
  expect(use['revision']).toBe(frame['revision'])
  await expect.poll(() => lines(page)).toBeGreaterThan(before)
  expect(w.got.filter((m) => m['type'] === 'error')).toEqual([])
  await expect(page.getByTestId('sketch-error')).toHaveCount(0)
  await page.getByTestId('sketch-cancel').click()
})
