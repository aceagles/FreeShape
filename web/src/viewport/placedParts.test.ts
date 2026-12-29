// @vitest-environment node
import { readFileSync } from 'node:fs'
import { Group, Mesh, Plane, Ray, Vector3 } from 'three'
import type { BufferGeometry } from 'three'
import { describe, expect, it } from 'vitest'
import { decodeDisplay, decodeMesh } from '../wire'
import type { DisplayPart, Part, PartMesh, StudioDisplay, StudioOutputs } from '../wire'
import { STANDARD_VIEWS, ViewCamera } from './camera'
import { PickIndex, rayPoint } from './pick'
import { placeMesh, placementOf, PlacedParts } from './placedParts'
import { buildScene, EMPTY_STATS } from './scene'

// The golden display of tests/fixtures/repeated_parts.py: 2 shapes x 4 copies, copy c of shape i centred at
// x = 50 * (c % 5), y = 250 * i + 50 * (c // 5), z = 0 (I2.1 wrote them; scripts/web/display_fixtures.py --check keeps them).
const dir = new URL('../wire/fixtures/', import.meta.url)
const read = (name: string): Uint8Array => new Uint8Array(readFileSync(new URL(name, dir)))

function studio(): StudioDisplay {
  const d = decodeDisplay(read('studio.display.fsw'))
  if (d.kind !== 'studio') throw new Error('not a studio')
  return d as StudioDisplay
}

const meshes = new Map<string, PartMesh>()
const meshOf = (key: string): PartMesh => {
  let m = meshes.get(key)
  if (!m) meshes.set(key, (m = decodeMesh(read(`${key}.fsm1`), key)))
  return m
}

function layer(d: StudioDisplay = studio()): PlacedParts {
  const p = new PlacedParts()
  for (const part of d.parts) p.addPart(part, meshOf(part.mesh))
  return p
}

/** Shape A is shape 0 (the box), the first four parts; copy 3 of it is the fourth. */
const COPY3 = 3
const centre = (shape: number, copy: number): [number, number, number] => [50 * (copy % 5), 250 * shape + 50 * Math.floor(copy / 5), 0]

describe('PlacedParts: one geometry per mesh key', () => {
  it('8 parts over 2 keys make 2 geometries, shared by the copies, each part under its own matrix', () => {
    const d = studio()
    const p = layer(d)
    expect(p.stats).toMatchObject({ parts: 8, hidden: 0, geometries: 2 })
    const byKey = new Map<string, Set<BufferGeometry>>()
    for (const part of d.parts) {
      const o = p.objectOf(part.id)!
      expect(o.matrixAutoUpdate).toBe(false)
      expect(o.matrix.equals(placementOf(part))).toBe(true)
      if (!byKey.has(part.mesh)) byKey.set(part.mesh, new Set())
      byKey.get(part.mesh)!.add(o.geometry)
    }
    expect([...byKey.values()].map((s) => s.size)).toEqual([1, 1])
    for (const [key, set] of byKey) expect([...set][0]).toBe(p.geometryOf(key))
    // each part has its own material
    const mats = new Set(d.parts.map((part) => p.objectOf(part.id)!.material))
    expect(mats.size).toBe(8)
  })

  it('hiding one part leaves 7 drawn and 2 geometries', () => {
    const d = studio()
    const p = layer(d)
    const target = d.parts[COPY3]!
    p.addPart({ ...target, hidden: true }, meshOf(target.mesh))
    expect(p.stats).toMatchObject({ parts: 7, hidden: 1, geometries: 2 })
    expect(p.objectOf(target.id)).toBeNull()
    expect(p.drawnIds).not.toContain(target.id)
    expect(p.root.children.filter((c) => c instanceof Mesh && c.name.startsWith('part:'))).toHaveLength(7)
  })

  it('disposing the layer disposes both geometries once', () => {
    const d = studio()
    const p = layer(d)
    const count = new Map<BufferGeometry, number>()
    for (const key of new Set(d.parts.map((x) => x.mesh))) {
      const g = p.geometryOf(key)!
      count.set(g, 0)
      g.addEventListener('dispose', () => count.set(g, count.get(g)! + 1))
    }
    p.dispose()
    expect([...count.values()]).toEqual([1, 1])
    expect(p.stats).toMatchObject({ parts: 0, geometries: 0 })
  })

  it('a key geometry goes once its last part is removed, not before', () => {
    const d = studio()
    const p = layer(d)
    const key = d.parts[0]!.mesh
    const g = p.geometryOf(key)!
    let disposed = 0
    g.addEventListener('dispose', () => disposed++)
    const ofKey = d.parts.filter((x) => x.mesh === key)
    for (const part of ofKey.slice(1)) p.removePart(part.id)
    expect(disposed).toBe(0)
    p.retain(d.parts.filter((x) => x.mesh !== key).map((x) => x.id))
    expect(disposed).toBe(1)
    expect(p.stats).toMatchObject({ parts: 4, geometries: 1 })
    p.dispose()
    expect(disposed).toBe(1)
  })

  it('a part with face colours draws the shared buffers grouped by its colours', () => {
    const d = studio()
    const p = layer(d)
    const target = d.parts[COPY3]!
    p.addPart({ ...target, faceColors: new Map([[1, [1, 0, 0]]]) }, meshOf(target.mesh))
    const o = p.objectOf(target.id)!
    const shared = p.geometryOf(target.mesh)!
    expect(o.geometry).not.toBe(shared)
    expect(o.geometry.getAttribute('position')).toBe(shared.getAttribute('position'))
    expect(o.geometry.getIndex()).toBe(shared.getIndex())
    expect(Array.isArray(o.material) && o.material.length).toBe(2)
    const mesh = meshOf(target.mesh)
    const [a, b] = mesh.faceRanges[1]!
    expect(o.geometry.groups.find((g) => g.materialIndex === 1)).toMatchObject({ start: a * 3, count: (b - a) * 3 })
    expect(p.stats.geometries).toBe(2)
    // dropping it leaves the shared buffers alone
    let disposed = 0
    shared.addEventListener('dispose', () => disposed++)
    p.removePart(target.id)
    expect(disposed).toBe(0)
    expect(shared.getAttribute('position')).toBeDefined()
  })
})

/** A picker and a camera looking straight down on the layer, fitted to it. */
function rig(p: PlacedParts, d: StudioDisplay) {
  const root = new Group()
  root.add(p.root)
  const view = new ViewCamera()
  view.resize(1024, 768)
  view.setBack(STANDARD_VIEWS.top)
  view.fit(p.fitBounds)
  const index = new PickIndex(d, { root, stats: { ...EMPTY_STATS, planeHalf: 0 } })
  return { root, view, index }
}

describe('PlacedParts: picking a Repeated part', () => {
  it('a ray through copy 3 of shape A hits that part, its top face, at the analytic point', () => {
    const d = studio()
    const p = layer(d)
    const { root, view, index } = rig(p, d)
    const target = d.parts[COPY3]!
    const [cx, cy] = centre(0, COPY3)
    const top = target.bbox[1][2]
    const want = new Vector3(cx, cy, top)
    // the top face of the box: z = its half height (it is centred on its origin)
    expect(top).toBeCloseTo(2.5, 5)
    const at = view.project([want.x, want.y, want.z])
    const hit = index.pick(view, at.x, at.y, 'mouse', ['face'])
    expect(hit).not.toBeNull()
    expect(hit!.kind).toBe('face')
    expect(hit!.part).toBe(target.id)
    const mesh = meshOf(target.mesh)
    // the face hit is the one whose triangles are the box's top (+z normal)
    const [a] = mesh.faceRanges[hit!.index]!
    expect(mesh.normals[(mesh.indices[3 * a] as number) * 3 + 2]).toBeCloseTo(1, 5)
    expect(new Vector3(...hit!.point).distanceTo(want)).toBeLessThan(1e-3)
    // the renderer's own ray cast (rayPoint) places the hit too
    expect(rayPoint(root, new Ray(new Vector3(cx, cy, 1000), new Vector3(0, 0, -1)))!.distanceTo(want)).toBeLessThan(1e-3)
    // the other copies of the same mesh are hit where they sit, each by its own id
    for (let c = 0; c < 4; c++) {
      const [x, y] = centre(0, c)
      const q = view.project([x, y, top])
      expect(index.pick(view, q.x, q.y, 'mouse', ['face'])!.part).toBe(d.parts[c]!.id)
    }
    expect(index.partIds).toHaveLength(8)
  })

  it('an edge of copy 3 is named by its index, with the point where it sits', () => {
    const d = studio()
    const p = layer(d)
    const { view, index } = rig(p, d)
    const target = d.parts[COPY3]!
    const [cx, cy] = centre(0, COPY3)
    const want = new Vector3(cx, cy + target.bbox[1][1] - cy, target.bbox[1][2])
    const at = view.project([want.x, want.y, want.z])
    const hit = index.pick(view, at.x, at.y, 'mouse', ['edge'])
    expect(hit?.kind).toBe('edge')
    expect(hit!.part).toBe(target.id)
    expect(new Vector3(...hit!.point).distanceTo(want)).toBeLessThan(1e-3)
    // that edge, in the mesh's own frame, runs along x at the box's +y, +z corner
    const poly = meshOf(target.mesh).edges[hit!.index]!
    for (let i = 0; i < poly.length; i += 3) {
      expect(poly[i + 1]).toBeCloseTo(target.bbox[1][1] - cy, 5)
      expect(poly[i + 2]).toBeCloseTo(target.bbox[1][2], 5)
    }
  })

  it('hiding a part takes it out of picking', () => {
    const d = studio()
    const p = layer(d)
    const target = d.parts[COPY3]!
    p.addPart({ ...target, hidden: true }, meshOf(target.mesh))
    const { view, index } = rig(p, d)
    const [cx, cy] = centre(0, COPY3)
    const at = view.project([cx, cy, 2.5])
    expect(index.pick(view, at.x, at.y, 'mouse', ['face'])).toBeNull()
    expect(index.partIds).not.toContain(target.id)
  })

  it('selection and hover highlight the part; a face overlay is drawn where the part sits', () => {
    const d = studio()
    const p = layer(d)
    const target = d.parts[COPY3]!
    expect(p.setLook([{ kind: 'part', part: target.id, index: -1 }], null)).toBe(target.id)
    const looks = p.root.children.find((c) => c.name === 'looks')!
    p.setLook([{ kind: 'face', part: target.id, index: 0 }], { kind: 'part', part: d.parts[0]!.id, index: -1 })
    expect(looks.children.length).toBeGreaterThan(0)
    for (const o of looks.children) {
      expect(o.matrixAutoUpdate).toBe(false)
      expect(o.matrix.equals(placementOf(target))).toBe(true)
    }
    p.setLook([], null)
    expect(looks.children).toHaveLength(0)
  })
})

/** The same parts as a Part Studio's outputs, each with its own mesh placed in advance (no sharing). */
function prePlaced(d: StudioDisplay): StudioOutputs {
  const parts: Part[] = d.parts.map((dp: DisplayPart) => {
    const m = meshOf(dp.mesh)
    const matrix = placementOf(dp)
    // the placed corners kept in double precision (a Float64Array read as numbers): what is compared is the placement, not float32 storage
    const positions = new Float64Array(m.positions.length)
    const v = new Vector3()
    for (let i = 0; i < positions.length; i += 3) {
      v.set(m.positions[i]!, m.positions[i + 1]!, m.positions[i + 2]!).applyMatrix4(matrix)
      positions.set([v.x, v.y, v.z], i)
    }
    const mesh = { ...m, positions: positions as unknown as Float32Array, edges: [] }
    return { ...dp, mesh } as unknown as Part
  })
  return { ...d, parts, context: [] } as unknown as StudioOutputs
}

describe('PlacedParts: bounds and fit-to-view use the placed position', () => {
  it('fit-to-view over the 8 parts gives the camera a fit over unshared pre-placed meshes gives', () => {
    const d = studio()
    const p = layer(d)
    const ref = buildScene(prePlaced(d))
    for (const k of [0, 1, 2] as const) {
      expect(p.modelBounds.lo[k]).toBeCloseTo(ref.bounds.lo[k], 9)
      expect(p.modelBounds.hi[k]).toBeCloseTo(ref.bounds.hi[k], 9)
    }
    for (const name of ['iso', 'top', 'front'] as const) {
      const a = new ViewCamera()
      const b = new ViewCamera()
      for (const v of [a, b]) {
        v.resize(1024, 768)
        v.setBack(STANDARD_VIEWS[name])
      }
      a.fit(p.fitBounds)
      b.fit(ref.fitBounds)
      const sa = a.state()
      const sb = b.state()
      const nums = (s: typeof sa) => [...s.target, s.scale, ...s.back, ...s.up, s.roll]
      const na = nums(sa)
      const nb = nums(sb)
      na.forEach((x, i) => expect(Math.abs(x - nb[i]!)).toBeLessThan(1e-6))
    }
    ref.dispose()
  })

  it('a part whose mesh has not arrived is left out of the bounds until it does', () => {
    const d = studio()
    const p = new PlacedParts()
    expect(p.hasModel).toBe(false)
    const [a, b] = [d.parts.filter((x) => x.mesh === d.parts[0]!.mesh), d.parts.filter((x) => x.mesh !== d.parts[0]!.mesh)]
    for (const part of a) p.addPart(part, meshOf(part.mesh))
    expect(p.hasModel).toBe(true)
    // shape A's copies only: nothing of shape B's row at y = 250
    expect(p.modelBounds.hi[1]).toBeLessThan(10)
    for (const part of b!) p.addPart(part, meshOf(part.mesh))
    expect(p.modelBounds.hi[1]).toBeGreaterThan(250)
  })

  it('a rotated placement bounds the placed vertices, not the placed box of the mesh', () => {
    const d = studio()
    const part = d.parts[COPY3]!
    // a quarter turn about z, then the copy's own translation
    const loc = [0, -1, 0, 150, 1, 0, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1]
    const p = new PlacedParts()
    p.addPart({ ...part, loc }, meshOf(part.mesh))
    const b = p.modelBounds
    // the box is 7.77 x 6 in its frame: turned, its x extent is the 6
    expect(b.hi[0] - b.lo[0]).toBeCloseTo(part.bbox[1][1] - part.bbox[0][1], 5)
    expect(b.hi[1] - b.lo[1]).toBeCloseTo(part.bbox[1][0] - part.bbox[0][0], 5)
  })
})

describe('PlacedParts.sync: a manifest at a time (card I2.4)', () => {
  const source = (held: ReadonlySet<string>) => ({ get: (key: string) => (held.has(key) ? meshOf(key) : undefined) })

  it('draws the parts whose mesh is held, then the rest as their meshes arrive, never redrawing one already drawn', () => {
    const d = studio()
    const [a, b] = [...new Set(d.parts.map((x) => x.mesh))] as [string, string]
    const p = new PlacedParts()
    expect(p.sync(d.parts, source(new Set()))).toBe(false)
    expect(p.stats.parts).toBe(0)
    expect(p.complete(d.parts)).toBe(false)
    expect(p.sync(d.parts, source(new Set([a])))).toBe(true)
    expect(p.stats.parts).toBe(4)
    const drawnA = d.parts.filter((x) => x.mesh === a).map((x) => p.objectOf(x.id))
    expect(p.sync(d.parts, source(new Set([a, b])))).toBe(true)
    expect(p.stats).toMatchObject({ parts: 8, geometries: 2 })
    expect(d.parts.filter((x) => x.mesh === a).map((x) => p.objectOf(x.id))).toEqual(drawnA)
    expect(p.complete(d.parts)).toBe(true)
    // the same manifest again changes nothing
    expect(p.sync(d.parts, source(new Set([a, b])))).toBe(false)
  })

  it('removes the parts a manifest no longer lists; a renamed part keeps its drawing; a new colour or alpha redraws it', () => {
    const d = studio()
    const all = source(new Set(d.parts.map((x) => x.mesh)))
    const p = new PlacedParts()
    p.sync(d.parts, all)
    const [first, second] = d.parts as [DisplayPart, DisplayPart]
    const before = p.objectOf(first.id)
    expect(p.sync([{ ...first, name: 'Renamed' }, ...d.parts.slice(1)], all)).toBe(false)
    expect(p.objectOf(first.id)).toBe(before)
    expect(p.sync([{ ...first, color: [1, 0, 0] }, ...d.parts.slice(1)], all)).toBe(true)
    expect(p.objectOf(first.id)).not.toBe(before)
    const seeThrough = p.objectOf(second.id)
    p.sync(d.parts, all, (x) => (x.id === second.id ? 0.3 : 1))
    expect(p.objectOf(second.id)).not.toBe(seeThrough)
    expect((p.objectOf(second.id)!.material as unknown as { uniforms: { alpha: { value: number } } }).uniforms.alpha.value).toBe(0.3)
    expect(p.sync(d.parts.slice(4), all)).toBe(true)
    expect(p.stats.parts).toBe(4)
  })

  it('a part whose new mesh has not arrived keeps its old drawing; a hidden part needs no mesh; a failed key counts as complete', () => {
    const d = studio()
    const keys = new Set(d.parts.map((x) => x.mesh))
    const p = new PlacedParts()
    p.sync(d.parts, source(keys))
    const [first] = d.parts as [DisplayPart]
    const edited = [{ ...first, hash: 'new', mesh: 'not-here' }, ...d.parts.slice(1)]
    p.sync(edited, source(keys))
    expect(p.objectOf(first.id)).not.toBeNull()
    expect(p.complete(edited)).toBe(false)
    expect(p.complete(edited, (k) => k === 'not-here')).toBe(true)
    const hidden = [{ ...first, hidden: true, mesh: 'not-here' }, ...d.parts.slice(1)]
    expect(p.sync(hidden, source(new Set()))).toBe(true)
    expect(p.stats).toMatchObject({ parts: 7, hidden: 1 })
    expect(p.complete(hidden)).toBe(true)
  })

  it('placeMesh puts a mesh\'s points where its placement says', () => {
    const d = studio()
    const part = d.parts[COPY3]!
    const placed = placeMesh(meshOf(part.mesh), placementOf(part))
    const p = new PlacedParts()
    p.addPart(part, meshOf(part.mesh))
    const lo = [Infinity, Infinity, Infinity]
    const hi = [-Infinity, -Infinity, -Infinity]
    for (let i = 0; i < placed.positions.length; i += 3) for (let k = 0; k < 3; k++) {
      lo[k] = Math.min(lo[k]!, placed.positions[i + k]!)
      hi[k] = Math.max(hi[k]!, placed.positions[i + k]!)
    }
    expect(hi.map((v, k) => v - lo[k]!)).toEqual(p.extentOf(part.id)!.map((v) => expect.closeTo(v, 4)))
    const [cx, cy] = centre(0, COPY3)
    expect((lo[0]! + hi[0]!) / 2).toBeCloseTo(cx, 3)
    expect((lo[1]! + hi[1]!) / 2).toBeCloseTo(cy, 3)
  })
})

describe('PlacedParts.keptBy: a section plane cuts the parts where they sit (card I5.3)', () => {
  it('x >= 125 keeps the copies in the columns at 150 and 200 and none of those in 0..100', () => {
    const d = studio()
    const p = layer(d)
    // the golden display has copies in columns 0..3 (4 copies a shape): only column x = 150 is past the plane
    const kept = p.keptBy(new Plane(new Vector3(1, 0, 0), -125))
    const want = d.parts.filter((part) => part.bbox[1][0]! >= 125).map((part) => part.id)
    expect([...kept].sort()).toEqual([...want].sort())
    expect(kept.length).toBeGreaterThan(0)
    expect(kept.length).toBeLessThan(d.parts.length)
    // the other side of the same plane keeps the rest
    const other = p.keptBy(new Plane(new Vector3(-1, 0, 0), 125))
    expect(kept.length + other.length).toBe(d.parts.length)
    // copies of one shape share a mesh at the origin; the cut follows each copy's own placement, so every shape is split across the plane
    for (const key of new Set(d.parts.map((q) => q.mesh))) {
      const copies = d.parts.filter((q) => q.mesh === key).map((q) => q.id)
      expect(copies.filter((id) => kept.includes(id)).length, key).toBeGreaterThan(0)
      expect(copies.filter((id) => other.includes(id)).length, key).toBeGreaterThan(0)
    }
  })

  it('a hidden part is not kept', () => {
    const d = studio()
    const p = new PlacedParts()
    const hidden = d.parts[3]!.id
    for (const part of d.parts) p.addPart({ ...part, hidden: part.id === hidden }, meshOf(part.mesh))
    // a plane every part is on the kept side of (x >= -1000)
    const kept = p.keptBy(new Plane(new Vector3(1, 0, 0), 1000))
    expect(kept).toHaveLength(d.parts.length - 1)
    expect(kept).not.toContain(hidden)
  })
})
