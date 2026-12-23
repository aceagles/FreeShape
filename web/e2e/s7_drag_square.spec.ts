import { expect, test } from '@playwright/test'
import type { Page } from '@playwright/test'
import { openApp } from './support/app.ts'
import { closeAll } from './support/docs.ts'
import { fingerDrag, fingerTap, mouseDrag, penStroke } from './support/pointer.ts'
import { handleOf, openSketchFeature, readSketch, screenOf, settledSketch } from './support/sketch.ts'

// FS-78: what is on screen during a drag, frame by frame, against `freeshape serve`. The Bracket profile with its 60 mm
// dimension deleted: p2 is free along x only, and p3 stands straight above it. Between the server's answers p2 used to
// be drawn at the pointer with the rest of the sketch back where the drag began. Nothing is committed.

test.afterEach(async ({ page }) => closeAll(page.request))

interface Frame {
  p2: { x: number; y: number }
  p3: { x: number; y: number }
}

async function openFreed(page: Page): Promise<void> {
  await openApp(page)
  await openSketchFeature(page, 'Bracket profile')
  await settledSketch(page)
  const before = (await readSketch(page)).stats.labels
  await fingerTap(page, await screenOf(page, 'dimension', 'k19'))
  await expect.poll(async () => (await readSketch(page)).selected).toEqual([{ kind: 'dimension', id: 'k19' }])
  await page.locator('[data-tool="delete"]').click()
  await expect.poll(async () => (await readSketch(page)).stats.labels).toBe(before - 1)
  await settledSketch(page)
}

/** Every frame drawn while `gesture` runs, and until the sketch has come to rest at `atRest`. */
async function framesOf(page: Page, gesture: () => Promise<void>, atRest: () => Promise<void>): Promise<Frame[]> {
  await page.evaluate(() => {
    const w = window as unknown as { __frames: unknown[]; __watch: boolean }
    w.__frames = []
    w.__watch = true
    const look = () => {
      const s = window.__freeshapeViewport?.sketch
      const at = (id: string) => {
        const p = s?.screenOf('point', id)
        return p ? { x: p.x, y: p.y } : null
      }
      const f = { p2: at('p2'), p3: at('p3') }
      if (f.p2 && f.p3) w.__frames.push(f)
      if (w.__watch) requestAnimationFrame(look)
    }
    requestAnimationFrame(look)
  })
  await gesture()
  await atRest()
  return page.evaluate(() => {
    const w = window as unknown as { __frames: Frame[]; __watch: boolean }
    w.__watch = false
    return w.__frames
  })
}

function expectSquare(frames: Frame[], start: Frame): void {
  expect(new Set(frames.map((f) => f.p2.x.toFixed(2))).size).toBeGreaterThan(3) // it was seen moving
  const off = frames.map((f) => Math.max(Math.abs(f.p2.y - start.p2.y), Math.abs(f.p3.x - f.p2.x - (start.p3.x - start.p2.x))))
  expect(Math.max(...off)).toBeLessThan(0.5)
  // the pointer only goes right: no frame goes back towards the start
  const back = frames.map((f, i) => (i === 0 ? 0 : frames[i - 1]!.p2.x - f.p2.x))
  expect(Math.max(...back)).toBeLessThan(0.5)
}

for (const how of ['pen', 'mouse', 'finger'] as const) {
  test(`dragging a corner by ${how} keeps its lines square in every frame and never goes back`, async ({ page }) => {
    await openFreed(page)
    let from = await screenOf(page, 'point', 'p2')
    if (how === 'finger') {
      await fingerTap(page, from)
      await expect.poll(() => handleOf(page, 'point', 'p2')).not.toBeNull()
      from = (await handleOf(page, 'point', 'p2'))!
    }
    const start: Frame = { p2: await screenOf(page, 'point', 'p2'), p3: await screenOf(page, 'point', 'p3') }
    const to = { x: from.x + 90, y: from.y + 60 }
    const go = { pen: () => penStroke(page, from, to, { moves: 60 }), mouse: () => mouseDrag(page, 0, from, to, { moves: 60 }), finger: () => fingerDrag(page, from, to, { moves: 60 }) }
    const frames = await framesOf(page, go[how], () => expect.poll(async () => Math.abs((await screenOf(page, 'point', 'p2')).x - start.p2.x - 90)).toBeLessThan(0.5))
    expectSquare(frames, start)
  })
}
