import type { Page } from '@playwright/test'
import { expect, test } from '@playwright/test'
import { openApp } from './support/app.ts'
import { closeAll } from './support/docs.ts'
import { PEN, place, screenFor } from './support/draw.ts'
import { sendPointer } from './support/pointer.ts'
import { offsetHandleOf, openNewSketch, settledSketch } from './support/sketch.ts'

// Browser Parity P3, card I3.7: Extend lengthens the end of a line nearer the pen to the next curve (see the last test).
// Browser Parity P3, card I3.6: Offset in the sketch's Draw group. The pen picks a curve (Aim highlights its chain), the distance is
// typed on the pad or dragged on the Drag handle, Both sides copies to either side, and Enter sends sketch.offset. A new sketch on
// Top is drawn in and never committed, so the spec shares the served copy with the other p3 specs. Tablet mode (1024 x 768, touch).

test.afterEach(async ({ page }) => closeAll(page.request))

type Msg = Record<string, unknown>
/** The sketch messages the page sends and the server answers, as the socket carries them. */
function wire(page: Page): { sent: Msg[]; got: Msg[] } {
  const sent: Msg[] = []
  const got: Msg[] = []
  const take = (payload: string | Buffer, into: Msg[]) => {
    if (typeof payload !== 'string') return
    try {
      const m = JSON.parse(payload) as Msg
      if (typeof m['type'] === 'string' && m['type'].startsWith('sketch.')) into.push(m)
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

/** The offset dimensions of the last sketch.changed that made one: their values. */
function offsetValues(got: Msg[]): number[] {
  const m = [...got].reverse().find((x) => x['type'] === 'sketch.changed' && typeof (x['made'] as Msg | undefined)?.['constraint'] === 'string')
  const cs = ((m?.['sketch'] as { constraints?: { type: string; value?: number }[] } | undefined)?.constraints ?? []).filter((c) => c.type === 'offset')
  return cs.map((c) => c.value ?? NaN)
}

/** Choose a Draw-group tool from the tablet strip. */
async function choose(page: Page, name: RegExp): Promise<void> {
  await page.locator('.tool-strip').getByRole('button', { name: /^Draw/ }).click()
  await page.getByRole('menu', { name: 'Draw' }).getByRole('menuitem', { name }).click()
}

/** A 20 x 12 rectangle with its bottom left at (-30, -6), drawn with the pen. */
async function rectangle(page: Page): Promise<void> {
  await choose(page, /^Rectangle/)
  await place(page, await screenFor(page, -30, -6))
  await place(page, await screenFor(page, -10, 6))
  await expect.poll(async () => (await settledSketch(page)).stats.lines).toBe(4)
}

const stat = async (page: Page) => {
  const { stats } = await settledSketch(page)
  return { lines: stats.lines, regions: stats.regions }
}

const down = (p: { x: number; y: number }) => ({ phase: 'down' as const, kind: 'pen' as const, id: PEN, ...p })
const move = (p: { x: number; y: number }) => ({ phase: 'move' as const, kind: 'pen' as const, id: PEN, ...p })
const up = (p: { x: number; y: number }) => ({ phase: 'up' as const, kind: 'pen' as const, id: PEN, ...p, pressure: 0 })

test('offsetting a rectangle by 2 on the pad adds 4 lines, a region and an offset dimension of 2', async ({ page }) => {
  const w = wire(page)
  await openApp(page)
  await openNewSketch(page, 'Top')
  await rectangle(page)
  const before = await stat(page)

  await choose(page, /^Offset/)
  await expect(page.getByTestId('offset-hint')).toBeVisible()
  // the Aim marks the whole chain before the lift
  const side = await screenFor(page, -20, -6)
  await sendPointer(page, [down(side), move(side)])
  await expect(page.locator('g[data-preview="offset"] path[data-part="chain"]')).toBeAttached()
  await sendPointer(page, [up(side)])

  // the pick opens the pad on a distance and draws the copy; the handle sits on it
  await expect(page.getByRole('dialog', { name: 'Offset' })).toBeVisible()
  await expect(page.locator('.pad-field-label')).toHaveText('Distance')
  await expect(page.locator('g[data-preview="offset"] path[data-part="copies"]')).toBeAttached()
  await expect.poll(() => offsetHandleOf(page)).not.toBeNull()
  await page.keyboard.type('2')
  await page.keyboard.press('Enter')

  await expect.poll(() => w.sent.find((m) => m['type'] === 'sketch.offset')).toEqual(expect.objectContaining({ type: 'sketch.offset', distance: 2, both: false }))
  await expect.poll(() => stat(page)).toEqual({ lines: before.lines + 4, regions: before.regions + 1 })
  // the one offset dimension that holds the copy to the rectangle is 2
  await expect.poll(() => offsetValues(w.got)).toEqual([2])
  // and the sketch draws it as a label, "2 mm", beside the copy (card I3.14)
  await expect(page.locator('g[data-kind="dimension"] text', { hasText: '2 mm' })).toHaveCount(1)
  // the pad is gone and the tool stays on for the next pick
  await expect(page.getByTestId('pad')).toHaveCount(0)
  await expect(page.getByTestId('offset-hint')).toBeVisible()
  await page.getByTestId('sketch-cancel').click()
})

test('the Drag handle moves the copy with the pen, Both sides copies to either side, and a distance too large is refused in words', async ({ page }) => {
  const w = wire(page)
  await openApp(page)
  await openNewSketch(page, 'Top')
  await rectangle(page)
  const before = await stat(page)

  await choose(page, /^Offset/)
  await place(page, await screenFor(page, -20, -6))
  await expect(page.getByRole('dialog', { name: 'Offset' })).toBeVisible()
  const h = (await offsetHandleOf(page))!
  expect(h).not.toBeNull()

  // the pen on the handle drags the copy: the pad shows a different distance once the pen lifts
  const shown = () => page.getByTestId('pad-field').innerText()
  const first = await shown()
  const to = { x: h.x, y: h.y + 24 }
  await sendPointer(page, [down(h), move({ x: h.x, y: h.y + 8 }), move(to), up(to)])
  await expect.poll(shown).not.toBe(first)

  // Both sides is a toggle on the pad
  const both = page.getByRole('switch', { name: 'Both sides' })
  await expect(both).toHaveAttribute('aria-checked', 'false')
  await both.click()
  await expect(both).toHaveAttribute('aria-checked', 'true')

  // 2 mm on both sides: four lines on each, two outlines
  await page.keyboard.type('2')
  await page.keyboard.press('Enter')
  await expect.poll(() => w.sent.find((m) => m['type'] === 'sketch.offset')).toEqual(expect.objectContaining({ distance: 2, both: true }))
  await expect.poll(() => stat(page)).toEqual({ lines: before.lines + 8, regions: before.regions + 2 })
  await expect.poll(() => offsetValues(w.got)).toEqual([2])

  // a distance the shape cannot take stays on the pad in the server's words
  await place(page, await screenFor(page, -20, -6))
  await expect(page.getByRole('dialog', { name: 'Offset' })).toBeVisible()
  await page.keyboard.type('-500')
  await page.keyboard.press('Enter')
  await expect(page.getByTestId('offset-refusal')).toBeVisible()
  await expect(page.getByTestId('pad')).toBeVisible()
  await page.getByTestId('pad').getByRole('button', { name: 'Cancel', exact: true }).click()
  await expect(page.getByTestId('pad')).toHaveCount(0)
  await page.getByTestId('sketch-cancel').click()
})

test('Extend: aiming near one end of a line marks that end, and the lift on it puts the end on the crossing line', async ({ page }) => {
  const w = wire(page)
  await openApp(page)
  await openNewSketch(page, 'Top')

  // a vertical line at u = 0 to reach, and a horizontal one from -30 to -12 that stops short of it
  await choose(page, /^Line$/)
  await place(page, await screenFor(page, 0, -10))
  await place(page, await screenFor(page, 0, 10))
  // Esc ends the chain, so the next point starts a line of its own
  await page.keyboard.press('Escape')
  await expect.poll(async () => (await settledSketch(page)).stats.lines).toBe(1)
  await place(page, await screenFor(page, -30, 0))
  await place(page, await screenFor(page, -12, 0))
  await expect.poll(async () => (await settledSketch(page)).stats.lines).toBe(2)

  await choose(page, /^Extend/)
  await expect(page.getByTestId('extend-hint')).toBeVisible()
  // the Aim near the right end marks the stretch next to it before the lift
  const near = await screenFor(page, -15, 0)
  await sendPointer(page, [down(near), move(near)])
  await expect(page.locator('g[data-preview="extend"]')).toBeAttached()
  await sendPointer(page, [up(near)])

  await expect.poll(() => w.sent.find((m) => m['type'] === 'sketch.extend')).toEqual(expect.objectContaining({ type: 'sketch.extend', end: 'p2' }))
  const made = () => [...w.got].reverse().find((m) => m['type'] === 'sketch.changed' && (m['made'] as Msg | undefined)?.['to'] !== undefined)?.['made'] as { to: [number, number]; from: [number, number] } | undefined
  await expect.poll(() => made()?.to[0]).toBeCloseTo(0, 3)
  expect(made()!.to[1]).toBeCloseTo(0, 3)
  expect(made()!.from[0]).toBeCloseTo(-12, 3)
  await expect(page.locator('g[data-preview="extend"]')).toHaveCount(0)

  // the end now lies on the vertical line, so there is nothing further to reach: the server refuses and the tool says so
  await place(page, await screenFor(page, -5, 0))
  await expect(page.getByTestId('extend-hint')).toContainText(/nothing lies beyond/)
  await page.getByTestId('sketch-cancel').click()
})
