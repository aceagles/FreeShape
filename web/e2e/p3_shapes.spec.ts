import type { Page } from '@playwright/test'
import { expect, test } from '@playwright/test'
import { openApp } from './support/app.ts'
import { closeAll } from './support/docs.ts'
import { PEN, place, screenFor } from './support/draw.ts'
import { desktopMode } from './support/mode.ts'
import { sendPointer } from './support/pointer.ts'
import type { Point } from './support/pointer.ts'
import { openNewSketch, settledSketch } from './support/sketch.ts'

// Browser Parity P3, cards I3.3 and I3.4 (the Slot and the Ellipse at the end): the Center arc and the Polygon in the sketch's Draw group, drawn with the pen (an Aim while it
// is down, a Commit when it lifts). The arc's sweep follows the pen's turn round the centre; the polygon's sides and mode are on
// a small panel with the pad. A new sketch on Top is drawn in and never committed, so the spec shares the served copy with the
// other p3 specs. Tablet mode (1024 x 768, touch) first, then Desktop mode with the mouse's toolbar.

test.afterEach(async ({ page }) => closeAll(page.request))

const strip = (page: Page) => page.locator('.tool-strip')

/** Choose a Draw-group tool from the tablet strip. */
async function choose(page: Page, name: RegExp): Promise<void> {
  await strip(page).getByRole('button', { name: /^Draw/ }).click()
  await page.getByRole('menu', { name: 'Draw' }).getByRole('menuitem', { name }).click()
}

const down = (p: Point) => ({ phase: 'down' as const, kind: 'pen' as const, id: PEN, ...p })
const move = (p: Point) => ({ phase: 'move' as const, kind: 'pen' as const, id: PEN, ...p })
const up = (p: Point) => ({ phase: 'up' as const, kind: 'pen' as const, id: PEN, ...p, pressure: 0 })

/** The pen goes down on the first of `at`, slides through the rest and lifts on the last: one Aim that turns, one Commit. */
const sweep = (page: Page, at: Point[]) => sendPointer(page, [down(at[0]!), ...at.slice(1).map(move), up(at[at.length - 1]!)])

test('with the pen a centre arc follows the pen\'s turn and a six sided polygon closes a region; both tools are on in Tablet mode', async ({ page }) => {
  await openApp(page)
  await openNewSketch(page, 'Top')
  await strip(page).getByRole('button', { name: /^Draw/ }).click()
  const menu = page.getByRole('menu', { name: 'Draw' })
  for (const name of [/^Center arc/, /^Polygon/]) await expect(menu.getByRole('menuitem', { name })).toBeEnabled()
  await expect(menu.getByRole('menuitem', { name: /^Center arc/ })).not.toHaveAttribute('aria-disabled', 'true')
  await expect(menu.getByRole('menuitem', { name: /^Polygon/ })).not.toHaveAttribute('aria-disabled', 'true')

  // the Center arc: the centre, the start, then the pen goes round the centre the long way (240 degrees) and lifts
  await menu.getByRole('menuitem', { name: /^Center arc/ }).click()
  const c = await screenFor(page, -30, 10)
  const s = await screenFor(page, -24, 10)
  await place(page, c)
  await place(page, s)
  const round = [60, 120, 180, 240].map((a) => ({ a, p: null as Point | null }))
  for (const r of round) r.p = await screenFor(page, -30 + 6 * Math.cos((r.a * Math.PI) / 180), 10 + 6 * Math.sin((r.a * Math.PI) / 180))
  await sweep(page, round.map((r) => r.p!))
  await expect.poll(async () => (await settledSketch(page)).stats.arcs).toBe(1)

  // the Polygon: its panel is in the dialog area; Sides takes a number on the pad, Mode is a choice of two
  await choose(page, /^Polygon/)
  const panel = page.getByTestId('polygon-panel')
  await expect(panel).toBeVisible()
  await expect(page.getByRole('radio', { name: 'Inscribed' })).toHaveAttribute('aria-checked', 'true')
  await panel.getByRole('button', { name: /^Sides, 6/ }).click()
  await page.getByTestId('pad').getByRole('button', { name: 'Backspace', exact: true }).click()
  await page.getByTestId('pad').getByRole('button', { name: '6', exact: true }).click()
  await page.getByTestId('pad').getByRole('button', { name: 'Enter', exact: true }).click()
  await expect(panel.getByRole('button', { name: /^Sides, 6/ })).toBeVisible()
  const pc = await screenFor(page, -18, -8)
  const pk = await screenFor(page, -12, -8)
  await place(page, pc)
  // the Aim shows the outline before the lift
  await sendPointer(page, [down(pk)])
  await expect(page.locator('[data-kind="band"]')).toHaveCount(1)
  await sendPointer(page, [up(pk)])
  await expect
    .poll(async () => {
      const { stats } = await settledSketch(page)
      return { arcs: stats.arcs, lines: stats.lines, regions: stats.regions }
    })
    .toEqual({ arcs: 1, lines: 6, regions: 1 })

  // leaving the tool takes the panel away
  await choose(page, /^Polygon/)
  await expect(panel).toHaveCount(0)
})

test('with the pen a slot is two lines and two arcs round one region, and an ellipse one entity round one region', async ({ page }) => {
  await openApp(page)
  await openNewSketch(page, 'Top')
  await strip(page).getByRole('button', { name: /^Draw/ }).click()
  const menu = page.getByRole('menu', { name: 'Draw' })
  for (const name of [/^Slot/, /^Ellipse/]) await expect(menu.getByRole('menuitem', { name })).toBeEnabled()

  // the Slot: the two end centres, then the pen goes down 3 mm from their line: the Aim shows the outline, the lift makes the slot
  await menu.getByRole('menuitem', { name: /^Slot/ }).click()
  await expect(page.getByTestId('shape-value-panel')).toBeVisible()
  await place(page, await screenFor(page, -30, 10))
  await place(page, await screenFor(page, -18, 10))
  const edge = await screenFor(page, -24, 13)
  await sendPointer(page, [down(edge)])
  await expect(page.locator('[data-kind="band"]')).toHaveCount(2)
  await sendPointer(page, [up(edge)])
  await expect
    .poll(async () => {
      const { stats } = await settledSketch(page)
      return { lines: stats.lines - stats.dashed, arcs: stats.arcs, regions: stats.regions, ellipses: stats.ellipses }
    })
    .toEqual({ lines: 2, arcs: 2, regions: 1, ellipses: 0 }) // the two sides; the centre line is construction

  // the Ellipse: the centre, the end of the major axis, then the pen 4 mm off the axis
  await choose(page, /^Ellipse/)
  await place(page, await screenFor(page, 10, -10))
  await place(page, await screenFor(page, 22, -10))
  const minor = await screenFor(page, 16, -6)
  await sendPointer(page, [down(minor)])
  await expect(page.locator('[data-kind="band"]')).toHaveCount(2)
  await sendPointer(page, [up(minor)])
  await expect
    .poll(async () => {
      const { stats } = await settledSketch(page)
      return { ellipses: stats.ellipses, regions: stats.regions }
    })
    .toEqual({ ellipses: 1, regions: 2 })

  // a width typed on the pad ends the slot at its second centre
  await choose(page, /^Slot/)
  await page.getByTestId('shape-value-panel').getByRole('button', { name: /^Width/ }).click()
  await page.getByTestId('pad').getByRole('button', { name: '4', exact: true }).click()
  await page.getByTestId('pad').getByRole('button', { name: 'Enter', exact: true }).click()
  await place(page, await screenFor(page, -30, -20))
  await place(page, await screenFor(page, -18, -20))
  await expect.poll(async () => (await settledSketch(page)).stats.regions).toBe(3)

  // leaving the tool takes the panel away
  await choose(page, /^Slot/)
  await expect(page.getByTestId('shape-value-panel')).toHaveCount(0)
})

test('five pen points and Finish give an open spline with no region; five and a Commit on the first give one closed region', async ({ page }) => {
  await openApp(page)
  await openNewSketch(page, 'Top')
  await choose(page, /^Spline/)
  const panel = page.getByTestId('spline-panel')
  await expect(panel).toBeVisible()
  await expect(panel.getByRole('button', { name: 'Finish spline' })).toBeDisabled()

  // five points, each a Commit on lift, then Finish: one open spline, nothing enclosed
  const open = [[-30, 20], [-24, 25], [-18, 20], [-12, 25], [-6, 20]]
  for (const [u, v] of open) await place(page, await screenFor(page, u!, v!))
  await expect(page.getByTestId('spline-count')).toHaveText('5')
  await expect(page.locator('[data-kind="band"]')).toHaveCount(0)
  await panel.getByRole('button', { name: 'Finish spline' }).click()
  await expect
    .poll(async () => {
      const { stats } = await settledSketch(page)
      return { splines: stats.splines, regions: stats.regions }
    })
    .toEqual({ splines: 1, regions: 0 })

  // Undo inside the tool takes back the last point
  await place(page, await screenFor(page, -30, -10))
  await place(page, await screenFor(page, -20, -5))
  await expect(page.getByTestId('spline-count')).toHaveText('2')
  await panel.getByRole('button', { name: 'Undo point' }).click()
  await expect(page.getByTestId('spline-count')).toHaveText('1')
  await panel.getByRole('button', { name: 'Undo point' }).click()
  await expect(page.getByTestId('spline-count')).toHaveText('0')

  // five points and a Commit on the first: a closed spline, one region
  const loop = [[10, 0], [20, -6], [28, 2], [22, 10], [12, 8]]
  for (const [u, v] of loop) await place(page, await screenFor(page, u!, v!))
  await place(page, await screenFor(page, 10, 0))
  await expect
    .poll(async () => {
      const { stats } = await settledSketch(page)
      return { splines: stats.splines, regions: stats.regions }
    })
    .toEqual({ splines: 2, regions: 1 })

  // leaving the tool takes the panel away
  await choose(page, /^Spline/)
  await expect(panel).toHaveCount(0)
})

// card I3.14, the gate: in an open sketch no tool of the tablet strip is disabled or says "Desktop only for now".
test('every tool of the sketch strip is on, in every group, and none carries the desktop-only note', async ({ page }) => {
  await openApp(page)
  await openNewSketch(page, 'Top')
  const note = 'Desktop only for now'
  const seen: string[] = []
  const buttons = await strip(page).locator('[data-tool]').evaluateAll((els) => els.map((e) => ({ tool: (e as HTMLElement).dataset.tool!, state: (e as HTMLElement).dataset.state ?? 'ok', text: `${e.textContent ?? ''}${e.getAttribute('title') ?? ''}` })))
  for (const b of buttons) {
    expect(b.state, `${b.tool} state`).toBe('ok')
    expect(b.text, `${b.tool} note`).not.toContain(note)
    seen.push(b.tool)
  }
  for (const g of ['Draw', 'Constrain']) {
    await strip(page).getByRole('button', { name: new RegExp(`^${g}`) }).click()
    const menu = page.getByRole('menu', { name: g })
    await expect(menu).toBeVisible()
    const rows = await menu.locator('.group-row').evaluateAll((els) => els.map((e) => ({ tool: (e as HTMLElement).dataset.tool!, state: (e as HTMLElement).dataset.state ?? 'ok', off: e.querySelector('[role="menuitem"]')?.getAttribute('aria-disabled') === 'true', text: `${e.textContent ?? ''}${e.getAttribute('title') ?? ''}` })))
    for (const r of rows) {
      expect(r, `${g}: ${r.tool}`).toMatchObject({ state: 'ok', off: false })
      expect(r.text, `${g}: ${r.tool} note`).not.toContain(note)
      seen.push(r.tool)
    }
    await page.getByTestId('strip-scrim').click({ position: { x: 900, y: 700 } })
    await expect(menu).toHaveCount(0)
  }
  for (const t of ['polygon', 'slot', 'ellipse', 'spline', 'text', 'offset', 'extend', 'insert_file', 'coincident', 'normal', 'select', 'dimension', 'construct', 'delete']) expect(seen).toContain(t)
})

test.describe('Desktop mode', () => {
  test.use({ ...desktopMode, viewport: { width: 1440, height: 900 } })

  test('Polygon, Center arc, Slot, Ellipse and Spline are enabled on the sketch toolbar and choose their tools', async ({ page }) => {
    await openApp(page)
    await openNewSketch(page, 'Top')
    const bar = page.locator('[data-strip="sketch"]')
    for (const [name, tool] of [['Polygon', 'polygon'], ['Center arc', 'arc_center'], ['Slot', 'slot'], ['Ellipse', 'ellipse'], ['Spline', 'spline']] as const) {
      const b = bar.getByRole('button', { name, exact: true })
      await expect(b).toBeEnabled()
      await b.click()
      await expect(b).toHaveAttribute('aria-pressed', 'true')
      await expect.poll(async () => (await settledSketch(page)).draw.tool).toBe(tool)
    }
  })

  // card I3.14: every button of the sketch toolbar but Undo and Redo (which follow the history) is enabled and has no note
  test('every tool of the sketch toolbar is enabled and none carries the desktop-only note', async ({ page }) => {
    await openApp(page)
    await openNewSketch(page, 'Top')
    const bar = page.locator('[data-strip="sketch"]')
    const all = await bar.locator('button[data-tool]').evaluateAll((els) => els.map((e) => ({ tool: (e as HTMLElement).dataset.tool!, state: (e as HTMLElement).dataset.state!, disabled: (e as HTMLButtonElement).disabled, title: e.getAttribute('title') ?? '' })))
    expect(all.length).toBeGreaterThan(40)
    for (const b of all.filter((x) => x.tool !== 'undo' && x.tool !== 'redo')) {
      expect(b, b.tool).toMatchObject({ state: 'ok', disabled: false })
      expect(b.title, `${b.tool} note`).not.toContain('Desktop only for now')
    }
  })
})
