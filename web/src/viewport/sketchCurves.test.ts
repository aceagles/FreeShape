import { readFileSync } from 'node:fs'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { Vector3 } from 'three'
import type { Group, Points, PointsMaterial } from 'three'
import type { LineSegments2 } from 'three/addons/lines/LineSegments2.js'
import { SelectionStore } from '../selection/store'
import { SketchStore } from '../sketch/store'
import type { SketchTransport } from '../sketch/store'
import { openedMessage } from '../sketch/testFixture'
import { sceneColor, sceneDraw } from '../theme/tokens'
import { decodeOutputs, isStudio } from '../wire'
import type { FeatureEntry, Sketch, StudioOutputs } from '../wire'
import { ViewportController } from './controller'
import { buildScene } from './scene'
import { curveLift, curvesOfSketch, helperIds, shownSketchCurves } from './sketchCurves'

// Card F40: the curves of a shown sketch are drawn in the 3D view. What is built per sketch, which sketches draw, the
// objects and their materials, the lift that keeps them on top of a face in their plane, and the open sketch.
vi.mock('three', async (orig) => {
  const three = await orig<typeof import('three')>()
  class FakeRenderer {
    setClearColor() {}
    setPixelRatio() {}
    setSize() {}
    render() {}
    dispose() {}
  }
  return { ...three, WebGLRenderer: FakeRenderer }
})

beforeEach(() => vi.stubGlobal('ResizeObserver', class { observe() {} disconnect() {} }))
afterEach(() => vi.unstubAllGlobals())

// read by path from the package folder (vitest's root): under jsdom `import.meta.url` is not a file URL
const bytes = readFileSync('fixtures/bracket.outputs.fsw')

function studio(): StudioOutputs {
  const out = decodeOutputs(bytes.buffer.slice(bytes.byteOffset, bytes.byteOffset + bytes.byteLength) as ArrayBuffer)
  if (!isStudio(out)) throw new Error('fixture is not a studio')
  return out
}

/**
 * A sketch on the plane z = 5 (x along X): a closed triangle, an open line, a construction line, a point entity, a circle,
 * and a centre rectangle's diagonal (a helper: construction, between corners of ordinary lines, named by a midpoint).
 */
const DATA = {
  points: { origin: [0, 0], a: [0, 0], b: [20, 0], c: [10, 16], d: [0, -6], e: [20, -6], f: [0, 20], g: [20, 20], h: [30, 30], k: [40, 0], m: [10, 0] },
  entities: {
    l1: { type: 'line', p1: 'a', p2: 'b' },
    l2: { type: 'line', p1: 'b', p2: 'c' },
    l3: { type: 'line', p1: 'c', p2: 'a' },
    open: { type: 'line', p1: 'd', p2: 'e' },
    con: { type: 'line', p1: 'f', p2: 'g', construction: true },
    dot: { type: 'point', p: 'h' },
    ring: { type: 'circle', c: 'k', r: 4 },
    diagonal: { type: 'line', p1: 'a', p2: 'c', construction: true },
    flagged: { type: 'line', p1: 'f', p2: 'h', construction: true, helper: true },
  },
  constraints: [{ id: 'c1', type: 'midpoint', refs: ['m', 'diagonal'] }],
}

const sketch = (id: string, data: unknown = DATA): Sketch => ({ id, name: id, plane: { origin: [0, 0, 5], xdir: [1, 0, 0], normal: [0, 0, 1] }, sketch: data as Sketch['sketch'], regions: [], names: {} as Sketch['names'], regionNames: [], hash: '' })

const row = (id: string, more: Partial<FeatureEntry> = {}): FeatureEntry => ({ id, type: 'sketch', label: 'Sketch', name: id, suppressed: false, error: null, folder: null, hidden: false, ...more })

const withSketches = (sketches: Sketch[], rows: FeatureEntry[]): StudioOutputs => ({ ...studio(), sketches, features: rows })

describe('what is built of one sketch', () => {
  it('ordinary curves are solid segments, construction curves their own set, a point entity a dot, helpers nothing', () => {
    const c = curvesOfSketch(sketch('S1'))!
    expect(helperIds(DATA as never)).toEqual(new Set(['diagonal', 'flagged']))
    // three sides, the open line, and the circle's 64 sides: two points each, on the plane z = 5
    expect(c.ordinary.segments.length).toBe((3 + 1 + 64) * 6)
    expect(Array.from(c.ordinary.segments.slice(0, 6))).toEqual([0, 0, 5, 20, 0, 5])
    expect(Array.from(c.construction.segments)).toEqual([0, 20, 5, 20, 20, 5])
    expect(Array.from(c.ordinary.dots)).toEqual([30, 30, 5])
    expect(c.construction.dots.length).toBe(0)
    expect(c.marks.map((m) => [m.id, m.construction])).toEqual([['l1', false], ['l2', false], ['l3', false], ['open', false], ['con', true], ['dot', false], ['ring', false]])
    // a mark is a point of its curve: the middle of a line
    expect(c.marks.find((m) => m.id === 'open')!.at).toEqual([10, -6, 5])
    expect(c.marks.find((m) => m.id === 'con')!.at).toEqual([10, 20, 5])
  })

  it('a sketch with no regions still has its curves, and one that cannot be read or is empty has none', () => {
    const open = { points: { origin: [0, 0], a: [0, 0], b: [5, 5] }, entities: { l: { type: 'line', p1: 'a', p2: 'b' } }, constraints: [] }
    expect(curvesOfSketch(sketch('S1', open))!.ordinary.segments.length).toBe(6)
    expect(curvesOfSketch(sketch('S1', { nonsense: true }))).toBeNull()
    expect(curvesOfSketch(sketch('S1', { points: { origin: [0, 0] }, entities: {}, constraints: [] }))).toBeNull()
  })

  it('a text draws its letters as closed curves from the outlines the server sent, and nothing when it sent none (I3.14)', () => {
    const data = { points: { origin: [0, 0], a: [2, 3] }, entities: { t1: { type: 'text', p: 'a', text: 'I', size: 10 } }, constraints: [] }
    const letters = { t1: [[[2, 3], [4, 3], [4, 13], [2, 13]], [[6, 3], [7, 3], [7, 4]]] as ReadonlyArray<readonly [number, number]>[] }
    const c = curvesOfSketch({ ...sketch('S1', data), textOutlines: letters })!
    // two closed loops: four sides and three, two points each, on the plane z = 5
    expect(c.ordinary.segments.length).toBe((4 + 3) * 6)
    expect(Array.from(c.ordinary.segments.slice(0, 6))).toEqual([2, 3, 5, 4, 3, 5])
    expect(curvesOfSketch(sketch('S1', data))).toBeNull()
  })

  it('follows the sketch plane: x along the plane x, y along normal cross x', () => {
    const sk = { ...sketch('S1', { points: { a: [1, 2], b: [3, 2] }, entities: { l: { type: 'line', p1: 'a', p2: 'b' } }, constraints: [] }), plane: { origin: [10, 0, 0], xdir: [0, 1, 0], normal: [1, 0, 0] } } as Sketch
    expect(Array.from(curvesOfSketch(sk)!.ordinary.segments)).toEqual([10, 1, 2, 10, 3, 2])
  })
})

describe('which sketches draw', () => {
  it('a shown sketch draws; a hidden or a suppressed one draws nothing', () => {
    const out = withSketches([sketch('S1'), sketch('S2'), sketch('S3')], [row('S1'), row('S2', { hidden: true }), row('S3', { suppressed: true })])
    expect(shownSketchCurves(out).map((c) => c.sketch)).toEqual(['S1'])
    const built = buildScene(out)
    const group = built.root.getObjectByName('sketch-curves') as Group
    expect(group.children.map((g) => g.name)).toEqual(['sketch-curves:S1'])
    expect(built.stats).toMatchObject({ sketchCurves: 7, sketchConstruction: 1 })
    built.dispose()
    const none = buildScene(withSketches([sketch('S1')], [row('S1', { hidden: true })]))
    expect((none.root.getObjectByName('sketch-curves') as Group).children).toHaveLength(0)
    expect(none.stats).toMatchObject({ sketchCurves: 0, sketchConstruction: 0 })
    none.dispose()
  })
})

describe('the drawn objects', () => {
  const srgb = (c: { clone(): { convertLinearToSRGB(): { toArray(): number[] } } }) => c.clone().convertLinearToSRGB().toArray().map((v) => Math.round(v * 100) / 100)

  it('ordinary curves are wide solid lines in the sketch colour, construction curves dashed and grey, a point a dot', () => {
    const built = buildScene(withSketches([sketch('S1')], [row('S1')]))
    const g = built.root.getObjectByName('sketch-curves:S1') as Group
    const solid = g.getObjectByName('sketch-lines:ordinary') as LineSegments2
    const dashed = g.getObjectByName('sketch-lines:construction') as LineSegments2
    const dots = g.getObjectByName('sketch-dots:ordinary') as Points
    expect(solid.material.linewidth).toBe(sceneDraw.sketchWidth)
    expect(solid.material.dashed).toBe(false)
    // the colour goes in as linear, because the material encodes to sRGB: it reaches the screen as the token
    expect(srgb(solid.material.color)).toEqual([...sceneColor.sketchCurve])
    expect(dashed.material.dashed).toBe(true)
    expect(dashed.material.linewidth).toBe(sceneDraw.sketchConstructionWidth)
    expect(dashed.material.dashSize).toBe(sceneDraw.sketchDash)
    expect(srgb(dashed.material.color)).toEqual([...sceneColor.sketchConstruction])
    expect((dots.material as PointsMaterial).size).toBe(sceneDraw.sketchDot)
    expect(Array.from(dots.geometry.getAttribute('position').array)).toEqual([30, 30, 5])
    // hidden by a solid in front, and never see-through or blended
    for (const m of [solid.material, dashed.material, dots.material as PointsMaterial]) expect([m.depthTest, m.depthWrite, m.transparent]).toEqual([true, true, false])
    // dashes keep their length on screen, widths follow the view's size
    built.update(800, 600, 0.25)
    expect(dashed.material.dashScale).toBe(4)
    expect([solid.material.resolution.x, solid.material.resolution.y]).toEqual([800, 600])
    built.dispose()
  })

  it('the region fill is still drawn, at the opacity of the desktop, with no line of its own', () => {
    const built = buildScene(studio())
    const regions = built.root.getObjectByName('sketch-regions') as Group
    for (const child of regions.children) {
      expect(child.type).toBe('Mesh')
      expect(((child as unknown as { material: { opacity: number } }).material).opacity).toBe(sceneDraw.sketchRegionAlpha)
    }
    expect(regions.children).toHaveLength(built.stats.sketchRegions)
    built.dispose()
  })

  it('each sketch is moved toward the viewer by its lift, and by nothing sideways', () => {
    const built = buildScene(withSketches([sketch('S1')], [row('S1')]))
    const g = built.root.getObjectByName('sketch-curves:S1') as Group
    const back = new Vector3(0, -1, 1).normalize()
    built.update(1024, 768, 0.2, { back, reach: 1000 })
    const lift = curveLift([0, 0, 1], [back.x, back.y, back.z], 0.2)
    expect(lift).toBeGreaterThan(0)
    expect(g.position.distanceTo(back.clone().multiplyScalar(lift))).toBeLessThan(1e-9)
    built.dispose()
  })
})

describe('curveLift', () => {
  const widest = Math.max(sceneDraw.sketchWidth, sceneDraw.sketchDot) / 2
  it('looking straight at the sketch it is a fraction of a pixel of depth', () => {
    const l = curveLift([0, 0, 1], [0, 0, 1], 0.2)
    expect(l).toBeGreaterThan(0)
    expect(l).toBeLessThan(0.2)
    // from behind it is the same
    expect(curveLift([0, 0, 1], [0, 0, -1], 0.2)).toBeCloseTo(l, 12)
  })

  it('tilted, it covers the depth a face in the plane gains across half the widest thing drawn', () => {
    for (const degrees of [30, 60, 80, 84]) {
      const t = (degrees * Math.PI) / 180
      const lift = curveLift([0, 0, 1], [Math.sin(t), 0, Math.cos(t)], 0.2)
      expect(lift, `${degrees} degrees`).toBeGreaterThan(widest * 0.2 * Math.tan(t))
    }
  })

  it('grows with the zoom, stops growing near edge on, and never passes the reach', () => {
    const tilted: [number, number, number] = [Math.sin(1), 0, Math.cos(1)]
    expect(curveLift([0, 0, 1], tilted, 2)).toBeCloseTo(10 * curveLift([0, 0, 1], tilted, 0.2), 9)
    const edgeOn = curveLift([0, 0, 1], [1, 0, 0], 0.2)
    expect(Number.isFinite(edgeOn)).toBe(true)
    expect(curveLift([0, 0, 1], [Math.sin(1.55), 0, Math.cos(1.55)], 0.2)).toBeCloseTo(edgeOn, 9)
    expect(curveLift([0, 0, 1], [1, 0, 0], 50, 30)).toBe(30)
    expect(curveLift([0, 0, 0], [1, 0, 0], 0.2)).toBe(0)
  })
})

describe('with a sketch open', () => {
  it('the committed sketches draw no curves (the open sketch draws itself), and draw them again when it closes', () => {
    let listener: (m: Record<string, unknown>) => void = () => {}
    const transport: SketchTransport = { send: () => true, onSketch: (l) => ((listener = l), () => {}), onHello: () => () => {} }
    const store = new SketchStore(transport)
    const canvas = document.createElement('canvas')
    document.body.append(canvas)
    const c = new ViewportController(canvas, new SelectionStore())
    c.resize(1024, 768)
    c.setOutputs(withSketches([sketch('S1')], [row('S1')]))
    const group = () => (c as unknown as { built: { root: Group } }).built.root.getObjectByName('sketch-curves') as Group
    const screens = () => window.__freeshapeViewport!.sketchCurveScreens()
    expect(group().visible).toBe(true)
    expect(screens().map((s) => s.id)).toEqual(['l1', 'l2', 'l3', 'open', 'con', 'dot', 'ring'])
    expect(screens().filter((s) => s.construction).map((s) => s.id)).toEqual(['con'])

    store.open({ document: 'd1', tab: 't1', plane: { kind: 'std', name: 'Front' } })
    listener(openedMessage())
    c.setSketch(store)
    expect(group().visible).toBe(false)
    expect(screens()).toEqual([])
    // a rebuild while the sketch is open keeps them out
    c.setOutputs(withSketches([sketch('S1')], [row('S1')]))
    expect(group().visible).toBe(false)

    listener({ type: 'sketch.committed', document: 'd1', tab: 't1', feature: 'F9', rebuilt: [], revision: 2 })
    c.setSketch(null)
    expect(group().visible).toBe(true)
    expect(screens()).toHaveLength(7)
    c.dispose()
  })
})
