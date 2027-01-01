import { expect, test } from '@playwright/test'
import type { Page } from '@playwright/test'
import { openApp } from './support/app.ts'
import { delaySocket } from './support/delay.ts'
import { closeAll } from './support/docs.ts'
import { chooseWithRing, place, screenFor } from './support/draw.ts'
import { fingerTap } from './support/pointer.ts'
import type { Point } from './support/pointer.ts'
import { openNewSketch, openSketchFeature, pickSketchAt, readSketch, screenOf, settledSketch } from './support/sketch.ts'
import { viewCanvas } from './support/viewport.ts'

// Browser Parity S5, drag prediction (card I5.1) against `freeshape serve` with a 150 ms round trip added to the socket: the
// drawing keeps up with the pen on every frame, though each answer is some ten frames late. Nothing is committed.

const ROUND_TRIP = 150

test.beforeEach(async ({ page }) => void (await delaySocket(page, ROUND_TRIP)))
test.afterEach(async ({ page }) => closeAll(page.request))

interface Frame {
  /** Where the pen was last when this frame was drawn. */
  pen: Point
  /** Where the watched points are drawn. */
  at: Record<string, Point>
}

/**
 * A pen drag from `from` paced by the page's frames: one move of (dx, dy) px in each of `moves` frames, then the lift.
 * Every frame is read after the view has drawn it. The first entry is the drawing before the first move.
 */
async function penByFrames(page: Page, from: Point, step: Point, moves: number, watch: string[]): Promise<Frame[]> {
  const box = (await viewCanvas(page).boundingBox())!
  return page.evaluate(
    async ({ from, step, moves, watch, left, top }) => {
      const canvas = document.querySelector('[data-region="viewport"] canvas') as HTMLCanvasElement
      const nextFrame = () => new Promise<void>((r) => requestAnimationFrame(() => r()))
      const fire = (type: string, p: { x: number; y: number }, pressure: number) =>
        canvas.dispatchEvent(
          new PointerEvent(type, { bubbles: true, cancelable: true, composed: true, pointerId: 10, pointerType: 'pen', isPrimary: true, clientX: left + p.x, clientY: top + p.y, button: type === 'pointermove' ? -1 : 0, buttons: pressure > 0 ? 1 : 0, pressure }),
        )
      const frames: Frame[] = []
      const read = (pen: { x: number; y: number }) => {
        const at = Object.fromEntries(
          watch.map((id) => {
            const p = window.__freeshapeViewport!.sketch!.screenOf('point', id)!
            return [id, { x: p.x, y: p.y }]
          }),
        )
        frames.push({ pen, at })
      }
      let pen = { ...from }
      fire('pointerdown', pen, 0.5)
      await nextFrame()
      read(pen)
      for (let i = 1; i <= moves; i++) {
        pen = { x: from.x + step.x * i, y: from.y + step.y * i }
        fire('pointermove', pen, 0.5)
        // the move asked the view for its frame before this does, so the view has drawn when this runs
        await nextFrame()
        read(pen)
      }
      fire('pointerup', pen, 0)
      return frames
    },
    { from, step, moves, watch, left: box.x, top: box.y },
  )
}

/** The round trips of the drag's answers, as the connection measured and posted them when the drag ended. */
function dragTrips(page: Page): Promise<number[]> {
  return page
    .waitForRequest((r) => r.url().includes('/diagnostics/drag') && r.method() === 'POST')
    .then((r) => (r.postDataJSON() as { samples: { rtt_ms: number }[] }).samples.map((s) => s.rtt_ms))
}

const dist = (a: Point, b: Point): number => Math.hypot(a.x - b.x, a.y - b.y)

test('a pen drag of a rectangle corner moves the drawn corner on every frame, with the answers 150 ms away', async ({ page }) => {
  await openApp(page)
  await openNewSketch(page, 'Top')
  await chooseWithRing(page, 'rectangle')
  await place(page, await screenFor(page, -30, -10))
  await place(page, await screenFor(page, -10, 10))
  await expect.poll(async () => (await readSketch(page)).stats.lines).toBe(4)
  await page.locator('[data-tool="select"]').click()
  await expect.poll(async () => (await readSketch(page)).draw.tool).toBe('select')
  await settledSketch(page)

  const placed = await screenFor(page, -10, 10)
  const corner = (await pickSketchAt(page, placed.x, placed.y, 'pen'))!.id
  const from = await screenOf(page, 'point', corner)
  const trips = dragTrips(page)
  const frames = await penByFrames(page, from, { x: 2.5, y: -7 / 4 }, 90, [corner])

  // the delay was in force, and the drag lasted far longer than it
  const ms = await trips
  expect(ms.length).toBeGreaterThan(3)
  expect(Math.min(...ms)).toBeGreaterThanOrEqual(ROUND_TRIP)

  // a pen drags once it has gone 6 px, so the first moves are still an Aim
  const first = frames.findIndex((f) => dist(f.pen, from) > 6)
  expect(first).toBeGreaterThan(0)
  const still = frames.flatMap((f, i) => (i >= first && dist(f.at[corner]!, frames[i - 1]!.at[corner]!) < 1 ? [i] : []))
  expect(still).toEqual([])
})

test('a corner only the server can solve stays square in every frame, and keeps up with the pen once the server has spoken', async ({ page }) => {
  // the Bracket profile without its 60 mm dimension (as in s7_drag_square): p2 is free along x only, p3 stands above it
  await openApp(page)
  await openSketchFeature(page, 'Bracket profile')
  await settledSketch(page)
  const labels = (await readSketch(page)).stats.labels
  await fingerTap(page, await screenOf(page, 'dimension', 'k19'))
  await expect.poll(async () => (await readSketch(page)).selected).toEqual([{ kind: 'dimension', id: 'k19' }])
  await page.locator('[data-tool="delete"]').click()
  await expect.poll(async () => (await readSketch(page)).stats.labels).toBe(labels - 1)
  await settledSketch(page)

  const from = await screenOf(page, 'point', 'p2')
  const trips = dragTrips(page)
  const frames = await penByFrames(page, from, { x: 1.5, y: 1 }, 90, ['p2', 'p3'])
  expect(Math.min(...(await trips))).toBeGreaterThanOrEqual(ROUND_TRIP)

  const start = frames[0]!.at
  const off = frames.map(({ at }) => Math.max(Math.abs(at['p2']!.y - start['p2']!.y), Math.abs(at['p3']!.x - at['p2']!.x - (start['p3']!.x - start['p2']!.x))))
  expect(Math.max(...off)).toBeLessThan(0.5)
  // it stands still until the drag is begun, one round trip in, and from then on is under the pen in x in every frame
  const go = frames.findIndex(({ at }) => at['p2']!.x - start['p2']!.x > 1)
  expect(go).toBeGreaterThan(0)
  expect(go).toBeLessThan(frames.length - 30)
  const behind = frames.slice(go).map((f) => Math.abs(f.at['p2']!.x - f.pen.x))
  expect(Math.max(...behind)).toBeLessThan(1)
})
