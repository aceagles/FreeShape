import { expect, test } from '@playwright/test'
import type { Page } from '@playwright/test'
import { openApp } from './support/app.ts'
import { delaySocket } from './support/delay.ts'
import { closeAll } from './support/docs.ts'
import { chooseWithRing, place, screenFor } from './support/draw.ts'
import { fingerTap } from './support/pointer.ts'
import type { Point } from './support/pointer.ts'
import { openNewSketch, openSketchFeature, pickSketchAt, readSketch, screenOf, settledSketch, uvAt, viewOf } from './support/sketch.ts'
import { viewCanvas } from './support/viewport.ts'

// Browser Parity S5 (cards I5.1, I5.2) against `freeshape serve` with a 150 ms round trip added to the socket: on every frame
// of a drag the dragged corner is within 1 px of the pen, though each answer is some ten frames late, and once the drag has
// ended the client draws the sketch the server holds. Nothing is committed.
//
// Known limit: a corner held by a dimension, a tangent or the like (anything but horizontal, vertical and coincident ties)
// stands still until the server's first answer, one round trip in. Only the server can solve it (ADR 0015). The within 1 px
// claim is not made for it: the Bracket test asks it of x alone, from that answer on.

const ROUND_TRIP = 150

/** The sketches the server has sent each page, read from the frames off the network: nothing the client made of them. */
const received = new WeakMap<Page, ServerSketch[]>()

test.beforeEach(async ({ page }) => {
  await delaySocket(page, ROUND_TRIP)
  // the app's own socket, kept so a test can ask the server for its sketch on it
  await page.addInitScript(() => {
    const send = WebSocket.prototype.send
    WebSocket.prototype.send = function (this: WebSocket, data) {
      ;(window as unknown as { __socket: WebSocket }).__socket = this
      send.call(this, data)
    }
  })
  const heard: ServerSketch[] = []
  received.set(page, heard)
  page.on('websocket', (ws) =>
    ws.on('framereceived', ({ payload }) => {
      const m = JSON.parse(String(payload)) as ServerSketch
      if (m.type === 'sketch.changed' || m.type === 'sketch.state') heard.push(m)
    }),
  )
})
test.afterEach(async ({ page }) => closeAll(page.request))

interface ServerSketch {
  type: string
  sketch: { points: Record<string, [number, number]>; entities: Record<string, { c?: string; r?: number }> }
}

interface Frame {
  /** Where the pen was last when this frame was drawn. */
  pen: Point
  /** Where the watched points are drawn. */
  at: Record<string, Point>
}

/**
 * A pen drag paced by the page's frames: down at `path[0]`, one move to each further place in a frame of its own, then the
 * lift. Every frame is read after the view has drawn it, and on after the lift until the server's `sketch.changed` has
 * reached the page and 15 frames more. The first entry is the drawing before the first move.
 */
async function penByFrames(page: Page, path: Point[], watch: string[]): Promise<Frame[]> {
  const box = (await viewCanvas(page).boundingBox())!
  const { frames, ended } = await page.evaluate(
    async ({ path, watch, left, top }) => {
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
      let pen = path[0]!
      fire('pointerdown', pen, 0.5)
      await nextFrame()
      read(pen)
      for (pen of path.slice(1)) {
        fire('pointermove', pen, 0.5)
        // the move asked the view for its frame before this does, so the view has drawn when this runs
        await nextFrame()
        read(pen)
      }
      let ended = false
      const socket = (window as unknown as { __socket: WebSocket }).__socket
      // added after the delay's listener, so it hears a message when the page does
      const hear = (e: MessageEvent) => {
        if ((JSON.parse(e.data as string) as { type: string }).type === 'sketch.changed') ended = true
      }
      socket.addEventListener('message', hear)
      fire('pointerup', pen, 0)
      for (let i = 0, after = 0; i < 300 && after < 15; i++) {
        await nextFrame()
        read(pen)
        if (ended) after++
      }
      socket.removeEventListener('message', hear)
      return { frames, ended }
    },
    { path, watch, left: box.x, top: box.y },
  )
  expect(ended, 'the server closed the drag').toBe(true)
  return frames
}

/** `moves` places after `from`, by `offset` of the share of the way gone. */
const pathFrom = (from: Point, moves: number, offset: (t: number) => Point): Point[] =>
  Array.from({ length: moves + 1 }, (_, i) => ({ x: from.x + offset(i / moves).x, y: from.y + offset(i / moves).y }))

/**
 * The client's sketch is the server's: every point and radius as the client draws them now, against what the server's
 * session answers to a `sketch.state` asked after they were read.
 */
async function expectServersSketch(page: Page): Promise<ServerSketch['sketch']> {
  const heard = received.get(page)!
  const last = heard.at(-1)!.sketch
  const circles = Object.entries(last.entities).flatMap(([id, e]) => (e.r === undefined ? [] : [{ id, c: e.c! }]))
  const drawn = await page.evaluate(
    ({ points, circles }) => {
      const s = window.__freeshapeViewport!.sketch!
      const uv = (kind: 'point' | 'entity', id: string) => {
        const p = s.screenOf(kind, id)!
        return s.uvAt(p.x, p.y)!
      }
      return {
        points: points.map((id) => [id, uv('point', id)] as const),
        radii: circles.map(({ id, c }) => [id, Math.hypot(uv('entity', id)[0] - uv('point', c)[0], uv('entity', id)[1] - uv('point', c)[1])] as const),
      }
    },
    { points: Object.keys(last.points), circles },
  )
  const asked = heard.length
  await page.evaluate(() => (window as unknown as { __socket: WebSocket }).__socket.send(JSON.stringify({ type: 'sketch.state' })))
  await expect.poll(() => heard.slice(asked).some((m) => m.type === 'sketch.state')).toBe(true)
  const server = heard.slice(asked).find((m) => m.type === 'sketch.state')!.sketch

  expect(drawn.points.map(([id]) => id).sort()).toEqual(Object.keys(server.points).sort())
  const apart = drawn.points.flatMap(([id, [u, v]]) => {
    const d = Math.hypot(u - server.points[id]![0], v - server.points[id]![1])
    return d > SAME_MM ? [`point ${id}: ${d} mm`] : []
  })
  const radii = drawn.radii.flatMap(([id, r]) => {
    const d = Math.abs(r - server.entities[id]!.r!)
    return d > SAME_MM ? [`radius ${id}: ${d} mm`] : []
  })
  expect([...apart, ...radii]).toEqual([])
  return server
}

/** Equal, in sketch millimetres: what a round trip through the view's projection may lose (and sketch_session.py _same). */
const SAME_MM = 1e-6

/** The round trips of the drag's answers, as the connection measured and posted them when the drag ended. */
function dragTrips(page: Page): Promise<number[]> {
  return page
    .waitForRequest((r) => r.url().includes('/diagnostics/drag') && r.method() === 'POST')
    .then((r) => (r.postDataJSON() as { samples: { rtt_ms: number }[] }).samples.map((s) => s.rtt_ms))
}

const dist = (a: Point, b: Point): number => Math.hypot(a.x - b.x, a.y - b.y)

/** A new sketch on Top with one rectangle, the Select tool on; returns its top right corner's id and place. */
async function rectangle(page: Page): Promise<{ corner: string; from: Point }> {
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
  return { corner, from: await screenOf(page, 'point', corner) }
}

const PATHS: Record<string, (t: number) => Point> = {
  'in a straight line': (t) => ({ x: 225 * t, y: -157.5 * t }),
  // out and back again, up ever faster with a wiggle: no two frames move alike
  'round a curve and back': (t) => ({ x: 220 * Math.sin(Math.PI * t), y: -150 * t * t - 12 * Math.sin(5 * Math.PI * t) }),
}

for (const [how, offset] of Object.entries(PATHS)) {
  test(`a rectangle corner dragged by pen ${how} is under it in every frame, with the answers 150 ms away`, async ({ page }) => {
    const { corner, from } = await rectangle(page)
    const path = pathFrom(from, 90, offset)
    const trips = dragTrips(page)
    const frames = await penByFrames(page, path, [corner])

    // the delay was in force, and the drag lasted far longer than it
    const ms = await trips
    expect(ms.length).toBeGreaterThan(3)
    expect(Math.min(...ms)).toBeGreaterThanOrEqual(ROUND_TRIP)

    // a pen drags once it has gone 6 px, so the first moves are still an Aim
    const first = frames.findIndex((f) => dist(f.pen, from) > 6)
    expect(first).toBeGreaterThan(0)
    // every frame from there on, those after the lift too (the pen stays where it lifted)
    const apart = frames.slice(first).map((f) => dist(f.at[corner]!, f.pen))
    const most = Math.max(...apart)
    test.info().annotations.push({ type: 'pen distance', description: `${most} px` })
    console.log(`pen distance ${how}: ${most} px over ${apart.length} frames`)
    expect(most).toBeLessThan(1)

    const server = await expectServersSketch(page)
    // and that sketch is the dragged one
    const lifted = (await uvAt(page, path.at(-1)!.x, path.at(-1)!.y))!
    const near = await viewOf(page, lifted)
    expect(dist(await viewOf(page, server.points[corner]!), near)).toBeLessThan(1)
  })
}

test('a circle dragged by its rim ends as the server has it', async ({ page }) => {
  await openApp(page)
  await openNewSketch(page, 'Top')
  await chooseWithRing(page, 'circle')
  await place(page, await screenFor(page, -20, 0))
  await place(page, await screenFor(page, -10, 0))
  await expect.poll(async () => (await readSketch(page)).stats.circles).toBe(1)
  await page.locator('[data-tool="select"]').click()
  await expect.poll(async () => (await readSketch(page)).draw.tool).toBe('select')
  await settledSketch(page)

  const from = await screenFor(page, -10, 0)
  await penByFrames(page, pathFrom(from, 40, (t) => ({ x: 60 * t, y: 0 })), [])
  const server = await expectServersSketch(page)
  const circle = Object.values(server.entities).find((e) => e.r !== undefined)!
  expect(circle.r).toBeGreaterThan(11) // it was 10: the rim was dragged out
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
  const frames = await penByFrames(page, pathFrom(from, 90, (t) => ({ x: 135 * t, y: 90 * t })), ['p2', 'p3'])
  expect(Math.min(...(await trips))).toBeGreaterThanOrEqual(ROUND_TRIP)

  const start = frames[0]!.at
  const off = frames.map(({ at }) => Math.max(Math.abs(at['p2']!.y - start['p2']!.y), Math.abs(at['p3']!.x - at['p2']!.x - (start['p3']!.x - start['p2']!.x))))
  expect(Math.max(...off)).toBeLessThan(0.5)
  // it stands still until the drag is begun, one round trip in, and from then on is under the pen in x in every frame
  const go = frames.findIndex(({ at }) => at['p2']!.x - start['p2']!.x > 1)
  expect(go).toBeGreaterThan(0)
  expect(go).toBeLessThan(frames.length - 30)
  const behind = frames.slice(go).map((f) => Math.abs(f.at['p2']!.x - f.pen.x))
  const most = Math.max(...behind)
  console.log(`pen distance in x, Bracket from the first answer (frame ${go}): ${most} px over ${behind.length} frames`)
  expect(most).toBeLessThan(1)

  await expectServersSketch(page)
})
