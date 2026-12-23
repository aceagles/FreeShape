import { resolve } from 'node:path'
import { expect, test } from '@playwright/test'
import type { Page } from '@playwright/test'
import { openApp } from './support/app.ts'
import { closeAll, removeDocument } from './support/docs.ts'
import { chooseWithRing, place, screenFor } from './support/draw.ts'
import { desktopMode } from './support/mode.ts'
import { canvasCentre, mouseWheel, sendPointer, twoFingers } from './support/pointer.ts'
import type { Point } from './support/pointer.ts'
import { openNewSketch, readSketch, screenOf, settledSketch, uvAt } from './support/sketch.ts'
import { readViewport } from './support/viewport.ts'
import { waitPictured } from './support/canvas.ts'

// Slice S12 gate (card I12.7), the slice's scripted proof in the browser: a photo placed, calibrated and sketched over, in the real client against
// `freeshape serve`. A new Document with an empty Part Studio; the Canvas tool uploads the 64 x 32 PNG; the plane field says Top; Width is set to 100
// (Height follows, 50); the ruler measures two points 40 mm apart on the picture, the real distance is typed as 50, and the canvas becomes 125 x 62.5;
// Accept keeps it. A sketch is then opened on Top and a line drawn over the calibrated length, from -25 to 25 mm either side of the plane's origin
// (the ruler's two points, 40 mm of the old picture, are 50 mm of the new one): its ends are read back from the sketch in mm. Desktop mode uses the
// toolbar, the mouse and the typed box; Tablet mode the strip, the pad and pen events. A third test proves a JPEG with an Exif orientation is sized as
// it is shown, upright (FS-78). Every check after an action waits on state (a poll or a locator).
//
// Against the real server: every step (upload, dialog, calibrate, accept, the sketch). The sketch is opened by the test hook `openSketch`, as the
// slice's other specs do, because a pick of the Top plane now lands on the canvas that lies on it; it is not committed.
const NAME = 'Canvas scale fixture'
const PNG = resolve(import.meta.dirname, 'fixtures/canvas.png')
let docId = ''

test.beforeEach(async ({ page }) => {
  await closeAll(page.request)
  removeDocument(NAME)
  const made = (await (await page.request.post('/documents', { data: { name: NAME } })).json()) as { id: string }
  docId = made.id
  await page.request.post(`/documents/${made.id}/open`, { data: {} })
  await page.request.post(`/documents/${made.id}/save`, { data: {} })
  await page.request.post(`/documents/${made.id}/close`, { data: {} })
})
test.afterEach(async ({ page }) => {
  await closeAll(page.request)
  removeDocument(NAME)
})

const accept = (page: Page) => page.getByRole('dialog').getByRole('button', { name: 'Accept', exact: true })
const ruler = (page: Page) => page.getByTestId('calibrate')
const phase = (page: Page) => ruler(page).getAttribute('data-phase')
const frames = (page: Page) => page.evaluate(() => window.__freeshapeViewport!.canvasFrames().map((c) => ({ id: c.id, preview: c.preview, width: c.width, height: c.height })))
/** Where a point of the canvas being edited (mm from its centre along its drawn x and y) is on screen, from the view's own projection. */
const screenAt = (page: Page, u: number, v: number) =>
  page.evaluate(([a, b]) => {
    const c = window.__freeshapeViewport!.canvasFrames().find((f) => f.preview) ?? window.__freeshapeViewport!.canvasFrames()[0]
    return c ? c.at(a!, b!) : null
  }, [u, v] as const)
const previewIs = (page: Page, width: number, height: number) =>
  expect
    .poll(async () => {
      const f = (await frames(page)).find((x) => x.preview)
      return f ? [Math.round(f.width * 1e4) / 1e4, Math.round(f.height * 1e4) / 1e4] : null
    })
    .toEqual([width, height])

/** The Canvas tool's dialog on the uploaded PNG; `start` taps the Canvas tool in the mode's own toolbar. The plane field says Top. */
async function openCanvasDialog(page: Page, start: () => Promise<void>): Promise<void> {
  await openApp(page, { document: NAME, model: false })
  await expect.poll(async () => (await readViewport(page)).frames).toBeGreaterThan(0)
  const [chooser] = await Promise.all([page.waitForEvent('filechooser'), start()])
  await chooser.setFiles(PNG)
  await expect(page.getByRole('dialog', { name: /Canvas/ })).toBeVisible()
  await expect(page.getByRole('dialog')).toContainText('Top')
  await expect(page.getByTestId('calibrate-start')).toBeVisible()
  await expect.poll(async () => (await frames(page)).filter((f) => f.preview).length).toBe(1)
}

/** Width 100: typed and blurred in Desktop mode (a blur, not Tab: see s12_calibrate.spec.ts), on the pad in Tablet mode. Height follows, 50. */
async function width100(page: Page, desktop: boolean): Promise<void> {
  if (desktop) {
    const width = page.getByRole('textbox', { name: 'Width' })
    await width.fill('100')
    await width.blur()
  } else {
    const pad = page.getByTestId('pad')
    await expect(pad).toBeVisible()
    for (const k of ['1', '0', '0']) await pad.getByRole('button', { name: k, exact: true }).click()
    await pad.getByRole('button', { name: 'Enter', exact: true }).click()
  }
  await previewIs(page, 100, 50)
}

/** After Accept: the canvas is 125 x 62.5, placed and drawn with its picture. */
async function expectPlaced(page: Page): Promise<void> {
  await expect(page.getByRole('dialog')).toHaveCount(0)
  await expect.poll(async () => (await frames(page)).map((f) => [f.preview, f.width, f.height])).toEqual([[false, 125, 62.5]])
  await expect(page.locator('.panel-row[data-feature]', { hasText: 'Canvas' })).toHaveCount(1)
  await waitPictured(page)
}

/**
 * Zooms the sketch view out until -30 .. 30 mm along the plane's x is on screen (a new sketch in an empty Part Studio is framed on a few millimetres):
 * the wheel in Desktop mode, a two-finger pinch in Tablet mode. Each round reads the view, so the test waits on what the view shows.
 */
async function zoomToFit(page: Page, desktop: boolean): Promise<void> {
  const c = await canvasCentre(page)
  await expect
    .poll(async () => {
      const a = await screenFor(page, -30, 0)
      const b = await screenFor(page, 30, 0)
      if (a.x > 24 && b.x < c.x * 2 - 24) return true
      if (desktop) await mouseWheel(page, c, 240)
      else await twoFingers(page, { x: c.x - 120, y: c.y + 100 }, { x: c.x + 120, y: c.y + 100 }, { x: c.x - 50, y: c.y + 100 }, { x: c.x + 50, y: c.y + 100 })
      await settledSketch(page)
      return false
    }, { timeout: 20_000 })
    .toBe(true)
}

/** The ends of the sketch's one line, in mm, once it has been drawn: the two points but the origin, read back through the view. */
async function lineEnds(page: Page): Promise<[number, number][]> {
  const ids = await page.locator('.sketch-layer circle[data-kind="point"]').evaluateAll((els) => els.map((e) => e.getAttribute('data-id') ?? '').filter((id) => id !== 'origin'))
  expect(ids).toHaveLength(2)
  const out: [number, number][] = []
  for (const id of ids) {
    const at = await screenOf(page, 'point', id)
    const uv = (await uvAt(page, at.x, at.y))!
    out.push([uv[0], uv[1]])
  }
  return out.sort((p, q) => p[0] - q[0])
}

/** The line is 50 mm long, from (-25, 0) to (25, 0), the ruler's two points on the calibrated picture; the canvas is still there under it. */
async function expectLineOverCanvas(page: Page): Promise<void> {
  await expect.poll(async () => (await settledSketch(page)).stats.lines).toBe(1)
  await expect(page.locator('.sketch-layer circle[data-kind="point"]')).toHaveCount(3)
  const [a, b] = await lineEnds(page)
  expect(a![0]).toBeCloseTo(-25, 0)
  expect(a![1]).toBeCloseTo(0, 0)
  expect(b![0]).toBeCloseTo(25, 0)
  expect(b![1]).toBeCloseTo(0, 0)
  expect(Math.hypot(b![0] - a![0], b![1] - a![1])).toBeCloseTo(50, 0)
  expect((await frames(page)).map((f) => [f.width, f.height])).toEqual([[125, 62.5]])
  await waitPictured(page)
}

test.describe('Tablet mode', () => {
  test('Create > Canvas, a pen drag over 40 mm and 50 on the pad: 125 x 62.5; a sketch on Top and a pen line over the calibrated length', async ({ page }) => {
    await openCanvasDialog(page, async () => {
      await page.locator('.tool-strip').getByRole('button', { name: /^Create/ }).click()
      await page.getByRole('menuitem', { name: /^Canvas/ }).click()
    })
    await width100(page, false)
    await page.getByTestId('calibrate-start').click()
    await expect.poll(() => phase(page)).toBe('first')
    const a = (await screenAt(page, -20, 0))!
    const b = (await screenAt(page, 20, 0))!
    await sendPointer(page, [
      { phase: 'down', kind: 'pen', id: 7, ...a },
      { phase: 'move', kind: 'pen', id: 7, x: (a.x + b.x) / 2, y: (a.y + b.y) / 2 },
      { phase: 'move', kind: 'pen', id: 7, ...b },
    ])
    await expect.poll(async () => Number(await page.getByTestId('ruler-length').getAttribute('data-mm'))).toBeCloseTo(40, 3)
    await sendPointer(page, [{ phase: 'up', kind: 'pen', id: 7, ...b, pressure: 0 }])
    await expect.poll(() => phase(page)).toBe('set')
    await expect(page.getByTestId('ruler-pad')).toBeVisible()
    await expect(page.getByTestId('pad-text')).toHaveText('40')
    // the pad's own keys: 40 is cleared, 50 typed (the number pad's rule: no native input on the page)
    expect(await page.locator('input, textarea, select, [contenteditable]').count()).toBe(0)
    for (const k of ['5', '0']) await page.getByTestId('pad').getByRole('button', { name: k, exact: true }).click()
    await page.getByTestId('pad').getByRole('button', { name: 'Enter', exact: true }).click()
    await previewIs(page, 125, 62.5)
    await expect.poll(() => phase(page)).toBe('off')
    await accept(page).click()
    await expectPlaced(page)

    // a sketch on Top, a line from end to end of the calibrated length with the pen's Aim and Commit
    await openNewSketch(page, 'Top')
    await zoomToFit(page, false)
    await chooseWithRing(page, 'line')
    await expect.poll(async () => (await readSketch(page)).draw.tool).toBe('line')
    await place(page, await screenFor(page, -25, 0))
    await expect.poll(async () => (await settledSketch(page)).draw.picks).toHaveLength(1)
    await place(page, await screenFor(page, 25, 0))
    await expectLineOverCanvas(page)
  })
})

test.describe('Desktop mode', () => {
  test.use({ ...desktopMode, viewport: { width: 1440, height: 900 } })

  const MOUSE = 20
  const at = (p: Point) => ({ kind: 'mouse' as const, id: MOUSE, ...p })
  /** A left click in the view with the mouse: hover, press, release. */
  const click = (page: Page, p: Point) => sendPointer(page, [{ phase: 'move', ...at(p) }, { phase: 'down', ...at(p), button: 0 }, { phase: 'up', ...at(p), button: 0 }])

  test('the toolbar\'s Canvas, two clicks over 40 mm, 50 typed, Enter: 125 x 62.5; a sketch on Top and a mouse line over the calibrated length', async ({ page }) => {
    await openCanvasDialog(page, () => page.locator('.desktop-toolbar [data-tool="canvas"]').click())
    await width100(page, true)
    await page.getByTestId('calibrate-start').click()
    await expect.poll(() => phase(page)).toBe('first')
    const a = (await screenAt(page, -20, 0))!
    const b = (await screenAt(page, 20, 0))!
    await click(page, a)
    await expect.poll(() => phase(page)).toBe('second')
    await sendPointer(page, [{ phase: 'move', ...at(b) }])
    await expect.poll(async () => Number(await page.getByTestId('ruler-length').getAttribute('data-mm'))).toBeCloseTo(40, 3)
    await click(page, b)
    await expect.poll(() => phase(page)).toBe('set')
    const box = page.getByRole('textbox', { name: 'Distance' })
    await expect(box).toBeFocused()
    await expect(box).toHaveValue('40')
    await box.fill('50')
    await box.press('Enter')
    await previewIs(page, 125, 62.5)
    await expect.poll(() => phase(page)).toBe('off')
    await expect(page.getByRole('textbox', { name: 'Width' })).toHaveValue('125')
    await accept(page).click()
    await expectPlaced(page)

    // a sketch on Top; L and two clicks, the keyboard's way to the Line tool in Desktop mode
    await openNewSketch(page, 'Top')
    await zoomToFit(page, true)
    await page.keyboard.press('l')
    await expect(page.locator('[data-strip="sketch"]').getByRole('button', { name: 'Line', exact: true })).toHaveAttribute('aria-pressed', 'true')
    await click(page, await screenFor(page, -25, 0))
    await click(page, await screenFor(page, 25, 0))
    await expectLineOverCanvas(page)
  })

  // FS-78: a photo's Exif orientation. A JPEG stored 40 x 20 with orientation 6 ("rotate 90 degrees clockwise") is shown 20 x 40 by the browser, and the
  // server sizes the canvas as it is shown: 20 x 40 pixels, 20 x 40 at 96 dpi, so the picture is not stretched. Then all eight orientations through the
  // upload route: the pixels the server answers are the size the browser decodes, and the browser turns the picture the way the Exif definitions (and
  // the desktop, freeshape/ui/canvas_image.py) say: the stored top-left block lands in the expected corner.
  test('a JPEG with an Exif orientation is sized as it is shown, upright, for all eight orientations', async ({ page }) => {
    await openApp(page, { document: NAME, model: false })
    await expect.poll(async () => (await readViewport(page)).frames).toBeGreaterThan(0)
    // a 40 x 20 JPEG made by the browser itself: red, with a blue 10 x 10 block at its stored top left
    const jpegB64 = await page.evaluate(async () => {
      const c = document.createElement('canvas')
      c.width = 40
      c.height = 20
      const g = c.getContext('2d')!
      g.fillStyle = '#c33'
      g.fillRect(0, 0, 40, 20)
      g.fillStyle = '#33c'
      g.fillRect(0, 0, 10, 10)
      const blob = await new Promise<Blob | null>((r) => c.toBlob(r, 'image/jpeg', 0.95))
      const bytes = new Uint8Array(await blob!.arrayBuffer())
      let s = ''
      for (const b of bytes) s += String.fromCharCode(b)
      return btoa(s)
    })
    const plain = Buffer.from(jpegB64, 'base64')
    expect(plain.subarray(0, 2)).toEqual(Buffer.from([0xff, 0xd8]))
    /** The JPEG with an Exif APP1 (IFD0 holding the orientation tag) spliced in after its SOI, as a camera writes it. */
    const tagged = (o: number) => {
      const tiff = Buffer.concat([Buffer.from('MM\x00*', 'latin1'), Buffer.from([0, 0, 0, 8, 0, 1, 0x01, 0x12, 0, 3, 0, 0, 0, 1, 0, o, 0, 0, 0, 0, 0, 0])])
      const app1 = Buffer.concat([Buffer.from([0xff, 0xe1, 0, 0]), Buffer.from('Exif\x00\x00', 'latin1'), tiff])
      app1.writeUInt16BE(app1.length - 2, 2)
      return Buffer.concat([plain.subarray(0, 2), app1, plain.subarray(2)])
    }
    /** The browser's own decode: its size, and which corner the blue block is in (t/b then l/r). */
    const decoded = (b64: string) =>
      page.evaluate(async (data) => {
        const bin = atob(data)
        const bytes = new Uint8Array(bin.length)
        for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i)
        const el = new Image()
        el.src = URL.createObjectURL(new Blob([bytes], { type: 'image/jpeg' }))
        await el.decode()
        const [w, h] = [el.naturalWidth, el.naturalHeight]
        const c = document.createElement('canvas')
        c.width = w
        c.height = h
        const g = c.getContext('2d')!
        g.drawImage(el, 0, 0)
        const blue = (x: number, y: number) => {
          const [r, , b] = g.getImageData(x, y, 1, 1).data
          return b! > 150 && r! < 120
        }
        const corner = (['tl', 'tr', 'bl', 'br'] as const).filter((k) => blue(k[1] === 'l' ? 3 : w - 4, k[0] === 't' ? 3 : h - 4))
        return { size: [w, h], corner }
      }, b64)

    const turned = tagged(6)
    const [chooser] = await Promise.all([page.waitForEvent('filechooser'), page.locator('.desktop-toolbar [data-tool="canvas"]').click()])
    const [reply] = await Promise.all([page.waitForResponse((r) => r.url().includes('/images?name=') && r.request().method() === 'POST'), chooser.setFiles({ name: 'turned.jpg', mimeType: 'image/jpeg', buffer: turned })])
    const up = (await reply.json()) as { pixels: [number, number]; width: number; height: number }
    const MM = 25.4 / 96
    expect(up.pixels).toEqual([20, 40])
    expect(up.width).toBeCloseTo(20 * MM, 6)
    expect(up.height).toBeCloseTo(40 * MM, 6)
    await expect(page.getByRole('dialog', { name: /Canvas/ })).toBeVisible()
    await expect.poll(async () => (await frames(page)).filter((f) => f.preview).length).toBe(1)
    expect((await decoded(turned.toString('base64'))).size).toEqual([20, 40])
    await expect
      .poll(async () => {
        const f = (await frames(page)).find((x) => x.preview)
        return f ? [Math.round(f.width * 1e3) / 1e3, Math.round(f.height * 1e3) / 1e3] : null
      })
      .toEqual([Math.round(20 * MM * 1e3) / 1e3, Math.round(40 * MM * 1e3) / 1e3])

    // all eight, through the route: the server's pixels are the browser's decoded size; the stored top left is where the Exif definition puts it
    const CORNER: Record<number, string> = { 1: 'tl', 2: 'tr', 3: 'br', 4: 'bl', 5: 'tl', 6: 'tr', 7: 'br', 8: 'bl' }
    const headers = { 'X-Client-Id': 'client-s12-exif', 'Content-Type': 'application/octet-stream' }
    for (let o = 1; o <= 8; o++) {
      const data = tagged(o)
      const r = await page.request.post(`/documents/${docId}/tabs/T1/images?name=o${o}.jpg`, { data, headers })
      expect(r.ok(), await r.text()).toBe(true)
      const server = ((await r.json()) as { pixels: [number, number] }).pixels
      const browser = await decoded(data.toString('base64'))
      expect({ o, server, corner: browser.corner }).toEqual({ o, server: browser.size, corner: [CORNER[o]] })
      expect(server).toEqual(o >= 5 ? [20, 40] : [40, 20])
    }
  })
})
