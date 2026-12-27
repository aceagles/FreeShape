// @vitest-environment node
import { readFileSync } from 'node:fs'
import { describe, expect, it } from 'vitest'
import { decodeOutputs, isStudio } from '../wire'
import type { FeatureEntry, PartMesh, Sketch, StudioOutputs, Vec3 } from '../wire'
import { ViewCamera, STANDARD_VIEWS } from './camera'
import type { StandardView } from './camera'
import { DEFAULT_KINDS, PickIndex, TOLERANCE } from './pick'
import type { PickKind } from './pick'
import { buildScene } from './scene'
import { curvesOfSketch } from './sketchCurves'

// FS-78: the geometry of a shown sketch can be picked for a dialog's field (a Mate connector on a sketch line, circle,
// arc or point). What is kept per entity, the centre dots, the hit test, and the highlight.

const dir = new URL('../../fixtures/', import.meta.url)
const bytes = readFileSync(new URL('bracket.outputs.fsw', dir))

function studio(): StudioOutputs {
  const out = decodeOutputs(bytes.buffer.slice(bytes.byteOffset, bytes.byteOffset + bytes.byteLength) as ArrayBuffer)
  if (!isStudio(out)) throw new Error('fixture is not a studio')
  return out
}

/** On the plane z = `z`: a construction circle of radius 4 about (40, 0), a line from (0, -6) to (20, -6), a point entity at (30, 30), an arc about (60, 0). */
const DATA = {
  points: { origin: [0, 0], d: [0, -6], e: [20, -6], h: [30, 30], k: [40, 0], n: [60, 0], q: [66, 0], r: [60, 6] },
  entities: {
    open: { type: 'line', p1: 'd', p2: 'e' },
    dot: { type: 'point', p: 'h' },
    ring: { type: 'circle', c: 'k', r: 4, construction: true },
    bow: { type: 'arc', c: 'n', p1: 'q', p2: 'r' },
  },
  constraints: [],
}

const sketch = (id: string, z = 5, data: unknown = DATA): Sketch =>
  ({ id, name: id, plane: { origin: [0, 0, z], xdir: [1, 0, 0], normal: [0, 0, 1] }, sketch: data as Sketch['sketch'], regions: [], names: { face: new Map(), edge: new Map(), vertex: new Map() }, regionNames: [], hash: '', outlines: [] }) as unknown as Sketch

const row = (id: string, more: Partial<FeatureEntry> = {}): FeatureEntry => ({ id, type: 'sketch', label: 'Sketch', name: id, suppressed: false, error: null, folder: null, hidden: false, ...more })

/** A studio with these sketches; without `parts` nothing can hide them. */
const withSketches = (sketches: Sketch[], parts = false): StudioOutputs => ({ ...studio(), ...(parts ? {} : { parts: [], context: [] }), sketches, features: sketches.map((s) => row(s.id)) })

const SKETCH: PickKind[] = ['sketch_line', 'sketch_point']

function rig(out: StudioOutputs, name: StandardView = 'top') {
  const built = buildScene(out, { sketchCentres: true })
  const view = new ViewCamera()
  view.resize(1080, 778)
  view.setBack(STANDARD_VIEWS[name])
  view.fit(built.fitBounds)
  const index = new PickIndex(out, built)
  const at = (p: Vec3) => view.project(p)
  const pick = (p: Vec3, dx = 0, dy = 0, pointer: keyof typeof TOLERANCE = 'mouse', filter: readonly PickKind[] = SKETCH) => index.pick(view, at(p).x + dx, at(p).y + dy, pointer, filter)
  return { built, view, index, pick }
}

describe('what is kept of each entity', () => {
  it('a curve keeps its own polyline (a closed one ends where it starts) and its centre; a point entity its place', () => {
    const c = curvesOfSketch(sketch('S1'))!
    const by = new Map(c.strokes.map((s) => [s.id, s]))
    expect([...by.keys()].sort()).toEqual(['bow', 'dot', 'open', 'ring'])
    expect(by.get('ring')!.centre).toEqual([40, 0, 5])
    expect(by.get('bow')!.centre).toEqual([60, 0, 5])
    expect(by.get('open')!.centre).toBeNull()
    expect(Array.from(by.get('open')!.pts)).toEqual([0, -6, 5, 20, -6, 5])
    const ring = by.get('ring')!.pts
    expect(Array.from(ring.slice(0, 3))).toEqual(Array.from(ring.slice(-3)))
    expect(by.get('dot')).toMatchObject({ point: true, centre: null })
    expect(Array.from(by.get('dot')!.pts)).toEqual([30, 30, 5])
  })

  it('the centres are drawn only when the scene is asked for them', () => {
    const out = withSketches([sketch('S1')])
    const plain = buildScene(out)
    expect(plain.stats.sketchCentres).toBe(0)
    expect(plain.root.getObjectByName('sketch-dots:centres')).toBeUndefined()
    const asked = buildScene(out, { sketchCentres: true })
    expect(asked.stats.sketchCentres).toBe(2)
    expect(asked.root.getObjectByName('sketch-dots:centres')).toBeDefined()
  })
})

describe('picking sketch geometry', () => {
  it('a circle is hit on its rim and at its centre, and both are the circle', () => {
    const r = rig(withSketches([sketch('S1')]))
    const rim = r.pick([44, 0, 5])
    expect(rim).toMatchObject({ kind: 'sketch_line', part: 'S1', key: 'ring', index: -1, name: null })
    expect(rim!.point[0]).toBeCloseTo(44, 6)
    const centre = r.pick([40, 0, 5], 3, 2)
    expect(centre).toMatchObject({ kind: 'sketch_line', part: 'S1', key: 'ring', point: [40, 0, 5] })
  })

  it('a line gives the point of it nearest the pointer, a point entity is a sketch point, empty space nothing', () => {
    const r = rig(withSketches([sketch('S1')]))
    const line = r.pick([15, -6, 5], 0, 3)
    expect(line).toMatchObject({ kind: 'sketch_line', key: 'open' })
    expect(line!.point[0]).toBeCloseTo(15, 6)
    expect(line!.point[1]).toBeCloseTo(-6, 6)
    expect(r.pick([30, 30, 5], 2, 2)).toMatchObject({ kind: 'sketch_point', part: 'S1', key: 'dot', point: [30, 30, 5] })
    expect(r.pick([10, 60, 5])).toBeNull()
  })

  it('a finger reaches further than the mouse', () => {
    const r = rig(withSketches([sketch('S1')]))
    const off = TOLERANCE.mouse.edge + 6
    expect(r.pick([10, -6, 5], 0, off, 'mouse')).toBeNull()
    expect(r.pick([10, -6, 5], 0, off, 'touch')).toMatchObject({ kind: 'sketch_line', key: 'open' })
  })

  it('only a filter that names the kinds picks them: the general selection never does', () => {
    const r = rig(withSketches([sketch('S1')]))
    expect(r.pick([44, 0, 5], 0, 0, 'mouse', DEFAULT_KINDS)?.kind).not.toBe('sketch_line')
    expect(r.pick([30, 30, 5], 0, 0, 'mouse', ['sketch_line'])).toBeNull()
    expect(r.pick([44, 0, 5], 0, 0, 'mouse', ['sketch_point'])).toBeNull()
  })

  it('a sketch the eye hides is not picked', () => {
    const out = withSketches([sketch('S1')])
    const r = rig({ ...out, features: [row('S1', { hidden: true })] })
    expect(r.pick([44, 0, 5])).toBeNull()
  })

  it('geometry behind a face is not picked; from the other side it is', () => {
    const base = studio()
    const mesh = base.parts[0]!.mesh as PartMesh
    // a point of the part, and the part's lowest z: the sketch lies under the part, its point entity below that point
    const i = (mesh.indices[0] as number) * 3
    const j = (mesh.indices[1] as number) * 3
    const k = (mesh.indices[2] as number) * 3
    const cx = ((mesh.positions[i] as number) + (mesh.positions[j] as number) + (mesh.positions[k] as number)) / 3
    const cy = ((mesh.positions[i + 1] as number) + (mesh.positions[j + 1] as number) + (mesh.positions[k + 1] as number)) / 3
    let low = Infinity
    for (let n = 2; n < mesh.positions.length; n += 3) low = Math.min(low, mesh.positions[n] as number)
    const z = low - 40
    const under = sketch('S1', z, { points: { origin: [0, 0], h: [cx, cy] }, entities: { dot: { type: 'point', p: 'h' } }, constraints: [] })
    const out = { ...withSketches([under], true), features: [...base.features, row('S1')] }
    expect(rig(out, 'top').pick([cx, cy, z])).toBeNull()
    expect(rig(out, 'bottom').pick([cx, cy, z])).toMatchObject({ kind: 'sketch_point', key: 'dot' })
  })

  it('a part edge under the pointer wins over sketch geometry further away', () => {
    const base = studio()
    const edge = (base.parts[0]!.mesh as PartMesh).edges[0] as Float32Array
    const p: Vec3 = [edge[0] as number, edge[1] as number, edge[2] as number]
    // a sketch line a few pixels from that edge point, in front of the part as seen from the top
    const r0 = rig(base, 'top')
    const mm = r0.view.scale * 4
    let high = -Infinity
    const m = base.parts[0]!.mesh as PartMesh
    for (let n = 2; n < m.positions.length; n += 3) high = Math.max(high, m.positions[n] as number)
    const near = sketch('S1', high + 5, { points: { origin: [0, 0], a: [p[0] - 30, p[1] + mm], b: [p[0] + 30, p[1] + mm] }, entities: { open: { type: 'line', p1: 'a', p2: 'b' } }, constraints: [] })
    const out = { ...withSketches([near], true), features: [...base.features, row('S1')] }
    const r = rig(out, 'top')
    const s = r.view.project(p)
    const both = r.index.pick(r.view, s.x, s.y, 'mouse', ['edge', 'vertex', 'sketch_line'])
    expect(both === null || both.kind === 'edge' || both.kind === 'vertex').toBe(true)
    expect(r.index.pick(r.view, s.x, s.y, 'mouse', ['sketch_line'])).toMatchObject({ kind: 'sketch_line', key: 'open' })
  })
})

describe('the highlight', () => {
  it('a selected curve draws a cased line and a dot on its centre; a point entity a dot; an unknown entity nothing', () => {
    const built = buildScene(withSketches([sketch('S1')]))
    const looks = built.root.getObjectByName('looks')!
    built.setLook([{ kind: 'sketch_line', part: 'S1', index: -1, key: 'ring' }], null)
    expect(looks.children.map((c) => c.type)).toEqual(['LineSegments2', 'LineSegments2', 'Points', 'Points'])
    built.setLook([{ kind: 'sketch_line', part: 'S1', index: -1, key: 'open' }], null)
    expect(looks.children.map((c) => c.type)).toEqual(['LineSegments2', 'LineSegments2'])
    built.setLook([], { kind: 'sketch_point', part: 'S1', index: -1, key: 'dot' })
    expect(looks.children.map((c) => c.type)).toEqual(['Points'])
    built.setLook([{ kind: 'sketch_line', part: 'S1', index: -1, key: 'gone' }], null)
    expect(looks.children).toHaveLength(0)
  })
})
