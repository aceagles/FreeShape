// @vitest-environment node
import { readFileSync } from 'node:fs'
import { Mesh, DoubleSide, Vector3 } from 'three'
import type { MeshBVH } from 'three-mesh-bvh'
import { describe, expect, it } from 'vitest'
import { decodeOutputs, elementName, isStudio } from '../wire'
import type { Part, PartMesh, StudioOutputs } from '../wire'
import { ViewCamera } from './camera'
import { STANDARD_VIEWS } from './camera'
import type { StandardView } from './camera'
import { PickIndex, TOLERANCE, viewRay } from './pick'
import type { DatumPick, ElementPick, PickHit, PickKind } from './pick'
import { buildScene } from './scene'

const dir = new URL('../../fixtures/', import.meta.url)
const bytes = readFileSync(new URL('bracket.outputs.fsw', dir))

function studio(): StudioOutputs {
  const buf = bytes.buffer.slice(bytes.byteOffset, bytes.byteOffset + bytes.byteLength) as ArrayBuffer
  const out = decodeOutputs(buf)
  if (!isStudio(out)) throw new Error('fixture is not a studio')
  return out
}

interface Rig {
  out: StudioOutputs
  built: ReturnType<typeof buildScene>
  view: ViewCamera
  index: PickIndex
  part: Part
}

/** The scene, a camera of a fixed size looking along a standard view (fitted), and its picker. */
function rig(width: number, height: number, name: StandardView, out: StudioOutputs = studio()): Rig {
  const built = buildScene(out)
  const view = new ViewCamera()
  view.resize(width, height)
  view.setBack(STANDARD_VIEWS[name])
  view.fit(built.fitBounds)
  return { out, built, view, index: new PickIndex(out, built), part: out.parts[0] as Part }
}

const pickAs = (r: Rig, x: number, y: number, kind: keyof typeof TOLERANCE, filter?: PickKind[]) => r.index.pick(r.view, x, y, kind, filter)
const screen = (r: Rig, p: readonly number[]) => r.view.project([p[0]!, p[1]!, p[2]!])
const is = (h: PickHit | null, kind: PickKind, index?: number) => h !== null && h.kind === kind && (index === undefined || h.index === index)

/** Nearest hit of the view's ray on the part, found without PickIndex: the triangle and its distance. */
function rayHit(r: Rig, x: number, y: number) {
  const mesh = r.built.root.children.find((c): c is Mesh => c instanceof Mesh && c.name.startsWith('part:'))!
  const bvh = mesh.userData['bvh'] as MeshBVH
  return bvh.raycastFirst(viewRay(r.view, x, y), DoubleSide)
}

const sizes: [number, number][] = [
  [1024, 768],
  [1366, 1024],
]

describe.each(sizes)('pick on the bracket, view %i x %i', (w, h) => {
  it('a ray through the middle of a face returns that face and its Element name', () => {
    const r = rig(w, h, 'iso')
    const mesh = r.part.mesh as PartMesh
    let found = 0
    // each face's biggest triangle, taken at its centre: a point the face owns; keep those no edge or vertex is near
    for (let f = 0; f < mesh.faceRanges.length; f++) {
      const [a, b] = mesh.faceRanges[f] as [number, number]
      let bestC: Vector3 | null = null
      let bestArea = 0
      for (let t = a; t < b; t++) {
        const v = [0, 1, 2].map((k) => {
          const i = (mesh.indices[3 * t + k] as number) * 3
          return new Vector3(mesh.positions[i], mesh.positions[i + 1], mesh.positions[i + 2])
        }) as [Vector3, Vector3, Vector3]
        const area = new Vector3().crossVectors(v[1].clone().sub(v[0]), v[2].clone().sub(v[0])).length()
        if (area > bestArea) {
          bestArea = area
          bestC = v[0].clone().add(v[1]).add(v[2]).divideScalar(3)
        }
      }
      if (!bestC) continue
      const s = screen(r, [bestC.x, bestC.y, bestC.z])
      const only = pickAs(r, s.x, s.y, 'pen', ['face'])
      // the ray may meet another face first (this one is hidden here); only a face that is seen counts
      if (!is(only, 'face', f)) continue
      found++
      const hit = only as ElementPick
      expect(hit.part).toBe(r.part.id)
      expect(hit.name).toBe(elementName(r.part, 'face', f))
      expect(hit.name).toBeTruthy()
      expect(hit.distancePx).toBeNull()
      // the triangle the ray meets is one of this face's own (the BVH keeps the index buffer in the server's order)
      const tri = rayHit(r, s.x, s.y)!.faceIndex!
      expect(tri).toBeGreaterThanOrEqual(a)
      expect(tri).toBeLessThan(b)
      expect(mesh.triangleFace[tri]).toBe(f)
      // the point is on the ray's line: it projects back to the pointer
      const back = screen(r, hit.point)
      expect(Math.hypot(back.x - s.x, back.y - s.y)).toBeLessThan(1e-3)
    }
    expect(found).toBeGreaterThanOrEqual(4)
  })

  it('does not reorder the response\'s index buffer', () => {
    const out = studio()
    const before = Array.from((out.parts[0]!.mesh as PartMesh).indices)
    rig(w, h, 'iso', out)
    expect(Array.from((out.parts[0]!.mesh as PartMesh).indices)).toEqual(before)
  })

  /**
   * A long edge seen square-on in the top view, and a side of it where the face beneath lies: `at(d)` is the position d
   * pixels from the edge's middle, perpendicular to it. Found by search, then checked against what the card says.
   */
  function edgeCase(r: Rig) {
    const mesh = r.part.mesh as PartMesh
    for (let e = 0; e < mesh.edges.length; e++) {
      const poly = mesh.edges[e] as Float32Array
      if (poly.length !== 6) continue
      const a = screen(r, [poly[0]!, poly[1]!, poly[2]!])
      const b = screen(r, [poly[3]!, poly[4]!, poly[5]!])
      const len = Math.hypot(b.x - a.x, b.y - a.y)
      if (len < 120) continue
      const mid = { x: (a.x + b.x) / 2, y: (a.y + b.y) / 2 }
      const nx = -(b.y - a.y) / len
      const ny = (b.x - a.x) / len
      for (const sign of [1, -1]) {
        const at = (d: number) => ({ x: mid.x + sign * nx * d, y: mid.y + sign * ny * d })
        const p8 = at(8)
        const p15 = at(15)
        if (
          is(pickAs(r, p8.x, p8.y, 'pen'), 'edge', e) &&
          is(pickAs(r, p8.x, p8.y, 'touch'), 'edge', e) &&
          is(pickAs(r, p15.x, p15.y, 'touch'), 'edge', e) &&
          is(pickAs(r, p15.x, p15.y, 'pen'), 'face')
        ) {
          return { e, at, mid }
        }
      }
    }
    return null
  }

  it('a point 8 px from an edge gives the edge for a pen and a finger; 15 px gives the edge for a finger and the face for a pen', () => {
    const r = rig(w, h, 'top')
    const c = edgeCase(r)
    expect(c, 'no long edge with a face beside it in the top view').not.toBeNull()
    const { e, at } = c!
    const p8 = at(8)
    const p15 = at(15)
    const pen8 = pickAs(r, p8.x, p8.y, 'pen')!
    const finger8 = pickAs(r, p8.x, p8.y, 'touch')!
    expect(pen8).toMatchObject({ kind: 'edge', index: e, name: elementName(r.part, 'edge', e) })
    expect(finger8).toMatchObject({ kind: 'edge', index: e })
    expect(pen8.distancePx).toBeCloseTo(8, 3)
    expect(pickAs(r, p15.x, p15.y, 'touch')).toMatchObject({ kind: 'edge', index: e })
    const pen15 = pickAs(r, p15.x, p15.y, 'pen')!
    expect(pen15.kind).toBe('face')
    expect(pen15.name).toBeTruthy()
    // the mouse keeps the desktop's 7 px: 6 px is the edge, 8 px is not
    const p6 = at(6)
    expect(pickAs(r, p6.x, p6.y, 'mouse')).toMatchObject({ kind: 'edge', index: e })
    expect(is(pickAs(r, p8.x, p8.y, 'mouse'), 'edge', e)).toBe(false)
    // an edge's point lies on the edge: the middle of a straight edge
    const poly = r.part.mesh!.edges[e] as Float32Array
    const m = [(poly[0]! + poly[3]!) / 2, (poly[1]! + poly[4]!) / 2, (poly[2]! + poly[5]!) / 2]
    const onEdge = pickAs(r, at(0).x, at(0).y, 'pen', ['edge'])!
    expect(onEdge.point[0]).toBeCloseTo(m[0]!, 2)
    expect(onEdge.point[1]).toBeCloseTo(m[1]!, 2)
    expect(onEdge.point[2]).toBeCloseTo(m[2]!, 2)
    expect(onEdge.distancePx).toBeCloseTo(0, 6)
  })

  it('does not return an edge or a vertex on the far side of the model', () => {
    const r = rig(w, h, 'iso')
    const mesh = r.part.mesh as PartMesh
    let hiddenEdges = 0
    let hiddenVertices = 0
    const gapPx = (p: readonly number[], at: { x: number; y: number }) => {
      const hit = rayHit(r, at.x, at.y)
      if (!hit) return -Infinity
      const front = hit.point.clone().sub(r.view.target).dot(r.view.axes().back)
      const own = new Vector3(p[0], p[1], p[2]).sub(r.view.target).dot(r.view.axes().back)
      return (front - own) / r.view.scale
    }
    for (let e = 0; e < mesh.edges.length; e++) {
      const poly = mesh.edges[e] as Float32Array
      if (poly.length < 6) continue
      const p = [(poly[0]! + poly[3]!) / 2, (poly[1]! + poly[4]!) / 2, (poly[2]! + poly[5]!) / 2]
      const s = screen(r, p)
      // far enough behind the surface that no tolerance reaches it (the finger's slack is 38 px of depth)
      if (gapPx(p, s) < 60) continue
      hiddenEdges++
      for (const kind of ['pen', 'touch', 'mouse'] as const) {
        const hit = pickAs(r, s.x, s.y, kind, ['edge'])
        expect(is(hit, 'edge', e), `${kind}: edge ${e} is behind the model`).toBe(false)
      }
    }
    for (let v = 0; v < mesh.vertices.length / 3; v++) {
      const p = [mesh.vertices[3 * v]!, mesh.vertices[3 * v + 1]!, mesh.vertices[3 * v + 2]!]
      const s = screen(r, p)
      if (gapPx(p, s) < 60) continue
      hiddenVertices++
      for (const kind of ['pen', 'touch', 'mouse'] as const) {
        expect(is(pickAs(r, s.x, s.y, kind, ['vertex']), 'vertex', v), `${kind}: vertex ${v} is behind the model`).toBe(false)
      }
    }
    expect(hiddenEdges).toBeGreaterThan(0)
    expect(hiddenVertices).toBeGreaterThan(0)
    // the rule is the only thing that hides them: a visible edge at the same exact distance is returned
    const visible = pickAs(r, 512, 400, 'mouse', ['edge'])
    expect(visible === null || visible.kind === 'edge').toBe(true)
  })

  it('a visible vertex wins over an edge and a face; with the filter on faces it returns the face', () => {
    const r = rig(w, h, 'iso')
    const mesh = r.part.mesh as PartMesh
    let checked = 0
    let withFace = 0
    for (let v = 0; v < mesh.vertices.length / 3; v++) {
      const s = screen(r, [mesh.vertices[3 * v]!, mesh.vertices[3 * v + 1]!, mesh.vertices[3 * v + 2]!])
      const hit = pickAs(r, s.x, s.y, 'pen')
      if (!is(hit, 'vertex', v)) continue
      checked++
      expect(hit).toMatchObject({ kind: 'vertex', part: r.part.id, name: elementName(r.part, 'vertex', v) ?? null })
      expect(hit!.distancePx).toBeCloseTo(0, 6)
      expect(is(pickAs(r, s.x, s.y, 'pen', ['edge']), 'edge')).toBe(true)
      // a vertex on the silhouette has no face under it (the ray misses by a hair); the others do
      const face = pickAs(r, s.x, s.y, 'pen', ['face'])
      if (face) {
        withFace++
        expect(face.kind).toBe('face')
        expect(face.name).toBeTruthy()
      }
      // faces and vertices together: the vertex still wins
      expect(pickAs(r, s.x, s.y, 'pen', ['face', 'vertex'])?.kind).toBe('vertex')
    }
    expect(checked).toBeGreaterThan(3)
    expect(withFace).toBeGreaterThan(2)
  })

  it('ties: a pointer on a shared edge gives the same face every time, the lowest index of those level', () => {
    const r = rig(w, h, 'iso')
    const mesh = r.part.mesh as PartMesh
    let level = 0
    for (let e = 0; e < mesh.edges.length; e++) {
      const poly = mesh.edges[e] as Float32Array
      if (poly.length !== 6) continue
      const s = screen(r, [(poly[0]! + poly[3]!) / 2, (poly[1]! + poly[4]!) / 2, (poly[2]! + poly[5]!) / 2])
      const mesh3 = r.built.root.children.find((c): c is Mesh => c instanceof Mesh && c.name.startsWith('part:'))!
      const hits = (mesh3.userData['bvh'] as MeshBVH).raycast(viewRay(r.view, s.x, s.y), DoubleSide)
      if (hits.length < 2) continue
      const near = Math.min(...hits.map((x) => x.distance))
      const faces = [...new Set(hits.filter((x) => x.distance < near + 1e-4).map((x) => mesh.triangleFace[x.faceIndex!]!))]
      if (faces.length < 2) continue
      level++
      const first = pickAs(r, s.x, s.y, 'pen', ['face'])!
      expect(first.index).toBe(Math.min(...faces))
      for (let i = 0; i < 20; i++) expect(pickAs(r, s.x, s.y, 'pen', ['face'])).toEqual(first)
      // a freshly built scene and picker agree
      expect(rig(w, h, 'iso').index.pick(r.view, s.x, s.y, 'pen', ['face'])).toEqual(first)
    }
    expect(level).toBeGreaterThan(0)
  })

  it('ties: two edges at the same distance and depth go to the part drawn first', () => {
    const out = studio()
    const twin: Part = { ...out.parts[0]!, id: 'twin' }
    const forward = { ...out, parts: [out.parts[0]!, twin] }
    const reverse = { ...out, parts: [twin, out.parts[0]!] }
    const a = rig(w, h, 'top', forward)
    const c = edgeCase(rig(w, h, 'top'))!
    const p = c.at(0)
    expect(pickAs(a, p.x, p.y, 'pen')).toMatchObject({ kind: 'edge', part: out.parts[0]!.id, index: c.e })
    const b = rig(w, h, 'top', reverse)
    expect(pickAs(b, p.x, p.y, 'pen')).toMatchObject({ kind: 'edge', part: 'twin', index: c.e })
  })

  it('a part the eye hides cannot be picked: no mesh, no edges, no vertices', () => {
    const out = studio()
    const hiddenOne: Part = { ...out.parts[0]!, id: 'hidden', hidden: true }
    const r = rig(w, h, 'top', { ...out, parts: [out.parts[0]!, hiddenOne] })
    expect(r.index.partIds).toEqual([out.parts[0]!.id])
    const c = edgeCase(r)!
    const alone = rig(w, h, 'top', { ...out, parts: [hiddenOne] })
    expect(alone.index.partIds).toEqual([])
    const p = c.at(0)
    for (const kind of ['pen', 'touch', 'mouse'] as const) {
      const hit = pickAs(alone, p.x, p.y, kind)
      expect(hit === null || hit.kind === 'plane' || hit.kind === 'axis').toBe(true)
      expect(pickAs(alone, p.x, p.y, kind, ['face', 'edge', 'vertex', 'part'])).toBeNull()
    }
    // the visible twin still picks, and never reports the hidden one
    expect(pickAs(r, p.x, p.y, 'pen')).toMatchObject({ part: out.parts[0]!.id })
  })

  it('default planes are pickable; a face in front of a plane wins; the filter limits kinds', () => {
    const r = rig(w, h, 'iso')
    // a point of the Top plane well outside the model (the model sits at x 0..60, the plane spans -24..24)
    const s = screen(r, [-18, -18, 0])
    const hit = pickAs(r, s.x, s.y, 'pen')!
    expect(hit.kind).toBe('plane')
    expect(['Top', 'Front', 'Right']).toContain((hit as DatumPick).key)
    expect(hit.part).toBeNull()
    expect(pickAs(r, s.x, s.y, 'pen', ['face', 'edge', 'vertex'])).toBeNull()
    expect(pickAs(r, s.x, s.y, 'pen', ['plane'])?.kind).toBe('plane')
    // a face of the model hides the planes behind it: find a face point where a plane lies behind it
    let faceWins = 0
    for (let sx = 300; sx < w - 300; sx += 25) {
      for (let sy = 200; sy < h - 200; sy += 25) {
        const f = pickAs(r, sx, sy, 'mouse', ['face'])
        const p = pickAs(r, sx, sy, 'mouse', ['plane'])
        if (f && p) {
          const d = pickAs(r, sx, sy, 'mouse', ['face', 'plane'])!
          const planeDepth = new Vector3(...p.point).sub(r.view.target).dot(r.view.axes().back)
          const faceDepth = new Vector3(...f.point).sub(r.view.target).dot(r.view.axes().back)
          // a plane that is level with the face wins (the desktop's rule); one behind it does not
          if (planeDepth < faceDepth - r.view.scale * 12) {
            expect(d.kind).toBe('face')
            faceWins++
          } else if (planeDepth > faceDepth + 1e-6) expect(d.kind).toBe('plane')
        }
      }
    }
    expect(faceWins).toBeGreaterThan(0)
  })

  it('the studio\'s planes and axes are pickable, with their feature id as key', () => {
    const out = studio()
    const withDatums: StudioOutputs = {
      ...out,
      planes: { P1: { o: [-60, 0, 0], x: [0, 1, 0], n: [1, 0, 0] } },
      axes: { A1: { o: [70, -30, 0], d: [0, 0, 1], span: [0, 45] } },
    }
    const r = rig(w, h, 'iso', withDatums)
    const a = screen(r, [70, -30, 20])
    expect(pickAs(r, a.x, a.y, 'pen')).toMatchObject({ kind: 'axis', key: 'A1', part: null })
    const seven = pickAs(r, a.x + 8, a.y, 'mouse', ['axis'])
    expect(seven).toBeNull()
    expect(pickAs(r, a.x + 8, a.y, 'touch', ['axis'])).toMatchObject({ kind: 'axis', key: 'A1' })
    const p = screen(r, [-60, 5, 5])
    expect(pickAs(r, p.x, p.y, 'pen', ['plane'])).toMatchObject({ kind: 'plane', key: 'P1' })
  })

  it('with parts asked for and not faces, a face hit is the part', () => {
    const r = rig(w, h, 'top')
    const s = screen(r, [30, 0, 45])
    const hit = pickAs(r, s.x, s.y, 'mouse', ['part'])!
    expect(hit).toMatchObject({ kind: 'part', part: r.part.id, index: -1, name: null })
  })
})

/** A part with many edges: a flat plate with a grid of small rings, for timing. */
function bigPart(rings: number): StudioOutputs {
  const base = studio()
  const side = Math.ceil(Math.sqrt(rings))
  const pitch = 4
  const size = side * pitch
  const edges: Float32Array[] = []
  const vertices: number[] = []
  for (let i = 0; i < rings; i++) {
    const cx = (i % side) * pitch + pitch / 2
    const cy = Math.floor(i / side) * pitch + pitch / 2
    const poly = new Float32Array(33 * 3)
    for (let k = 0; k < 33; k++) {
      const t = (k / 32) * Math.PI * 2
      poly.set([cx + Math.cos(t), cy + Math.sin(t), 0], k * 3)
    }
    edges.push(poly)
    vertices.push(cx + 1, cy, 0)
  }
  const mesh: PartMesh = {
    positions: new Float32Array([0, 0, 0, size, 0, 0, size, size, 0, 0, size, 0]),
    normals: new Float32Array([0, 0, 1, 0, 0, 1, 0, 0, 1, 0, 0, 1]),
    indices: new Uint32Array([0, 1, 2, 0, 2, 3]),
    triangleFace: new Int32Array([0, 0]),
    faceRanges: [[0, 2]],
    edges,
    vertices: new Float32Array(vertices),
  }
  const part: Part = { ...base.parts[0]!, id: 'big', mesh, names: { face: new Map(), edge: new Map(), vertex: new Map() }, faceColors: null }
  return { ...base, parts: [part], context: [] }
}

describe('picking a part with thousands of edges', () => {
  it('costs well under a frame per pick, and a camera change costs one more projection', () => {
    const rings = 4000
    const r = rig(1024, 768, 'top', bigPart(rings))
    expect(r.out.parts[0]!.mesh!.edges).toHaveLength(rings)
    const n = 300
    pickAs(r, 500, 400, 'pen') // project once
    const t0 = performance.now()
    let hits = 0
    for (let i = 0; i < n; i++) if (pickAs(r, 100 + ((i * 37) % 800), 100 + ((i * 53) % 560), i % 2 ? 'pen' : 'touch')) hits++
    const cached = (performance.now() - t0) / n
    const t1 = performance.now()
    for (let i = 0; i < 20; i++) {
      r.view.pan(1, 0) // a new camera each time: the whole table is projected again
      pickAs(r, 500, 400, 'pen')
    }
    const moving = (performance.now() - t1) / 20
    console.log(`pick: ${rings} edges (${rings * 33} points), ${hits}/${n} hit; ${cached.toFixed(3)} ms per pick with the camera still, ${moving.toFixed(3)} ms when it moved`)
    expect(cached).toBeLessThan(4)
    expect(moving).toBeLessThan(25)
  })
})

/** One flat rectangular face, w by h mm, lifted clear of the Top plane: edges 0 (y = 0), 1 (x = w), 2 (y = h), 3 (x = 0); vertices at the corners, anticlockwise from the origin. */
function plate(w: number, h: number): StudioOutputs {
  const base = studio()
  const z = 50
  const c = [0, 0, z, w, 0, z, w, h, z, 0, h, z]
  const edge = (a: number, b: number) => new Float32Array([...c.slice(a * 3, a * 3 + 3), ...c.slice(b * 3, b * 3 + 3)])
  const mesh: PartMesh = {
    positions: new Float32Array(c),
    normals: new Float32Array([0, 0, 1, 0, 0, 1, 0, 0, 1, 0, 0, 1]),
    indices: new Uint32Array([0, 1, 2, 0, 2, 3]),
    triangleFace: new Int32Array([0, 0]),
    faceRanges: [[0, 2]],
    edges: [edge(0, 1), edge(1, 2), edge(2, 3), edge(3, 0)],
    vertices: new Float32Array(c),
  }
  const part: Part = { ...base.parts[0]!, id: 'plate', mesh, names: { face: new Map(), edge: new Map(), vertex: new Map() }, faceColors: null }
  return { ...base, parts: [part], context: [] }
}

describe('room for a narrow face and a short edge', () => {
  /** The plate seen from the top at 1 px per mm; `at(x, y)` is the screen position of the plate's point (x, y), which may be off the plate. */
  function flat(w: number, h: number) {
    const r = rig(1024, 768, 'top', plate(w, h))
    r.view.scale = 1
    const at = (x: number, y: number) => screen(r, [x, y, 50])
    const pick = (x: number, y: number, pointer: keyof typeof TOLERANCE, filter?: PickKind[]) => {
      const s = at(x, y)
      return pickAs(r, s.x, s.y, pointer, filter)
    }
    return { r, pick }
  }
  const SOLID: PickKind[] = ['face', 'edge', 'vertex']

  it('1 px on screen is 1 mm of the plate', () => {
    const { r } = flat(400, 20)
    const a = screen(r, [0, 0, 50])
    const b = screen(r, [400, 20, 50])
    expect(Math.abs(b.x - a.x)).toBeCloseTo(400, 6)
    expect(Math.abs(b.y - a.y)).toBeCloseTo(20, 6)
  })

  it('a face 20 px wide between two edges, finger: the centre is the face, the outer thirds are the nearer edge', () => {
    const { pick } = flat(400, 20)
    for (const filter of [undefined, SOLID, ['face', 'edge'] as PickKind[]]) {
      expect(pick(200, 10, 'touch', filter)).toMatchObject({ kind: 'face', index: 0, distancePx: null })
      for (const y of [7, 8, 9, 11, 12, 13]) expect(pick(200, y, 'touch', filter), `y ${y}`).toMatchObject({ kind: 'face', index: 0 })
      for (const y of [0, 1, 3, 5, 6]) expect(pick(200, y, 'touch', filter), `y ${y}`).toMatchObject({ kind: 'edge', index: 0 })
      for (const y of [14, 15, 17, 19, 20]) expect(pick(200, y, 'touch', filter), `y ${y}`).toMatchObject({ kind: 'edge', index: 2 })
    }
    expect(pick(200, 3, 'touch')!.distancePx).toBeCloseTo(3, 6)
    // off the face there is nothing to make room for: the edge reaches its whole tolerance
    for (const y of [-5, -15, -21]) expect(pick(200, y, 'touch', SOLID), `y ${y}`).toMatchObject({ kind: 'edge', index: 0 })
    expect(pick(200, -23, 'touch', SOLID)).toBeNull()
    // with parts asked for and not faces, the part is what takes the middle
    expect(pick(200, 10, 'touch', ['part', 'edge'])).toMatchObject({ kind: 'part', part: 'plate' })
  })

  it('the same face with a filter that leaves faces out: an edge everywhere inside the tolerance', () => {
    const { pick } = flat(400, 20)
    for (const filter of [['edge'], ['edge', 'vertex'], ['edge', 'plane', 'axis']] as PickKind[][]) {
      for (let y = 0; y <= 20; y++) {
        const hit = pick(200, y, 'touch', filter)
        expect(hit, `y ${y}`).toMatchObject({ kind: 'edge' })
        expect(hit!.index === 0 || hit!.index === 2).toBe(true)
        expect(hit!.distancePx).toBeCloseTo(Math.min(y, 20 - y), 6)
      }
    }
  })

  it('a wide face: an edge reaches exactly its tolerance, as before, for every pointer', () => {
    const { pick } = flat(400, 200)
    for (const pointer of ['touch', 'pen', 'mouse'] as const) {
      for (const d of [5, 15, 21, 23]) {
        const want = d <= TOLERANCE[pointer].edge ? { kind: 'edge', index: 0 } : { kind: 'face', index: 0 }
        expect(pick(200, d, pointer), `${pointer} ${d} px`).toMatchObject(want)
        expect(pick(200, d, pointer, SOLID), `${pointer} ${d} px, solid`).toMatchObject(want)
      }
    }
    // a square corner is not two opposite edges: near both, the nearer edge still wins
    expect(pick(388, 8, 'touch', ['face', 'edge'])).toMatchObject({ kind: 'edge', index: 0 })
    expect(pick(392, 12, 'touch', ['face', 'edge'])).toMatchObject({ kind: 'edge', index: 1 })
  })

  it('a short edge between two vertices keeps its middle; its ends are still the vertices', () => {
    const { pick } = flat(400, 20)
    // edge 3 runs from vertex 3 (0, 20) to vertex 0 (0, 0), 20 px long: all of it is within a finger of a vertex
    for (const x of [-3, 0, 5]) {
      for (const y of [8, 10, 12]) expect(pick(x, y, 'touch'), `${x}, ${y}`).toMatchObject({ kind: 'edge', index: 3 })
      expect(pick(x, 2, 'touch'), `${x}, 2`).toMatchObject({ kind: 'vertex', index: 0 })
      expect(pick(x, 18, 'touch'), `${x}, 18`).toMatchObject({ kind: 'vertex', index: 3 })
    }
    // a pick for vertices alone has nothing to make room for: the nearer vertex, as before
    expect(pick(-3, 9, 'touch', ['vertex'])).toMatchObject({ kind: 'vertex', index: 0 })
    expect(pick(-3, 11, 'touch', ['vertex'])).toMatchObject({ kind: 'vertex', index: 3 })
    // vertices and faces, off the face and no edge to take the place: the vertex keeps the pick
    expect(pick(-3, 9, 'touch', ['vertex', 'face'])).toMatchObject({ kind: 'vertex', index: 0 })
    // a long edge is untouched: 21 px from its end is the vertex, 23 px is the edge
    expect(pick(21, 0, 'touch', ['vertex', 'edge'])).toMatchObject({ kind: 'vertex', index: 0 })
    expect(pick(23, 0, 'touch', ['vertex', 'edge'])).toMatchObject({ kind: 'edge', index: 0 })
  })

  it('a face 20 px square has a centre for a finger, with its four vertices and four edges all in reach', () => {
    const { pick } = flat(20, 20)
    expect(pick(10, 10, 'touch')).toMatchObject({ kind: 'face', index: 0 })
    expect(pick(10, 10, 'touch', ['face', 'vertex'])).toMatchObject({ kind: 'face', index: 0 })
    expect(pick(10, 10, 'touch', ['vertex'])).toMatchObject({ kind: 'vertex' })
    expect(pick(10, 2, 'touch')).toMatchObject({ kind: 'edge', index: 0 })
    expect(pick(2, 2, 'touch')).toMatchObject({ kind: 'vertex', index: 0 })
  })

  it('mouse and pen: a face narrower than twice the tolerance has a centre too', () => {
    const { pick } = flat(400, 3)
    expect(pick(200, 1.5, 'mouse', SOLID)).toMatchObject({ kind: 'face', index: 0 })
    expect(pick(200, 0.4, 'mouse', SOLID)).toMatchObject({ kind: 'edge', index: 0 })
    expect(pick(200, 2.6, 'mouse', SOLID)).toMatchObject({ kind: 'edge', index: 2 })
    expect(pick(200, 1.5, 'pen', SOLID)).toMatchObject({ kind: 'face', index: 0 })
    expect(pick(200, 1.5, 'mouse', ['edge'])).toMatchObject({ kind: 'edge' })
  })
})

// FS-78: a field that takes a plane hands the view ['face', 'plane']. The rule, for a finger, a pen and a mouse alike: the
// plane where it is beside the part, in front of it or level with its face; the face where the part hides the plane.
describe.each(['touch', 'pen', 'mouse'] as const)('a plane field\'s picks with a %s', (pointer) => {
  const filter: PickKind[] = ['face', 'plane']
  // a plane feature standing well in front of the bracket in the iso view, beside the three default planes
  const withPlane = (): StudioOutputs => {
    const out = studio()
    const r = rig(1080, 778, 'iso', out)
    const { back } = r.view.axes()
    const o = r.view.target.clone().addScaledVector(back, r.view.depthRadius * 2)
    const x = r.view.axes().right
    return { ...out, planes: { P1: { o: [o.x, o.y, o.z], x: [x.x, x.y, x.z], n: [back.x, back.y, back.z] } } }
  }

  it('every tap takes the plane unless the part hides it there, and then the face', () => {
    const r = rig(1080, 778, 'iso')
    const slack = r.view.scale * 12
    const depth = (h: PickHit) => new Vector3(...h.point).sub(r.view.target).dot(r.view.axes().back)
    const seen = { plane: 0, face: 0, planeOverPart: 0 }
    for (let sx = 6; sx < 1080; sx += 11) {
      for (let sy = 6; sy < 778; sy += 11) {
        const plane = pickAs(r, sx, sy, pointer, ['plane'])
        const face = pickAs(r, sx, sy, pointer, ['face'])
        const got = pickAs(r, sx, sy, pointer, filter)
        const hidden = plane !== null && face !== null && depth(plane) < depth(face) - slack
        // just at the limit of "level with" either answer is right
        if (plane !== null && face !== null && Math.abs(depth(plane) - (depth(face) - slack)) < 1e-6) continue
        if (plane !== null && !hidden) {
          expect(got).toMatchObject({ kind: 'plane', key: (plane as DatumPick).key })
          seen.plane++
          if (face !== null) seen.planeOverPart++
        } else if (face !== null) {
          expect(got).toMatchObject({ kind: 'face', index: face.index })
          seen.face++
        } else expect(got).toBeNull()
      }
    }
    // the view has all three cases: a plane beside the part, a plane in front of (or level with) a face, a face that hides the planes
    expect(seen.plane - seen.planeOverPart).toBeGreaterThan(20)
    expect(seen.planeOverPart).toBeGreaterThan(0)
    expect(seen.face).toBeGreaterThan(20)
  })

  it('a plane feature in front of the part is taken wherever it is tapped, over the part too', () => {
    const r = rig(1080, 778, 'iso', withPlane())
    let over = 0
    for (let sx = 400; sx <= 680; sx += 14) {
      for (let sy = 250; sy <= 530; sy += 14) {
        if (pickAs(r, sx, sy, pointer, ['plane'])?.kind !== 'plane') continue
        if ((pickAs(r, sx, sy, pointer, ['plane']) as DatumPick).key !== 'P1') continue
        if (pickAs(r, sx, sy, pointer, ['face']) !== null) over++
        expect(pickAs(r, sx, sy, pointer, filter)).toMatchObject({ kind: 'plane', key: 'P1' })
      }
    }
    expect(over).toBeGreaterThan(0)
  })
})
