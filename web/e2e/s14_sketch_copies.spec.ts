import { expect, test } from '@playwright/test'
import type { Page } from '@playwright/test'
import { closeAll, idOf, measureTab, removeDocument } from './support/docs.ts'
import { featureMenu, featureRow } from './support/features.ts'
import { place, regionSpot, screenFor } from './support/draw.ts'
import { desktopMode } from './support/mode.ts'
import { canvasCentre, fingerTap, mouseWheel, penStroke, sendPointer, twoFingers } from './support/pointer.ts'
import type { Point } from './support/pointer.ts'
import { readSketch, screenOf, settledSketch } from './support/sketch.ts'
import { readViewport, viewCanvas } from './support/viewport.ts'

// Slice S14 gate (card I14.4), the slice's scripted proof: a plate with ten holes made with the three copy tools, against
// `freeshape serve`, once in Tablet mode with the pen and the finger and once in Desktop mode with the mouse and the
// keyboard. From the home screen a Document is created and a sketch started on the Top plane. A centre rectangle is drawn and
// dimensioned 80 x 60; a vertical construction line is drawn through the origin; a circle of diameter 6 at (20, 0) and one of
// diameter 4 at (30, 20) are drawn and dimensioned. The first circle gets a circular pattern about the origin (6 over 360), the
// second a Mirror about the line, and the pair a linear pattern along the right side of the plate (2 at 40, downwards). Done,
// and the plate is extruded 5 mm: the volume the kernel measures is the smoke's, (80 x 60 - 6 pi 3^2 - 4 pi 2^2) x 5
// (scripts/smoke/sw14_sketch_copies.py makes the same sketch with the same numbers through the served messages and through the
// desktop's functions). The sketch is then reopened and the source of the mirrored pair dragged: its image moves with it,
// the linear pattern's copies of the pair follow (the patterns are live, FS-78), and the ring of the circular pattern stays. Nothing is waited on but state (expect.poll and locators).
//
// Pixels are not millimetres: the circles are dimensioned (a circle drawn by two taps is only as exact as the pixels), and what
// the sketch holds of the copies is asserted as relations (the image across the line, 40 apart, the same radius) and not as
// the positions the taps gave.

const PEN = 10
const MOUSE = 20
const W = 80
const H = 60
const DEPTH = 5
const WANT = (W * H - 6 * Math.PI * 9 - 4 * Math.PI * 4) * DEPTH

type Msg = Record<string, unknown>
interface Ent {
  type: string
  p1?: string
  p2?: string
  c?: string
  r?: number
  construction?: boolean
}
interface Sk {
  points: Record<string, [number, number]>
  entities: Record<string, Ent>
  constraints: { type: string; refs: string[] }[]
}

/** The sketch messages of the socket, both ways, and the sketch the last answer holds. */
function wire(page: Page) {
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
  const sketch = (): Sk => [...got].reverse().find((m) => typeof m['sketch'] === 'object' && m['sketch'] !== null)!['sketch'] as Sk
  const circles = () => Object.entries(sketch().entities).filter(([, e]) => e.type === 'circle')
  const lines = () => Object.entries(sketch().entities).filter(([, e]) => e.type === 'line')
  const of = (type: string, preview: boolean) => sent.filter((m) => m['type'] === type && (m['preview'] === true) === preview)
  return { sent, got, sketch, circles, lines, of }
}
type Wire = ReturnType<typeof wire>

/** What differs between the two modes: how a tool is chosen, a point committed, a dimension typed. */
interface Io {
  mode: 'tablet' | 'desktop'
  /** Choose the tool with this strip id (the Draw group's rows are in a group menu on the Tablet strip). */
  tool(id: string, label: string): Promise<void>
  /** A Commit: the pen's aim and release, or a mouse click. */
  at(p: Point): Promise<void>
  /** A dimension: pick the item at `on`, put the label at `label`, type the value. */
  dimension(on: Point, label: Point, value: string): Promise<void>
  /** A number on the pattern panel: `count`, then the second row. */
  pattern(count: string, second: string | null): Promise<void>
  /** Accept the pattern panel as it stands. */
  accept(): Promise<void>
  undo(): Promise<void>
  /** Finish the sketch (Done / Finish sketch). */
  done(): Promise<void>
  /** Cancel the sketch (the dialog that asks about the changes follows). */
  cancel(): Promise<void>
  /** Drag from one spot to another with the pointer of the mode. */
  drag(from: Point, to: Point): Promise<void>
}

const strip = (page: Page) => page.locator('[data-strip="sketch"]')
const labels = (page: Page) => page.locator('.sketch-layer g[data-kind="dimension"]:not([data-preview]) text').evaluateAll((els) => els.map((e) => e.textContent ?? ''))
const features = (page: Page) => page.locator('.panel-row[data-feature]')
const copyPanel = (page: Page) => page.getByTestId('copy-panel')
const ghost = (page: Page) => page.locator('.sketch-layer g[data-preview="copies"]')
const tool = async (page: Page) => (await readSketch(page)).draw.tool

function tabletIo(page: Page): Io {
  const chooseDraw = async (id: string) => {
    await strip(page).locator('[data-group="draw"]').tap()
    await page.locator(`.group-row[data-tool="${id}"] .group-tool`).tap()
  }
  // the pad's keys as the other pad specs press them (s5_pad): a key stops its pointerdown, so a synthetic touch tap gives no click
  const pad = (name: string) => page.getByTestId('pad').getByRole('button', { name, exact: true }).click()
  const row = (label: string) => copyPanel(page).getByRole('button', { name: new RegExp(`^${label}, `) })
  const keys = async (text: string) => {
    for (const k of text) await pad(k)
  }
  return {
    mode: 'tablet',
    tool: async (id) => {
      if (['select', 'construct', 'dimension'].includes(id)) await strip(page).locator(`[data-tool="${id}"]`).tap()
      else await chooseDraw(id)
    },
    at: (p) => place(page, p),
    dimension: async (on, label, value) => {
      await fingerTap(page, on)
      await expect(page.getByTestId('dimension-hint')).toContainText('Tap where the dimension goes')
      await fingerTap(page, label)
      await expect(page.getByTestId('pad')).toBeVisible()
      await page.keyboard.type(value)
      await page.keyboard.press('Enter')
      await expect(page.getByTestId('pad')).toHaveCount(0)
    },
    pattern: async (count, second) => {
      await expect(copyPanel(page)).toBeVisible()
      // FS-78: the pad opens on a number when it is tapped, not with the panel
      await row('Instances').tap()
      await keys(count)
      await pad('Enter')
      if (second !== null) {
        await row('Spacing').tap()
        await keys(second)
        await pad('Enter')
      }
    },
    accept: () => page.getByRole('button', { name: 'Accept' }).tap(),
    undo: () => page.getByRole('button', { name: 'Undo', exact: true }).tap(),
    done: () => page.getByTestId('sketch-done').click(),
    cancel: () => page.getByTestId('sketch-cancel').click(),
    drag: (from, to) => penStroke(page, from, to, { moves: 10 }),
  }
}

function desktopIo(page: Page): Io {
  const down = (p: Point) => ({ kind: 'mouse' as const, id: MOUSE, ...p })
  const click = (p: Point) => sendPointer(page, [{ phase: 'move', ...down(p) }, { phase: 'down', ...down(p), button: 0 }, { phase: 'up', ...down(p), button: 0 }])
  const button = (name: string) => strip(page).getByRole('button', { name, exact: true })
  return {
    mode: 'desktop',
    tool: async (id, label) => {
      void id
      await button(label).click()
    },
    at: click,
    dimension: async (on, label, value) => {
      await click(on)
      await expect(page.getByTestId('selection-count')).toHaveText('1 item')
      await click(label)
      await expect(page.locator('[data-testid="dimension-inline"] input')).toBeFocused()
      await page.keyboard.type(value)
      await page.keyboard.press('Enter')
      await expect(page.getByTestId('dimension-inline')).toHaveCount(0)
    },
    pattern: async (count, second) => {
      await expect(copyPanel(page)).toBeVisible()
      await expect(copyPanel(page).getByRole('textbox', { name: 'Instances', exact: true })).toBeFocused()
      await page.keyboard.type(count)
      await page.keyboard.press('Enter')
      if (second !== null) {
        await expect(copyPanel(page).getByRole('textbox', { name: 'Spacing', exact: true })).toBeFocused()
        await page.keyboard.type(second)
        await page.keyboard.press('Tab')
      }
    },
    accept: () => page.getByRole('button', { name: 'Accept' }).click(),
    undo: () => button('Undo').click(),
    done: () => button('Finish sketch').click(),
    cancel: async () => {
      await page.locator('[data-region="top-bar"]').getByRole('button', { name: 'Document', exact: true }).click()
      await page.getByRole('menuitem', { name: 'Cancel sketch' }).click()
    },
    drag: (from, to) =>
      sendPointer(page, [
        { phase: 'move', ...down(from) },
        { phase: 'down', ...down(from), button: 0 },
        { phase: 'move', ...down({ x: from.x + (to.x - from.x) / 3, y: from.y + (to.y - from.y) / 3 }), button: 0 },
        { phase: 'move', ...down({ x: from.x + ((to.x - from.x) * 2) / 3, y: from.y + ((to.y - from.y) * 2) / 3 }), button: 0 },
        { phase: 'move', ...down(to), button: 0 },
        { phase: 'up', ...down(to), button: 0 },
      ]),
  }
}

/** The screen's pixels per mm of the open sketch. */
async function pxPerMm(page: Page): Promise<number> {
  const o = await screenFor(page, 0, 0)
  const a = await screenFor(page, 10, 0)
  return Math.hypot(a.x - o.x, a.y - o.y) / 10
}

/** Zoom out until the plate and its line fit (about 100 mm across and 80 mm down), then check every corner is in the view. */
async function fitPlate(page: Page, io: Io): Promise<void> {
  const box = (await viewCanvas(page).boundingBox())!
  const need = Math.min((box.width - 120) / 100, (box.height - 120) / 80)
  const c = await canvasCentre(page)
  for (let i = 0; i < 8 && (await pxPerMm(page)) > need; i++) {
    const before = await pxPerMm(page)
    if (io.mode === 'tablet') await twoFingers(page, { x: c.x - 120, y: c.y }, { x: c.x + 120, y: c.y }, { x: c.x - 85, y: c.y }, { x: c.x + 85, y: c.y }, 10)
    else await mouseWheel(page, c, 100)
    await expect.poll(() => pxPerMm(page)).toBeLessThan(before * 0.95)
  }
  await settledSketch(page)
  for (const [u, v] of [[-48, -38], [48, 38], [-48, 38], [48, -38]] as const) {
    const p = await screenFor(page, u, v)
    expect(p.x, `(${u}, ${v}) is in the view`).toBeGreaterThan(20)
    expect(p.x).toBeLessThan(box.width - 20)
    expect(p.y).toBeGreaterThan(20)
    expect(p.y).toBeLessThan(box.height - 20)
  }
}

/** The circles' centres by radius: the sketch as the server last gave it. */
function expectPlate(w: Wire): void {
  const sk = w.sketch()
  const cs = w.circles().map(([id, e]) => ({ id, r: e.r!, c: sk.points[e.c!]! }))
  expect(cs).toHaveLength(10)
  const big = cs.filter((c) => Math.abs(c.r - 3) < 1e-6)
  const small = cs.filter((c) => Math.abs(c.r - 2) < 1e-6)
  expect(big, 'six holes of radius 3').toHaveLength(6)
  expect(small, 'four holes of radius 2').toHaveLength(4)
  // the ring: radius 20 about the origin, 60 degrees apart (the angle of the first one is where the tap put it)
  const angle = (c: { c: [number, number] }) => Math.atan2(c.c[1], c.c[0])
  const turn = big.map(angle).sort((a, b) => a - b)
  for (const b of big) expect(Math.hypot(b.c[0], b.c[1])).toBeCloseTo(Math.hypot(big[0]!.c[0], big[0]!.c[1]), 6)
  expect(Math.hypot(big[0]!.c[0], big[0]!.c[1])).toBeGreaterThan(19)
  expect(Math.hypot(big[0]!.c[0], big[0]!.c[1])).toBeLessThan(21)
  for (let i = 1; i < 6; i++) expect(turn[i]! - turn[i - 1]!).toBeCloseTo(Math.PI / 3, 6)
  // the four small ones are two pairs, 40 apart down and mirrored across the line (x = 0): (u, v), (-u, v), (u, v - 40), (-u, v - 40)
  const up = small.filter((c) => c.c[1] > 0).sort((a, b) => a.c[0] - b.c[0])
  const down = small.filter((c) => c.c[1] < 0).sort((a, b) => a.c[0] - b.c[0])
  expect(up).toHaveLength(2)
  expect(down).toHaveLength(2)
  expect(up[0]!.c[0]).toBeCloseTo(-up[1]!.c[0], 5)
  expect(up[0]!.c[1]).toBeCloseTo(up[1]!.c[1], 5)
  expect(up[1]!.c[0]).toBeGreaterThan(28)
  expect(up[1]!.c[0]).toBeLessThan(32)
  expect(up[1]!.c[1]).toBeGreaterThan(18)
  expect(up[1]!.c[1]).toBeLessThan(22)
  for (let i = 0; i < 2; i++) {
    expect(down[i]!.c[0]).toBeCloseTo(up[i]!.c[0], 5)
    expect(down[i]!.c[1]).toBeCloseTo(up[i]!.c[1] - 40, 5)
  }
  // the symmetric constraints the mirror made and no relation of one kind stored twice for one set of items (F25)
  const seen = new Set<string>()
  for (const c of sk.constraints) {
    const key = `${c.type}:${[...c.refs].sort().join(',')}`
    expect(seen.has(key), `${key} is stored once`).toBe(false)
    seen.add(key)
  }
  expect(sk.constraints.some((c) => c.type === 'symmetric')).toBe(true)
}

async function run(page: Page, io: Io, name: string): Promise<void> {
  test.setTimeout(420_000)
  const w = wire(page)
  const click = io.at
  await closeAll(page.request)
  await page.goto('/')
  await expect(page.getByTestId('home')).toBeVisible()

  // from the home screen: a Document, and its Part Studio
  await page.getByRole('button', { name: 'New Document' }).click()
  await page.getByRole('textbox', { name: 'Name' }).fill(name)
  await page.getByRole('button', { name: 'Create' }).click()
  await expect(page.getByTestId('shell')).toBeVisible()
  await expect(page.getByTestId('document-name')).toHaveText(name)
  await expect(page.getByTestId('link-status')).toHaveText('Connected', { timeout: 30_000 })
  await expect.poll(() => page.getByTestId('shell').getAttribute('data-mode')).toBe(io.mode)
  await expect(page.locator('.tab-button')).toHaveCount(1)
  await page.waitForFunction(() => window.__freeshapeViewport !== undefined)
  await expect(features(page)).toHaveCount(0)
  const id = await idOf(page.request, name)
  const tabs = ((await (await page.request.get(`/documents/${id}/tabs`)).json()) as { tabs: { id: string }[] }).tabs
  expect(tabs).toHaveLength(1)
  const tab = tabs[0]!.id

  // a sketch on the Top plane, asked for because nothing is selected
  if (io.mode === 'tablet') await page.locator('[data-tool="sketch"]').click()
  else await page.keyboard.press('Shift+S')
  await page.getByRole('dialog', { name: 'Sketch on which plane?' }).getByRole('button', { name: 'Top', exact: true }).click()
  await expect(strip(page)).toBeVisible({ timeout: 20_000 })
  await page.waitForFunction(() => (window.__freeshapeViewport?.sketch?.paints ?? 0) > 0)
  await fitPlate(page, io)

  // the plate: a centre rectangle from the origin to a corner, then its two sides dimensioned
  await io.tool('center_rectangle', 'Center rectangle')
  await click(await screenFor(page, 0, 0))
  await click(await screenFor(page, W / 2, H / 2))
  await expect.poll(() => w.lines().length).toBe(5)
  await io.tool('dimension', 'Dimension')
  await expect(page.getByTestId('dimension-hint')).toContainText(/(Pick|Click) a line/)
  await io.dimension(await screenFor(page, -20, -H / 2), await screenFor(page, -30, -12), String(W))
  await expect.poll(() => labels(page)).toEqual([`${W} mm`])
  await io.dimension(await screenFor(page, W / 2, 20), await screenFor(page, 30, 8), String(H))
  await expect.poll(async () => (await labels(page)).sort()).toEqual([`${H} mm`, `${W} mm`].sort())

  // a vertical construction line through the origin: Construct with nothing selected sets the mode, then Line, two points, a tap on the last
  await io.tool('construct', 'Construction')
  await io.tool('line', 'Line')
  const a = await screenFor(page, 0, -25)
  const b = await screenFor(page, 0, 25)
  await click(a)
  await click(b)
  await click(b)
  await expect.poll(() => w.lines().filter(([, e]) => e.construction).length).toBeGreaterThanOrEqual(1)
  await io.tool('construct', 'Construction')
  const axis = w.lines().filter(([, e]) => e.construction && !(e.p1 && e.p2 && Math.abs(w.sketch().points[e.p1]![0]) > 1 && Math.abs(w.sketch().points[e.p2]![0]) > 1))
  expect(axis, 'the line through the origin').toHaveLength(1)

  // the two circles, each dimensioned by its diameter before anything is copied
  const circle = async (u: number, v: number, drawn: number, diameter: string, count: number, label: [number, number]) => {
    await io.tool('circle', 'Circle')
    await click(await screenFor(page, u, v))
    await click(await screenFor(page, u - drawn * Math.SQRT1_2, v - drawn * Math.SQRT1_2))
    await expect.poll(() => w.circles().length).toBe(count)
    await io.tool('dimension', 'Dimension')
    await io.dimension(await screenFor(page, u - drawn, v), await screenFor(page, label[0], label[1]), diameter)
    await expect.poll(async () => (await labels(page)).length).toBe(count + 2)
    await expect.poll(() => w.circles().at(-1)![1].r).toBeCloseTo(Number(diameter) / 2, 6)
  }
  await circle(20, 0, 9, '6', 1, [14, -14])
  await circle(30, 20, 8, '4', 2, [14, 22])
  const rim = async (u: number, v: number, r: number) => screenFor(page, u, v - r)
  const first = w.circles()[0]![1]
  const second = w.circles()[1]![1]
  const c1 = w.sketch().points[first.c!]!
  const c2 = w.sketch().points[second.c!]!

  // the circular pattern: the first circle, then the origin; 6 over 360
  await io.tool('sk_cpattern', 'Circular pattern')
  // FS-78: the panel opens with the tool; the entities box is the active one, then the Centre point box is tapped
  await expect(copyPanel(page)).toBeVisible()
  await expect(page.getByTestId('copy-need')).toHaveText('Tap the entities to pattern in the sketch.')
  await click(await rim(c1[0], c1[1], 3))
  await expect(copyPanel(page).getByTestId('sel-ids').getByTestId('sel-chip')).toHaveCount(1)
  await copyPanel(page).getByTestId('sel-target').locator('.dlg-sel-tap').click()
  await click(await screenOf(page, 'point', 'origin'))
  await expect.poll(() => w.of('sketch.circular_pattern', true).length).toBe(1)
  expect(w.of('sketch.circular_pattern', true)[0]).toMatchObject({ count: 6, angle: 360, centre: { point: 'origin' } })
  await expect(ghost(page)).toBeAttached()
  expect(w.circles()).toHaveLength(2)
  await io.accept()
  await expect.poll(() => w.circles().length).toBe(7)
  await expect(copyPanel(page)).toHaveCount(0)
  await expect.poll(() => tool(page)).toBe('select')

  // the mirror (FS-78, as the desktop since 723e353): the line, then the second circle; Select ends it
  await io.tool('sk_mirror', 'Mirror')
  await expect(page.getByTestId('copy-hint')).toHaveText('Mirror: tap the line to mirror about.')
  await click(await screenFor(page, 0, 12))
  await expect(page.getByTestId('copy-hint')).toContainText('Mirror: tap each entity to mirror.')
  await click(await rim(c2[0], c2[1], 2))
  await expect.poll(() => w.of('sketch.mirror', false).length).toBe(1)
  await expect.poll(() => w.circles().length).toBe(8)
  await io.tool('select', 'Select')
  await expect.poll(() => tool(page)).toBe('select')

  // the linear pattern: the second circle and its image, then the right side of the plate below them; 2 at 40
  await io.tool('sk_lpattern', 'Linear pattern')
  await click(await rim(c2[0], c2[1], 2))
  await click(await rim(-c2[0], c2[1], 2))
  await expect.poll(async () => (await readSketch(page)).selected.length).toBe(2)
  await copyPanel(page).getByTestId('sel-target').locator('.dlg-sel-tap').click()
  await click(await screenFor(page, W / 2, -20))
  await io.pattern('2', '40')
  await expect.poll(() => w.of('sketch.linear_pattern', true).at(-1)).toMatchObject({ count: 2, spacing: 40 })
  await expect(ghost(page)).toBeAttached()
  expect(w.circles()).toHaveLength(8)
  await io.accept()
  await expect.poll(() => w.circles().length).toBe(10)
  expect(w.of('sketch.linear_pattern', false).at(-1)).toMatchObject({ count: 2, spacing: 40 })
  await expect(copyPanel(page)).toHaveCount(0)
  expectPlate(w)

  // Done, and the plate's region picked and extruded 5 mm
  const rev = (await readViewport(page)).revision ?? 0
  await io.done()
  await expect(page.locator('[data-strip="feature"]')).toBeVisible({ timeout: 20_000 })
  await page.waitForFunction((r) => (window.__freeshapeViewport?.revision ?? 0) > r, rev)
  await expect(features(page)).toHaveCount(1)
  const spot = await regionSpot(page, { u0: -12, u1: 12, v0: -8, v1: 8 })
  if (io.mode === 'tablet') {
    await sendPointer(page, [{ phase: 'down', kind: 'pen', id: PEN, ...spot }])
    await sendPointer(page, [{ phase: 'up', kind: 'pen', id: PEN, ...spot, pressure: 0 }])
  } else {
    await click(spot)
  }
  await expect(page.getByTestId('selection-count')).toHaveText('1 region')
  if (io.mode === 'tablet') {
    await page.locator('.tool-strip').getByRole('button', { name: /^Create/ }).click()
    await page.getByRole('menuitem', { name: /^Extrude/ }).click()
    await expect(page.getByRole('dialog').getByTestId('dialog-form')).toContainText(/Region \d+ of Sketch/)
    await page.getByTestId('pad').getByRole('button', { name: '5', exact: true }).click()
    await page.getByTestId('pad').getByRole('button', { name: 'Enter', exact: true }).click()
    await expect(page.getByRole('button', { name: /^Depth, 5 mm/ })).toBeVisible()
    await page.getByRole('dialog').getByRole('button', { name: 'Accept', exact: true }).click()
  } else {
    await page.keyboard.press('Shift+E')
    const dialog = page.getByRole('dialog', { name: /^Extrude/ })
    await expect(dialog).toBeVisible({ timeout: 20_000 })
    await expect(dialog.getByTestId('dialog-form')).toContainText(/Region \d+ of Sketch/)
    const depth = dialog.getByRole('textbox', { name: 'Depth' })
    await depth.click()
    await page.keyboard.press('Control+A')
    await page.keyboard.type(String(DEPTH))
    await page.keyboard.press('Enter')
  }
  await expect(page.getByRole('dialog')).toHaveCount(0)
  await expect(features(page)).toHaveCount(2)
  await expect.poll(async () => (await readViewport(page)).parts).toBe(1)
  await expect.poll(async () => (await measureTab(page.request, name, tab))[0]?.volume ?? 0).toBeGreaterThan(0)
  const measured = await measureTab(page.request, name, tab)
  expect(measured).toHaveLength(1)
  console.log(`${io.mode}: volume ${measured[0]!.volume}, wanted ${WANT}`)
  expect(Math.abs(measured[0]!.volume - WANT) / WANT).toBeLessThan(1e-6)

  // reopen the sketch and drag the source of the mirrored pair: its image moves with it, and the circles of the patterns stay
  if (io.mode === 'tablet') {
    await featureMenu(page, /^Sketch 1/, 'Edit')
  } else {
    await featureRow(page, /^Sketch 1/).click({ button: 'right' })
    await page.getByTestId('context-menu').getByRole('menuitem', { name: /^Edit/ }).click()
  }
  await expect(strip(page)).toBeVisible({ timeout: 20_000 })
  await page.waitForFunction(() => (window.__freeshapeViewport?.sketch?.paints ?? 0) > 0)
  await expect.poll(() => w.circles().length).toBe(10)
  await fitPlate(page, io)
  const before = w.sketch()
  const centreOf = (sk: Sk, p: [number, number], r: number) => {
    const hit = Object.values(sk.entities).find((e) => e.type === 'circle' && Math.abs(e.r! - r) < 1e-6 && Math.hypot(sk.points[e.c!]![0] - p[0], sk.points[e.c!]![1] - p[1]) < 1e-6)
    return hit?.c
  }
  const src = centreOf(before, c2, 2)!
  const img = centreOf(before, [-c2[0], c2[1]], 2)!
  const lo = centreOf(before, [c2[0], c2[1] - 40], 2)!
  const lo2 = centreOf(before, [-c2[0], c2[1] - 40], 2)!
  expect([src, img, lo, lo2].every((x) => typeof x === 'string')).toBe(true)
  await io.tool('select', 'Select')
  await expect.poll(() => tool(page)).toBe('select')
  const from = await screenOf(page, 'point', src)
  await io.drag(from, { x: from.x - 30, y: from.y + 24 })
  // the image is the source's reflection in the line, wherever the solve left them: the server's solve gives the image after the source
  const axisId = w.lines().find(([, e]) => e.construction && Math.abs(before.points[e.p1!]![0]) < 1e-3 && Math.abs(before.points[e.p2!]![0]) < 1e-3)![0]
  const off = (s: Sk) => {
    const l = s.entities[axisId]!
    const [p, q] = [s.points[l.p1!]!, s.points[l.p2!]!]
    const d = [q[0] - p[0], q[1] - p[1]]
    const len = Math.hypot(d[0]!, d[1]!)
    const a = s.points[src]!
    const b = s.points[img]!
    const n = [-d[1]! / len, d[0]! / len]
    const side = (x: [number, number]) => (x[0] - p[0]) * n[0]! + (x[1] - p[1]) * n[1]!
    return { mid: side([(a[0] + b[0]) / 2, (a[1] + b[1]) / 2]), square: ((b[0] - a[0]) * d[0]! + (b[1] - a[1]) * d[1]!) / len }
  }
  await expect
    .poll(() => {
      const s = w.sketch()
      const moved = Math.abs(s.points[src]![0] - before.points[src]![0]) > 1
      return moved && Math.abs(off(s).mid) < 1e-4 && Math.abs(off(s).square) < 1e-4
    })
    .toBe(true)
  await settledSketch(page)
  const after = w.sketch()
  expect(Math.abs(after.points[src]![0] - before.points[src]![0]) + Math.abs(after.points[src]![1] - before.points[src]![1])).toBeGreaterThan(1)
  expect(Math.abs(off(after).mid)).toBeLessThan(1e-4)
  expect(Math.abs(off(after).square)).toBeLessThan(1e-4)
  expect(Math.hypot(after.points[img]![0] - before.points[img]![0], after.points[img]![1] - before.points[img]![1])).toBeGreaterThan(1)
  // the linear pattern is live (FS-78): its copies of the pair went with their originals, still 40 down the plate's side
  for (const [orig, copy] of [[src, lo], [img, lo2]] as const) {
    expect(Math.hypot(after.points[copy]![0] - before.points[copy]![0], after.points[copy]![1] - before.points[copy]![1])).toBeGreaterThan(1)
    expect(after.points[copy]![0]).toBeCloseTo(after.points[orig]![0], 6)
    expect(after.points[copy]![1]).toBeCloseTo(after.points[orig]![1] - 40, 6)
  }
  for (const [eid, e] of w.circles()) {
    if (e.r === 3) {
      expect(w.sketch().points[e.c!]![0], `ring circle ${eid}`).toBeCloseTo(before.points[e.c!]![0], 9)
      expect(w.sketch().points[e.c!]![1]).toBeCloseTo(before.points[e.c!]![1], 9)
    }
  }

  // the changes are given up: the Part Studio and its plate are as they were
  await io.cancel()
  await page.getByRole('dialog', { name: 'Discard this sketch?' }).getByRole('button', { name: 'Discard' }).click()
  await expect(page.locator('[data-strip="feature"]')).toBeVisible()
  await expect(features(page)).toHaveCount(2)
  expect(Math.abs((await measureTab(page.request, name, tab))[0]!.volume - WANT) / WANT).toBeLessThan(1e-6)
}

const TABLET = 'Sketch copies tablet'
const DESKTOP = 'Sketch copies desktop'

test.describe('Tablet mode: pen and finger', () => {
  test.beforeEach(() => removeDocument(TABLET))
  test.afterEach(async ({ page }) => {
    await closeAll(page.request)
    removeDocument(TABLET)
  })

  test('a plate with ten holes from a circular pattern, a mirror and a linear pattern; extruded; the source circle dragged', async ({ page }) => {
    await run(page, tabletIo(page), TABLET)
  })
})

test.describe('Desktop mode: the mouse and the keyboard', () => {
  test.use({ ...desktopMode, viewport: { width: 1440, height: 900 } })
  test.beforeEach(() => removeDocument(DESKTOP))
  test.afterEach(async ({ page }) => {
    await closeAll(page.request)
    removeDocument(DESKTOP)
  })

  test('a plate with ten holes from a circular pattern, a mirror and a linear pattern; extruded; the source circle dragged', async ({ page }) => {
    await run(page, desktopIo(page), DESKTOP)
  })
})
