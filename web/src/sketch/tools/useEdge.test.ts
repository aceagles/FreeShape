import { afterEach, expect, it, vi } from 'vitest'
import { PointerModule } from '../../input/pointer'
import { ViewCamera } from '../../viewport/camera'
import { uvToView, viewToUv } from '../frame'
import { SketchMode } from '../mode'
import { SketchStore } from '../store'
import type { SketchTransport } from '../store'
import { FRONT, openedMessage, rectAndCircle } from '../testFixture'
import { parseSketchFrame } from '../wire'
import type { FrameEdge, Uv } from '../wire'
import { EditTools, edgeAt, modelEdgeAt } from './edit'

// Use edge with the view tipped to 3D (FS-78). The snag: the round end of a boss, seen at a steep angle as an ellipse about
// 40 px wide and 135 px tall, could not be tapped. The sketch is on Front; the circle (radius 16.875 mm, 135 px across at
// 0.25 mm a pixel) faces the plane 20 mm in front of it, so tipped 72.8 degrees it is drawn 76 px from where it lands on the plane.
const R = 16.875
const H = 20
const C: Uv = [30, 24]
const TIP = Math.acos(40 / 135)
const ring = (n = 72): Uv[] => Array.from({ length: n + 1 }, (_, i) => [C[0] + R * Math.cos((i * 2 * Math.PI) / n), C[1] + R * Math.sin((i * 2 * Math.PI) / n)])
const CIRCLE: FrameEdge = { pick: { part: 'P1', kind: 'edge', index: 3, want: ['edge'] }, points: ring(), height: H, heights: ring().map(() => H) }
// a long straight edge of the face behind, lying in the sketch plane well away from the circle
const LONG: FrameEdge = { pick: { part: 'P1', kind: 'edge', index: 9, want: ['edge'] }, points: [[-200, -60], [200, -60]], height: 0, heights: [0, 0] }
const EDGES = [LONG, CIRCLE]

function tipped(): ViewCamera {
  const view = new ViewCamera()
  view.resize(1080, 778)
  aimCamera(view)
  return view
}
function aimCamera(view: ViewCamera): void {
  // Front's normal is -y; turned about z (the sketch's up) the circle narrows left to right
  view.back.set(Math.sin(TIP), -Math.cos(TIP), 0)
  view.roll = 0
  view.scale = 0.25
  view.target.set(C[0], -H, C[1])
  view.apply()
}
const at = (view: ViewCamera, x: number, y: number) => ({ x, y, toView: (uv: Uv, height = 0) => uvToView(view, FRONT, uv, height) })
/** Where the circle's point at `angle` is drawn. */
const rim = (view: ViewCamera, angle: number) => uvToView(view, FRONT, [C[0] + R * Math.cos(angle), C[1] + R * Math.sin(angle)], H)
/** Sketch millimetres under a pixel, as the mode measures them. */
const mmPerPx = (view: ViewCamera): number => {
  const a = viewToUv(view, FRONT, view.width / 2, view.height / 2)!
  const b = viewToUv(view, FRONT, view.width / 2 + 100, view.height / 2)!
  return Math.hypot(b[0] - a[0], b[1] - a[1]) / 100
}

it('the circle is drawn as the snag showed it: about 40 px wide, 135 px tall, off its place on the plane', () => {
  const view = tipped()
  expect(rim(view, 0).x - rim(view, Math.PI).x).toBeCloseTo(40, 0)
  expect(rim(view, -Math.PI / 2).y - rim(view, Math.PI / 2).y).toBeCloseTo(135, 0)
  const onPlane = uvToView(view, FRONT, [C[0] + R, C[1]])
  expect(Math.abs(rim(view, 0).x - onPlane.x)).toBeGreaterThan(70)
})

it.each([
  ['the right side', 0],
  ['the left side', Math.PI],
  ['the top tip', Math.PI / 2],
  ['the bottom tip', -Math.PI / 2],
  ['between a side and a tip', Math.PI / 3],
])('a finger on %s of the circle where it is drawn takes the circle', (_name, angle) => {
  const view = tipped()
  const p = rim(view, angle)
  expect(modelEdgeAt(EDGES, at(view, p.x, p.y), 'touch')?.pick).toEqual(CIRCLE.pick)
  // a few pixels off the rim, inside the ellipse and out, is still the circle: a finger reaches 22 px
  expect(modelEdgeAt(EDGES, at(view, p.x + 6, p.y + 6), 'touch')?.pick).toEqual(CIRCLE.pick)
  expect(modelEdgeAt(EDGES, at(view, p.x - 6, p.y - 6), 'touch')?.pick).toEqual(CIRCLE.pick)
  // the cause of the snag: measured on the plane, the same tap is nowhere near the circle's outline there
  expect(edgeAt(EDGES, viewToUv(view, FRONT, p.x, p.y)!, 'touch', mmPerPx(view))).toBeNull()
})

it('a pen reaches 10 px on screen whichever way the plane is tipped; a tap away from every edge takes none', () => {
  const view = tipped()
  const side = rim(view, 0)
  const tip = rim(view, Math.PI / 2)
  expect(modelEdgeAt(EDGES, at(view, side.x + 9, side.y), 'pen')?.pick).toEqual(CIRCLE.pick)
  expect(modelEdgeAt(EDGES, at(view, tip.x, tip.y - 9), 'pen')?.pick).toEqual(CIRCLE.pick)
  expect(modelEdgeAt(EDGES, at(view, side.x + 12, side.y), 'pen')).toBeNull()
  expect(modelEdgeAt(EDGES, at(view, tip.x, tip.y - 12), 'pen')).toBeNull()
  expect(modelEdgeAt(EDGES, at(view, side.x + 60, side.y), 'touch')).toBeNull()
  // the place on the plane under the circle, where nothing is drawn, is no edge either
  const under = uvToView(view, FRONT, [C[0] + R, C[1]])
  expect(modelEdgeAt(EDGES, at(view, under.x, under.y), 'touch')).toBeNull()
})

it('the nearer of two edges on screen wins; an edge in the plane is taken where it lies', () => {
  const view = tipped()
  const on = uvToView(view, FRONT, [20, -60])
  expect(modelEdgeAt(EDGES, at(view, on.x, on.y - 5), 'touch')?.pick).toEqual(LONG.pick)
  // an edge the server gave no heights for is taken to lie in the plane
  const bare: FrameEdge = { pick: 'bare', points: LONG.points, height: 0 }
  expect(modelEdgeAt([bare], at(view, on.x, on.y - 5), 'touch')?.pick).toBe('bare')
})

it('square to the plane the circle is taken on its outline, as before', () => {
  const view = new ViewCamera()
  view.resize(1080, 778)
  view.back.set(0, -1, 0)
  view.scale = 0.25
  view.apply()
  const p = uvToView(view, FRONT, [C[0] + R, C[1]], H)
  expect(p).toEqual(uvToView(view, FRONT, [C[0] + R, C[1]]))
  expect(modelEdgeAt(EDGES, at(view, p.x + 15, p.y), 'touch')?.pick).toEqual(CIRCLE.pick)
  expect(modelEdgeAt(EDGES, at(view, p.x + 30, p.y), 'touch')).toBeNull()
})

it('the wire keeps an edge\'s heights when there is one for each point, and drops them otherwise', () => {
  const edge = (heights: unknown) => ({ pick: 1, points: [[0, 0], [5, 0]], height: 4, heights })
  const got = parseSketchFrame({ type: 'sketch.frame', document: 'd1', tab: 't1', frame: FRONT, edges: [edge([4, -4]), edge([4]), edge('no'), { pick: 2, points: [[0, 0]], height: 0 }], revision: 1 })!
  expect(got.edges.map((e) => e.heights)).toEqual([[4, -4], undefined, undefined, undefined])
  expect(got.edges[0]!.height).toBe(4)
})

// ------------------------------------------------------------------------------------------------- through sketch mode
let dispose: () => void = () => {}
afterEach(() => {
  dispose()
  dispose = () => {}
})

function modeRig() {
  const view = new ViewCamera()
  view.resize(1080, 778)
  const sent: Record<string, unknown>[] = []
  const listeners = new Set<(m: Record<string, unknown>) => void>()
  const transport: SketchTransport = {
    send: (m) => (sent.push(m), true),
    onSketch: (l) => (listeners.add(l), () => listeners.delete(l)),
    onHello: () => () => {},
  }
  const store = new SketchStore(transport)
  const parent = document.createElement('div')
  const canvas = document.createElement('canvas')
  canvas.setPointerCapture = vi.fn() as unknown as typeof canvas.setPointerCapture
  parent.append(canvas)
  document.body.append(parent)
  const pointer = new PointerModule(canvas, { view, requestRender: vi.fn(), pickPoint: () => null, modelCentre: () => view.target.clone(), fit: vi.fn() })
  const mode = new SketchMode({ view, pointer, overlayParent: parent, requestRender: vi.fn(), modelBounds: () => null }, store)
  const tool = new EditTools({ sketch: store, transport, openPad: () => {}, closePad: () => {} })
  tool.attach()
  // an empty sketch, as in the snag
  const empty = { ...rectAndCircle(), points: { origin: [0, 0] as Uv }, entities: {}, constraints: [] }
  listeners.forEach((l) => l(openedMessage(empty, FRONT, { edges: EDGES })))
  mode.update()
  store.setNav('3d')
  aimCamera(view)
  mode.update()
  store.chooseTool('use_edge')
  dispose = () => {
    tool.detach()
    mode.dispose()
    pointer.dispose()
    parent.remove()
  }
  let t = 1000
  const tap = (x: number, y: number) => {
    const rect = canvas.getBoundingClientRect()
    const init = { bubbles: true, cancelable: true, pointerId: 1, pointerType: 'touch', clientX: rect.left + x, clientY: rect.top + y }
    const down = new PointerEvent('pointerdown', init)
    Object.defineProperty(down, 'timeStamp', { value: (t += 4000) })
    canvas.dispatchEvent(down)
    const up = new PointerEvent('pointerup', init)
    Object.defineProperty(up, 'timeStamp', { value: t + 50 })
    canvas.dispatchEvent(up)
  }
  return { view, sent, tool, tap }
}

it('Tablet mode, 3D view: a finger tap on the circle where it is drawn sends sketch.use_edge with its pick', () => {
  const r = modeRig()
  for (const angle of [0, Math.PI / 2, Math.PI, -Math.PI / 2]) {
    const p = rim(r.view, angle)
    r.tap(p.x, p.y)
  }
  expect(r.sent).toEqual([0, 1, 2, 3].map(() => ({ type: 'sketch.use_edge', pick: CIRCLE.pick, revision: 3 })))
  expect(r.tool.getState().hint).not.toContain('No model edge')
  // a tap in the open still says there is no edge there
  r.tap(900, 100)
  expect(r.sent).toHaveLength(4)
  expect(r.tool.getState().hint).toContain('No model edge')
})
