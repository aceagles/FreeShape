import type { Page } from '@playwright/test'
import { expect, test } from '@playwright/test'
import { openApp } from './support/app.ts'
import { chooseWithRing, place, screenFor } from './support/draw.ts'
import { closeAll } from './support/docs.ts'
import { emptySpot, faceSpots } from './support/pick.ts'
import type { Point } from './support/pointer.ts'
import { openNewSketch, readSketch } from './support/sketch.ts'
import { readViewport } from './support/viewport.ts'

// Pen hover (cards I1.2 to I1.4, ADR 0018), in the real client against `freeshape serve` (Tablet mode, WebKit): a pen held
// above a face shows it as the Aim (the pre-selection), the hover ending takes the Aim away, and with the Line tool on a pen
// held above the sketch shows the band to the point placed. The pen is a synthetic PointerEvent with pointerType 'pen' and
// buttons 0 (WebKit under Playwright has no pen device). A hover reaches the handler on the next animation frame and ends
// by itself 250 ms after the last move (HOVER_IDLE_MS), so every sample here is taken in the page, a few frames after a
// fresh move, and polled.

test.afterEach(async ({ page }) => closeAll(page.request))

const PEN = 10

/** What the page-side kit offers: pen events on the view's canvas, and waiting for frames. */
interface PenKit {
  /** A pen move with no buttons down (a hover sample) at (x, y), CSS pixels from the canvas's top left. */
  hover(x: number, y: number): void
  /** The pen leaves the view (out of range, or off the canvas) at (x, y). */
  leave(x: number, y: number): void
  frames(n: number): Promise<void>
}
type KitWindow = Window & { __penKit?: PenKit }

/** Puts the kit on the page; the events are built as `sendPointer` builds a pen's, with buttons 0 and pressure 0. */
async function installKit(page: Page): Promise<void> {
  await page.evaluate((id) => {
    const canvas = () => document.querySelector('[data-region="viewport"] canvas') as HTMLCanvasElement
    const send = (type: string, x: number, y: number, bubbles: boolean): void => {
      const c = canvas()
      const r = c.getBoundingClientRect()
      c.dispatchEvent(
        new PointerEvent(type, {
          bubbles,
          cancelable: true,
          composed: true,
          pointerId: id,
          pointerType: 'pen',
          isPrimary: true,
          clientX: r.left + x,
          clientY: r.top + y,
          button: -1,
          buttons: 0,
          pressure: 0,
        }),
      )
    }
    ;(window as KitWindow).__penKit = {
      hover: (x, y) => send('pointermove', x, y, true),
      // pointerleave does not bubble; the pointer module listens on the canvas itself
      leave: (x, y) => send('pointerleave', x, y, false),
      frames: (n) => new Promise<void>((done) => {
        const step = (left: number): void => void (left <= 0 ? done() : requestAnimationFrame(() => step(left - 1)))
        step(n)
      }),
    }
  }, PEN)
}

type Aimed = { kind: string; index: number } | null

/** A hover move at `at`, three frames, then the Aim: well inside the 250 ms a hover lasts with no move. */
const aimedUnderHover = (page: Page, at: Point): Promise<Aimed> =>
  page.evaluate(async (p) => {
    const kit = (window as KitWindow).__penKit!
    kit.hover(p.x, p.y)
    await kit.frames(3)
    const a = window.__freeshapeViewport!.selection.aimed
    return a ? { kind: a.kind, index: a.index } : null
  }, at)

/** A hover move at `at` until it shows, then the pen leaves: the Aim just before the leave and straight after it (no frame between). */
const aimedAroundLeave = (page: Page, at: Point): Promise<{ before: Aimed; after: Aimed }> =>
  page.evaluate(async (p) => {
    const kit = (window as KitWindow).__penKit!
    const read = (): Aimed => {
      const a = window.__freeshapeViewport!.selection.aimed
      return a ? { kind: a.kind, index: a.index } : null
    }
    kit.hover(p.x, p.y)
    await kit.frames(3)
    const before = read()
    kit.leave(p.x, p.y)
    return { before, after: read() }
  }, at)

/** One hover move, then the time (ms) from it until the Aim clears by itself; -1 if it never showed, or is still there after 3 s. */
const idleClear = (page: Page, at: Point): Promise<number> =>
  page.evaluate(async (p) => {
    const kit = (window as KitWindow).__penKit!
    const t0 = performance.now()
    kit.hover(p.x, p.y)
    let shown = false
    while (performance.now() - t0 < 3000) {
      await kit.frames(1)
      const on = window.__freeshapeViewport!.selection.aimed !== null
      if (on) shown = true
      else if (shown) return performance.now() - t0
    }
    return -1
  }, at)

test('Part Studio: a pen held above a face shows it as the Aim; the pen leaving clears it at once, and so do 250 ms with no move', async ({ page, request }) => {
  await openApp(page)
  await expect.poll(() => page.getByTestId('shell').getAttribute('data-mode')).toBe('tablet')
  await installKit(page)
  const [face] = await faceSpots(page, request, 'pen')
  expect(face).toBeDefined()
  const empty = await emptySpot(page, 'pen')
  expect((await readViewport(page)).selection.aimed).toBeNull()

  // (a) the hover over a face Aims at that face, and selects nothing
  await expect.poll(() => aimedUnderHover(page, face!)).toEqual({ kind: 'face', index: face!.face })
  expect((await readViewport(page)).selection.count).toBe(0)
  // over empty space it Aims at nothing
  await expect.poll(() => aimedUnderHover(page, empty)).toBeNull()

  // (b) the pen leaves: the Aim goes in the same task, long before the idle timer could end it
  await expect(async () => {
    expect(await aimedAroundLeave(page, face!)).toEqual({ before: { kind: 'face', index: face!.face }, after: null })
  }).toPass()
  // and stays gone: nothing comes back on a later frame
  await page.evaluate(() => (window as KitWindow).__penKit!.frames(3))
  expect((await readViewport(page)).selection.aimed).toBeNull()

  // the fallback: a hover with no move after it ends on its own, no sooner than HOVER_IDLE_MS
  await expect(async () => {
    const ms = await idleClear(page, face!)
    expect(ms).toBeGreaterThanOrEqual(240)
    expect(ms).toBeLessThan(2000)
  }).toPass()
  expect((await readViewport(page)).selection.count).toBe(0)
})

/** A hover move at `at`, three frames, then how many band paths the drawing layer shows. */
const bandsUnderHover = (page: Page, at: Point): Promise<number> =>
  page.evaluate(async (p) => {
    const kit = (window as KitWindow).__penKit!
    kit.hover(p.x, p.y)
    await kit.frames(3)
    return document.querySelectorAll('[data-kind="band"]').length
  }, at)

/** A hover move at `at` until the band shows, then the pen leaves: the band paths before the leave and two frames after it. */
const bandsAroundLeave = (page: Page, at: Point): Promise<{ before: number; after: number }> =>
  page.evaluate(async (p) => {
    const kit = (window as KitWindow).__penKit!
    const count = () => document.querySelectorAll('[data-kind="band"]').length
    kit.hover(p.x, p.y)
    await kit.frames(3)
    const before = count()
    kit.leave(p.x, p.y)
    await kit.frames(2)
    return { before, after: count() }
  }, at)

test('sketch: with the Line tool on and a first point placed, a pen held above the sketch shows the band; the pen leaving takes it away and keeps the point', async ({ page }) => {
  await openApp(page)
  await openNewSketch(page, 'Top')
  await installKit(page)
  await chooseWithRing(page, 'line')
  await expect.poll(async () => (await readSketch(page)).draw.tool).toBe('line')
  const a = await screenFor(page, -30, 10)
  const b = await screenFor(page, 20, 30)
  await place(page, a)
  await expect.poll(async () => (await readSketch(page)).draw.picks).toHaveLength(1)
  // the lift placed the point and dropped the aim: no band until something aims again
  await expect(page.locator('[data-kind="band"]')).toHaveCount(0)

  // (c) the hover aims the tool: the band runs from the point placed to the pen
  await expect.poll(() => bandsUnderHover(page, b)).toBeGreaterThan(0)

  // the pen leaves: the band is gone two frames later, long before the idle timer could take it
  await expect(async () => {
    expect(await bandsAroundLeave(page, b)).toEqual({ before: 1, after: 0 })
  }).toPass()
  // the point placed stays, the tool stays on and no line was made
  await expect(page.locator('[data-kind="band"]')).toHaveCount(0)
  const after = await readSketch(page)
  expect(after.draw.aim).toBeNull()
  expect(after.draw.picks).toHaveLength(1)
  expect(after.draw.tool).toBe('line')
  expect(after.stats.lines).toBe(0)
})
