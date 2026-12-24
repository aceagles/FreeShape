import { expect, test } from '@playwright/test'
import type { Page } from '@playwright/test'
import { openApp } from './support/app.ts'
import { closeAll } from './support/docs.ts'
import { place, screenFor } from './support/draw.ts'
import { desktopMode } from './support/mode.ts'
import { sendPointer } from './support/pointer.ts'
import type { Point } from './support/pointer.ts'
import { openNewSketch, readSketch } from './support/sketch.ts'

// Slice S14, FS-78 defect 3: the sketch's Mirror as the desktop has it since 723e353 (the owner's request, as Onshape): the mirror
// line first, then every entity picked is mirrored straight away, and the tool stays on until it is ended (Esc or Enter in
// Desktop mode, the Select tool in Tablet mode). In a new sketch on Top: a vertical construction line through the origin, a
// circle of radius 5 at (30, 10) and one of radius 3 at (30, -10). Each pick is one sketch.mirror, one undo step.

test.afterEach(async ({ page }) => closeAll(page.request))

type Msg = Record<string, unknown>
interface Sk {
  entities: Record<string, { type: string }>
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
  const sketch = (): Sk => [...got].reverse().find((m) => typeof m['sketch'] === 'object')!['sketch'] as Sk
  const circles = () => Object.values(sketch().entities).filter((e) => e.type === 'circle').length
  const lines = () => Object.values(sketch().entities).filter((e) => e.type === 'line').length
  const mirrors = (preview: boolean) => sent.filter((m) => m['type'] === 'sketch.mirror' && (m['preview'] === true) === preview)
  return { sketch, circles, lines, mirrors }
}

const ghost = (page: Page) => page.locator('.sketch-layer g[data-preview="copies"]')
const hint = (page: Page) => page.getByTestId('copy-hint')
const tool = async (page: Page) => (await readSketch(page)).draw.tool
const LINE_HINT = 'Mirror: tap the line to mirror about.'

test.describe('Tablet mode: the pen', () => {
  const strip = (page: Page) => page.locator('[data-strip="sketch"]')
  const chooseDraw = async (page: Page, id: string) => {
    await strip(page).locator('[data-group="draw"]').tap()
    await page.locator(`.group-row[data-tool="${id}"] .group-tool`).tap()
  }

  test('Mirror: the line, then each circle mirrored at once with the tool still on; Select ends it; one Undo takes the last copy', async ({ page }) => {
    const w = wire(page)
    await openApp(page)
    await openNewSketch(page, 'Top')
    await strip(page).locator('[data-tool="construct"]').tap()
    await chooseDraw(page, 'line')
    const a = await screenFor(page, 0, -20)
    const b = await screenFor(page, 0, 20)
    await place(page, a)
    await place(page, b)
    await place(page, b)
    await expect.poll(() => w.lines()).toBe(1)
    await strip(page).locator('[data-tool="construct"]').tap()
    await chooseDraw(page, 'circle')
    await place(page, await screenFor(page, 30, 10))
    await place(page, await screenFor(page, 35, 10))
    await expect.poll(() => w.circles()).toBe(1)
    await place(page, await screenFor(page, 30, -10))
    await place(page, await screenFor(page, 33, -10))
    await expect.poll(() => w.circles()).toBe(2)
    await strip(page).locator('[data-tool="select"]').tap()
    await expect.poll(() => tool(page)).toBe('select')

    // nothing selected: Mirror asks for the line, and a tap on a circle is not taken
    await chooseDraw(page, 'sk_mirror')
    await expect(hint(page)).toHaveText(LINE_HINT)
    await place(page, await screenFor(page, 35, 10))
    await expect(hint(page)).toHaveText('Mirror: that is not a line. Tap the line to mirror about.')
    expect(w.mirrors(false)).toHaveLength(0)
    // the line: it stays selected and the hint asks for the entities
    await place(page, await screenFor(page, 0, 5))
    await expect(hint(page)).toHaveText('Mirror: tap each entity to mirror. Tap Select to finish.')
    await expect.poll(async () => (await readSketch(page)).selected.length).toBe(1)

    // the pen down on the first circle: its ghost; the lift mirrors it and the tool stays on
    const rim = await screenFor(page, 35, 10)
    await sendPointer(page, [
      { phase: 'down', kind: 'pen', id: 10, x: rim.x - 3, y: rim.y },
      { phase: 'move', kind: 'pen', id: 10, ...rim },
    ])
    await expect(ghost(page)).toBeAttached()
    await sendPointer(page, [{ phase: 'up', kind: 'pen', id: 10, ...rim, pressure: 0 }])
    await expect.poll(() => w.circles()).toBe(3)
    expect(w.mirrors(false)).toHaveLength(1)
    await expect.poll(() => tool(page)).toBe('sk_mirror')
    // the second circle: its own message
    await place(page, await screenFor(page, 33, -10))
    await expect.poll(() => w.circles()).toBe(4)
    expect(w.mirrors(false)).toHaveLength(2)
    await expect.poll(() => tool(page)).toBe('sk_mirror')

    await strip(page).locator('[data-tool="select"]').tap()
    await expect.poll(() => tool(page)).toBe('select')
    await expect(hint(page)).toHaveCount(0)
    // one Undo takes only the second copy
    await page.getByRole('button', { name: 'Undo', exact: true }).tap()
    await expect.poll(() => w.circles()).toBe(3)
    await page.getByTestId('sketch-cancel').tap()
  })
})

test.describe('Desktop mode: the mouse', () => {
  test.use({ ...desktopMode, viewport: { width: 1440, height: 900 } })
  const MOUSE = 20
  const bar = (page: Page) => page.locator('[data-strip="sketch"]')
  const move = (page: Page, p: Point) => sendPointer(page, [{ phase: 'move', kind: 'mouse', id: MOUSE, ...p }])
  const click = (page: Page, p: Point) =>
    sendPointer(page, [
      { phase: 'move', kind: 'mouse', id: MOUSE, ...p },
      { phase: 'down', kind: 'mouse', id: MOUSE, ...p, button: 0 },
      { phase: 'up', kind: 'mouse', id: MOUSE, ...p, button: 0 },
    ])
  const button = (page: Page, name: string) => bar(page).getByRole('button', { name, exact: true })

  test('Mirror: the line, then each circle mirrored at once with the tool still on; Enter ends it; one Undo takes the last copy', async ({ page }) => {
    const w = wire(page)
    await openApp(page)
    await openNewSketch(page, 'Top')
    await button(page, 'Construction').click()
    await button(page, 'Line').click()
    const a = await screenFor(page, 0, -20)
    const b = await screenFor(page, 0, 20)
    await click(page, a)
    await click(page, b)
    await click(page, b)
    await expect.poll(() => w.lines()).toBe(1)
    await button(page, 'Construction').click()
    await button(page, 'Circle').click()
    await click(page, await screenFor(page, 30, 10))
    await click(page, await screenFor(page, 35, 10))
    await expect.poll(() => w.circles()).toBe(1)
    await click(page, await screenFor(page, 30, -10))
    await click(page, await screenFor(page, 33, -10))
    await expect.poll(() => w.circles()).toBe(2)
    await button(page, 'Select').click()
    await expect.poll(() => tool(page)).toBe('select')

    await button(page, 'Mirror').click()
    await expect(button(page, 'Mirror')).toHaveAttribute('aria-pressed', 'true')
    await expect(hint(page)).toHaveText(LINE_HINT)
    await click(page, await screenFor(page, 0, 5))
    await expect(hint(page)).toHaveText('Mirror: tap each entity to mirror. Esc or Enter to finish.')

    // the mouse rests on the first circle: the ghost; a click mirrors it and the tool stays on
    const rim = await screenFor(page, 35, 10)
    await move(page, { x: rim.x - 40, y: rim.y })
    await move(page, rim)
    await expect(ghost(page)).toBeAttached()
    await click(page, rim)
    await expect.poll(() => w.circles()).toBe(3)
    await expect.poll(() => tool(page)).toBe('sk_mirror')
    await click(page, await screenFor(page, 33, -10))
    await expect.poll(() => w.circles()).toBe(4)
    expect(w.mirrors(false)).toHaveLength(2)
    await expect(button(page, 'Mirror')).toHaveAttribute('aria-pressed', 'true')

    // Enter ends Mirror, as on the desktop
    await page.keyboard.press('Enter')
    await expect.poll(() => tool(page)).toBe('select')
    await expect(hint(page)).toHaveCount(0)
    await expect.poll(async () => (await readSketch(page)).selected.length).toBe(0)
    await page.keyboard.press('Control+z')
    await expect.poll(() => w.circles()).toBe(3)
  })
})
