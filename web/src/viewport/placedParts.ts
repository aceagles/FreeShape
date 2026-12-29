import { BufferAttribute, BufferGeometry, Group, Matrix3, Matrix4, Mesh, Plane, Vector3 } from 'three'
import type { Material, ShaderMaterial } from 'three'
import { LineMaterial } from 'three/addons/lines/LineMaterial.js'
import { LineSegments2 } from 'three/addons/lines/LineSegments2.js'
import { LineSegmentsGeometry } from 'three/addons/lines/LineSegmentsGeometry.js'
import { MeshBVH } from 'three-mesh-bvh'
import { sceneColor, sceneDraw } from '../theme/tokens'
import type { DisplayPart, PartMesh } from '../wire'
import type { Bounds } from './camera'
import { edgeColor, rgb } from './colors'
import { LookOverlay } from './looks'
import type { LookItem, LookPart, OtherLook } from './looks'
import { fitBoundsFor, paddedBounds, planeHalfFor } from './scene'
import { setLook, shadedMaterial } from './shading'

/**
 * Parts drawn by mesh key and placement (card I2.3, ADR 0021): the display manifest names each part's mesh by key, and
 * copies of one geometry (Repeated parts) share the key. Here a key's mesh becomes ONE BufferGeometry (with one BVH and
 * one edge geometry), shared by every part drawn with it; each part is a Mesh and a LineSegments2 of its own over that
 * geometry, placed by its `loc` (Matrix4.set(...loc), matrixAutoUpdate off), with its own materials, so its colour, face
 * colours, hidden flag and highlight are its own.
 *
 * Meshes arrive one by one: `addPart(part, mesh)` draws a part once its mesh is here, `removePart` / `retain` drop the
 * parts that are gone. A part whose mesh has not arrived is not here: it draws nothing and the bounds leave it out.
 * A key's geometry lives while a drawn part uses it and is disposed once, when the last one goes (or on `dispose`).
 *
 * Picking needs no hit test of its own: each part's Mesh carries `partId`, the shared `bvh` and its `mesh` in userData,
 * and its matrix; PickIndex (pick.ts) and rayPoint cast in the mesh's frame and place the hit. The root is marked
 * `placedParts` so a PickIndex built over a scene that holds it finds the parts inside.
 */

/**
 * Where the meshes of a manifest's parts come from (card I2.4: features/studioOutputs.ts PartsFeed): `get` is the decoded
 * mesh of a key once it has arrived, `failed` says a key's load gave up, `subscribe` is told each time a mesh arrives or fails.
 */
export interface MeshSource {
  get(key: string): PartMesh | undefined
  failed(key: string): boolean
  subscribe(listener: () => void): () => void
}

/** A mesh with no triangle: what a hidden part is added with (it draws nothing and holds no geometry). */
const NO_MESH: PartMesh = {
  positions: new Float32Array(0),
  normals: new Float32Array(0),
  indices: new Uint32Array(0),
  triangleFace: new Int32Array(0),
  faceRanges: [],
  edges: [],
  vertices: new Float32Array(0),
}

/** One key's shared geometry: the triangles, their BVH, the edges, and the face-colour variants of the triangles. */
interface KeyGeometry {
  readonly key: string
  readonly mesh: PartMesh
  readonly geometry: BufferGeometry
  readonly bvh: MeshBVH | null
  /** Built on first use; null when the mesh has no edge. */
  edges: LineSegmentsGeometry | null | undefined
  /** The mesh's own box (its frame), for the placed bounds. */
  readonly lo: Vector3
  readonly hi: Vector3
  /** Face-colour layouts by signature: the same buffers with the triangles grouped by colour (see `variant`). */
  readonly variants: Map<string, { geometry: BufferGeometry; refs: number }>
  /** Drawn parts using this key. */
  refs: number
}

/** A part added: drawn when not hidden. */
interface Entry {
  readonly part: DisplayPart
  readonly key: KeyGeometry | null
  readonly matrix: Matrix4
  /** The face-colour signature it draws with ('' for none). */
  readonly signature: string
  /** The alpha of its faces: 1, or less for a Context body or a part drawn see-through (Shift+T). */
  readonly alpha: number
  readonly object: Mesh | null
  readonly lines: LineSegments2 | null
  readonly shaders: ShaderMaterial[]
  readonly materials: Material[]
  /** Its box where it sits; null when not drawn. */
  readonly lo: Vector3 | null
  readonly hi: Vector3 | null
}

export interface PlacedStats {
  /** Parts drawn (added and not hidden). */
  parts: number
  /** Parts added that are hidden: not drawn, no object, no geometry held. */
  hidden: number
  /** Shared mesh geometries alive: one per mesh key some drawn part uses. */
  geometries: number
  /** Triangles drawn, summed over the drawn parts. */
  triangles: number
}

type Rgb = readonly [number, number, number]

/** Edge colour and width of a highlighted part, as scene.ts draws them. */
const HIGHLIGHT_EDGE: Rgb = [0.5, 0.3, 0.0]
const HIGHLIGHT_EDGE_WIDTH = sceneDraw.edgeWidth * 1.5

const colorOf = (part: DisplayPart): Rgb => (part.color.length >= 3 ? [part.color[0] ?? 0, part.color[1] ?? 0, part.color[2] ?? 0] : sceneColor.part)

/** The placement of a part: its `loc` (row-major, so `set`), or the identity when the mesh is the part as it sits. */
export function placementOf(part: Pick<DisplayPart, 'loc'>): Matrix4 {
  const m = new Matrix4()
  if (part.loc !== null) m.set(...(part.loc as Parameters<Matrix4['set']>))
  return m
}

/** A key for a part's face colours: '' when it has none; the same overrides give the same key. */
function signatureOf(part: DisplayPart): string {
  const fc = part.faceColors
  if (!fc || fc.size === 0) return ''
  return [...fc.entries()]
    .sort((a, b) => a[0] - b[0])
    .map(([f, c]) => `${f}:${c.join(',')}`)
    .join(';')
}

/**
 * The colour slots of a part with face colours: slot 0 its own colour, then one per distinct override colour, in face
 * order. A part's materials follow the slots; the variant geometry's groups name them.
 */
function slotsOf(part: DisplayPart): { colours: Rgb[]; slotOfFace: Map<number, number> } {
  const colours: Rgb[] = [colorOf(part)]
  const byColour = new Map<string, number>()
  const slotOfFace = new Map<number, number>()
  for (const [f, c] of [...(part.faceColors ?? new Map()).entries()].sort((a, b) => a[0] - b[0])) {
    const k = c.join(',')
    let slot = byColour.get(k)
    if (slot === undefined) {
      slot = colours.length
      byColour.set(k, slot)
      colours.push([c[0], c[1], c[2]])
    }
    slotOfFace.set(f, slot)
  }
  return { colours, slotOfFace }
}

/** A translation-only matrix (its 3 x 3 is the identity): a mesh box placed by it is the placed mesh's box exactly. */
function translationOnly(m: Matrix4): boolean {
  const e = m.elements
  return e[0] === 1 && e[1] === 0 && e[2] === 0 && e[4] === 0 && e[5] === 1 && e[6] === 0 && e[8] === 0 && e[9] === 0 && e[10] === 1
}

export class PlacedParts {
  /** Holds every drawn part's Mesh and LineSegments2, then the highlight overlay. */
  readonly root = new Group()
  private readonly keys = new Map<string, KeyGeometry>()
  private readonly entries = new Map<string, Entry>()
  private readonly lineMats = new Set<LineMaterial>()
  private readonly overlay: LookOverlay
  private readonly sources = new Map<string, LookPart>()
  private size: [number, number] = [1, 1]
  private bounds: { lo: Vector3; hi: Vector3; count: number } | null = null

  constructor() {
    this.root.name = 'placed-parts'
    this.root.userData['placedParts'] = true
    this.overlay = new LookOverlay({ parts: this.sources, planes: new Map(), axes: new Map() })
    this.root.add(this.overlay.root)
  }

  /**
   * Draw `part` with `mesh`, the decoded block of its key (`part.mesh`), under its placement. A part already here with
   * the same id is replaced (a new colour, hidden flag or placement). A hidden part is kept but not drawn, and holds no
   * geometry. The first part of a key builds the key's geometry and BVH; the others share them. `alpha` below 1 draws the
   * faces translucent, as scene.ts draws a Context body or a part made see-through (Shift+T).
   */
  addPart(part: DisplayPart, mesh: PartMesh, alpha = 1): void {
    this.removePart(part.id)
    const matrix = placementOf(part)
    const signature = signatureOf(part)
    if (part.hidden) {
      this.entries.set(part.id, { part, key: null, matrix, signature, alpha, object: null, lines: null, shaders: [], materials: [], lo: null, hi: null })
      return
    }
    const key = this.acquire(part.mesh, mesh)
    const materials: Material[] = []
    const shaders: ShaderMaterial[] = []
    let geometry = key.geometry
    let material: ShaderMaterial | ShaderMaterial[]
    if (signature === '') {
      material = shadedMaterial(rgb(colorOf(part)), { alpha })
      shaders.push(material)
    } else {
      const { colours, slotOfFace } = slotsOf(part)
      geometry = this.variant(key, signature, slotOfFace)
      material = colours.map((c) => shadedMaterial(rgb(c), { alpha }))
      shaders.push(...material)
    }
    materials.push(...shaders)
    const object = new Mesh(geometry, material)
    object.name = `part:${part.id}`
    object.matrixAutoUpdate = false
    object.matrix.copy(matrix)
    object.userData['partId'] = part.id
    object.userData['mesh'] = key.mesh
    object.userData['meshKey'] = key.key
    if (key.bvh) object.userData['bvh'] = key.bvh
    this.root.add(object)

    let lines: LineSegments2 | null = null
    const edges = this.edgesOf(key)
    if (edges) {
      const mat = new LineMaterial({ linewidth: sceneDraw.edgeWidth })
      mat.color.copy(edgeColor())
      mat.resolution.set(this.size[0], this.size[1])
      materials.push(mat)
      this.lineMats.add(mat)
      lines = new LineSegments2(edges, mat)
      lines.name = `edges:${part.id}`
      lines.userData['partId'] = part.id
      lines.renderOrder = 1
      lines.matrixAutoUpdate = false
      lines.matrix.copy(matrix)
      this.root.add(lines)
    }

    const lo = new Vector3(Infinity, Infinity, Infinity)
    const hi = new Vector3(-Infinity, -Infinity, -Infinity)
    if (translationOnly(matrix)) {
      const t = new Vector3().setFromMatrixPosition(matrix)
      if (key.lo.x <= key.hi.x) {
        lo.copy(key.lo).add(t)
        hi.copy(key.hi).add(t)
      }
    } else {
      const p = key.mesh.positions
      const v = new Vector3()
      for (let i = 0; i + 2 < p.length; i += 3) {
        v.set(p[i] as number, p[i + 1] as number, p[i + 2] as number).applyMatrix4(matrix)
        lo.min(v)
        hi.max(v)
      }
    }
    this.entries.set(part.id, { part, key, matrix, signature, alpha, object, lines, shaders, materials, lo, hi })
    this.sources.set(part.id, { part, geometry, mesh: key.mesh, matrix })
    this.bounds = null
  }

  /** Stop drawing a part; its key's geometry goes when no drawn part uses it. No-op for a part not here. */
  removePart(id: string): void {
    const e = this.entries.get(id)
    if (!e) return
    this.entries.delete(id)
    this.sources.delete(id)
    if (e.object) this.root.remove(e.object)
    if (e.lines) {
      this.root.remove(e.lines)
      this.lineMats.delete(e.lines.material)
    }
    for (const m of e.materials) m.dispose()
    if (e.key) this.release(e.key, e.signature)
    this.bounds = null
  }

  /** Remove every part whose id is not in `ids`: what a new manifest no longer lists. */
  retain(ids: Iterable<string>): void {
    const keep = new Set(ids)
    for (const id of [...this.entries.keys()]) if (!keep.has(id)) this.removePart(id)
  }

  /**
   * Bring the layer to a manifest's `parts` (card I2.4): remove the parts it no longer lists; leave alone every part that
   * is drawn as listed (same hash, mesh key, colours, hidden flag and alpha); add or redraw the others whose mesh `meshes`
   * holds. A part whose new mesh has not arrived keeps its old drawing until it does. A hidden part needs no mesh.
   * Returns whether anything was added or removed.
   */
  sync(parts: readonly DisplayPart[], meshes: Pick<MeshSource, 'get'>, alphaOf: (part: DisplayPart) => number = () => 1): boolean {
    let changed = false
    const keep = new Set(parts.map((p) => p.id))
    for (const id of [...this.entries.keys()]) {
      if (keep.has(id)) continue
      this.removePart(id)
      changed = true
    }
    for (const part of parts) {
      const e = this.entries.get(part.id)
      const alpha = alphaOf(part)
      if (e && drawnAs(e, part, alpha)) {
        // the same drawing; a rename or new Element names only change what the part is called
        if (e.part !== part) this.relabel(e, part)
        continue
      }
      const mesh = part.hidden ? NO_MESH : meshes.get(part.mesh)
      if (mesh === undefined) continue
      this.addPart(part, mesh, alpha)
      changed = true
    }
    return changed
  }

  /** Every non-hidden part of `parts` is drawn as listed, or its mesh `failed`: nothing more will arrive for them. */
  complete(parts: readonly DisplayPart[], failed: (key: string) => boolean = () => false): boolean {
    return parts.every((p) => {
      const e = this.entries.get(p.id)
      if (p.hidden) return e !== undefined && e.part.hidden
      return (e !== undefined && !e.part.hidden && e.part.hash === p.hash && e.part.mesh === p.mesh) || failed(p.mesh)
    })
  }

  /** The size of a drawn part where it sits (x, y, z extents of its placed box), or null when it is not drawn. */
  extentOf(id: string): [number, number, number] | null {
    const e = this.entries.get(id)
    if (!e || !e.lo || !e.hi || !(e.lo.x <= e.hi.x)) return null
    return [e.hi.x - e.lo.x, e.hi.y - e.lo.y, e.hi.z - e.lo.z]
  }

  /**
   * The ids of the drawn parts that a section leaves in view: those whose placed box reaches the kept side of `plane`
   * (a point p is kept when plane.distanceToPoint(p) >= 0). A part wholly on the cut side is not drawn by the clip.
   */
  keptBy(plane: Plane): string[] {
    const out: string[] = []
    const corner = new Vector3()
    for (const [id, e] of this.entries) {
      if (!e.object || !e.lo || !e.hi || !(e.lo.x <= e.hi.x)) continue
      // the box's far corner along the plane's normal is the most kept point of the box
      corner.set(plane.normal.x >= 0 ? e.hi.x : e.lo.x, plane.normal.y >= 0 ? e.hi.y : e.lo.y, plane.normal.z >= 0 ? e.hi.z : e.lo.z)
      if (plane.distanceToPoint(corner) >= 0) out.push(id)
    }
    return out
  }

  /** The decoded mesh a part is drawn with, and its placement; null when it is not drawn. */
  drawnMesh(id: string): { mesh: PartMesh; matrix: Matrix4 } | null {
    const e = this.entries.get(id)
    return e && e.object && e.key ? { mesh: e.key.mesh, matrix: e.matrix } : null
  }

  /** The box round the drawn parts where they sit, unpadded; null when none is drawn. */
  get rawBounds(): { lo: [number, number, number]; hi: [number, number, number] } | null {
    const b = this.box()
    return b.count > 0 ? { lo: [b.lo.x, b.lo.y, b.lo.z], hi: [b.hi.x, b.hi.y, b.hi.z] } : null
  }

  private relabel(e: Entry, part: DisplayPart): void {
    this.entries.set(part.id, { ...e, part })
    const src = this.sources.get(part.id)
    if (src) this.sources.set(part.id, { ...src, part })
    if (e.object) e.object.name = `part:${part.id}`
  }

  has(id: string): boolean {
    return this.entries.has(id)
  }

  /** Ids of the parts drawn (added, not hidden), in the order added. */
  get drawnIds(): string[] {
    return [...this.entries.values()].filter((e) => e.object !== null).map((e) => e.part.id)
  }

  /** The Mesh a part is drawn with, or null (not here, or hidden). */
  objectOf(id: string): Mesh | null {
    return this.entries.get(id)?.object ?? null
  }

  /** The shared geometry of a mesh key while a drawn part uses it, else null. */
  geometryOf(key: string): BufferGeometry | null {
    return this.keys.get(key)?.geometry ?? null
  }

  get stats(): PlacedStats {
    let parts = 0
    let hidden = 0
    let triangles = 0
    for (const e of this.entries.values()) {
      if (e.object === null) hidden++
      else {
        parts++
        triangles += (e.key?.mesh.indices.length ?? 0) / 3
      }
    }
    return { parts, hidden, geometries: this.keys.size, triangles }
  }

  /** Something is drawn. */
  get hasModel(): boolean {
    return this.box().count > 0
  }

  /** The box round the drawn parts where they sit, padded as scene.ts pads its own (paddedBounds); the default box when none is drawn. */
  get modelBounds(): Bounds {
    const b = this.box()
    return paddedBounds([b.lo.x, b.lo.y, b.lo.z], [b.hi.x, b.hi.y, b.hi.z])
  }

  /** What a fit frames: the drawn parts and the default planes sized for them, as BuiltScene.fitBounds. */
  get fitBounds(): Bounds {
    const b = this.modelBounds
    return this.hasModel ? fitBoundsFor(b, planeHalfFor(b)) : b
  }

  /**
   * Draw the selected items and the Aimed one: a whole part as a tint of its materials, a face, edge or vertex as an
   * overlay placed with its part. Returns the id of the first part drawn with the selected look, or null (as BuiltScene.setLook).
   */
  setLook(selected: readonly LookItem[], aimed: LookItem | null, others: readonly OtherLook[] = []): string | null {
    const on = this.overlay.set(selected, aimed, others)
    let first: string | null = null
    for (const [id, e] of this.entries) {
      if (e.object === null) continue
      const state = id === on.hover ? 'hover' : on.select.has(id) ? 'select' : on.other.has(id) ? 'other' : null
      if (state === 'select' && first === null) first = id
      const theirs = state === 'other' ? rgb(on.other.get(id)!) : undefined
      for (const m of e.shaders) setLook(m, state, theirs)
      if (e.lines) {
        e.lines.material.color.copy(theirs ?? (state ? rgb(HIGHLIGHT_EDGE) : edgeColor()))
        e.lines.material.linewidth = state ? HIGHLIGHT_EDGE_WIDTH : sceneDraw.edgeWidth
      }
    }
    return first
  }

  /** Keep the line widths right for the viewport size (CSS pixels). */
  update(width: number, height: number): void {
    if (width === this.size[0] && height === this.size[1]) return
    this.size = [width, height]
    for (const m of this.lineMats) m.resolution.set(width, height)
    this.overlay.update(width, height)
  }

  /** Drop every part, geometry and material. Each key's geometry is disposed once. */
  dispose(): void {
    for (const id of [...this.entries.keys()]) this.removePart(id)
    this.overlay.dispose()
  }

  private box(): { lo: Vector3; hi: Vector3; count: number } {
    if (this.bounds) return this.bounds
    const lo = new Vector3(Infinity, Infinity, Infinity)
    const hi = new Vector3(-Infinity, -Infinity, -Infinity)
    let count = 0
    for (const e of this.entries.values()) {
      if (!e.lo || !e.hi || !(e.lo.x <= e.hi.x)) continue
      lo.min(e.lo)
      hi.max(e.hi)
      count++
    }
    this.bounds = { lo, hi, count }
    return this.bounds
  }

  private acquire(key: string, mesh: PartMesh): KeyGeometry {
    let k = this.keys.get(key)
    if (!k) {
      const g = new BufferGeometry()
      g.setAttribute('position', new BufferAttribute(mesh.positions, 3))
      g.setAttribute('normal', new BufferAttribute(mesh.normals, 3))
      g.setIndex(new BufferAttribute(mesh.indices, 1))
      g.computeBoundingBox()
      g.computeBoundingSphere()
      const box = g.boundingBox!
      // `indirect` leaves the index as the server sent it, so a hit's faceIndex is the triangle's own number (scene.ts partGroup);
      // a mesh with no triangle gets no BVH (MeshBVH throws on it) and so cannot be hit
      const bvh = mesh.indices.length > 0 ? new MeshBVH(g, { indirect: true }) : null
      k = { key, mesh, geometry: g, bvh, edges: undefined, lo: box.min.clone(), hi: box.max.clone(), variants: new Map(), refs: 0 }
      this.keys.set(key, k)
    }
    k.refs++
    return k
  }

  private release(k: KeyGeometry, signature: string): void {
    if (signature !== '') {
      const v = k.variants.get(signature)
      if (v && --v.refs === 0) {
        k.variants.delete(signature)
        disposeSharing(v.geometry)
      }
    }
    if (--k.refs > 0) return
    this.keys.delete(k.key)
    for (const v of k.variants.values()) disposeSharing(v.geometry)
    k.geometry.dispose()
    k.edges?.dispose()
  }

  /** The key's edges as one LineSegmentsGeometry, built the first time a part of the key is drawn. */
  private edgesOf(k: KeyGeometry): LineSegmentsGeometry | null {
    if (k.edges !== undefined) return k.edges
    const edges = k.mesh.edges
    let n = 0
    for (const e of edges) n += Math.max(e.length / 3 - 1, 0)
    if (n === 0) return (k.edges = null)
    const out = new Float32Array(n * 6)
    let o = 0
    for (const e of edges) {
      for (let i = 0; i + 5 < e.length; i += 3) {
        out.set(e.subarray(i, i + 6), o)
        o += 6
      }
    }
    const g = new LineSegmentsGeometry()
    g.setPositions(out)
    g.userData['edgeCount'] = edges.length
    return (k.edges = g)
  }

  /**
   * The key's triangles grouped by colour slot for one face-colour layout. It shares the key geometry's attribute and
   * index objects (one set of GPU buffers per key); only the groups are its own. Copies of a part share their layout.
   */
  private variant(k: KeyGeometry, signature: string, slotOfFace: ReadonlyMap<number, number>): BufferGeometry {
    let v = k.variants.get(signature)
    if (!v) {
      const g = new BufferGeometry()
      g.setAttribute('position', k.geometry.getAttribute('position'))
      g.setAttribute('normal', k.geometry.getAttribute('normal'))
      g.setIndex(k.geometry.getIndex())
      g.boundingBox = k.geometry.boundingBox
      g.boundingSphere = k.geometry.boundingSphere
      const triangles = k.mesh.indices.length / 3
      let start = 0
      let slot = -1
      for (let t = 0; t <= triangles; t++) {
        const s = t < triangles ? (slotOfFace.get(k.mesh.triangleFace[t] ?? -1) ?? 0) : -2
        if (s === slot) continue
        if (slot >= 0 && t > start) g.addGroup(start * 3, (t - start) * 3, slot)
        start = t
        slot = s
      }
      v = { geometry: g, refs: 0 }
      k.variants.set(signature, v)
    }
    v.refs++
    return v.geometry
  }
}

/** Whether entry `e` already draws `part` with `alpha`: nothing that changes the picture differs. */
function drawnAs(e: Entry, part: DisplayPart, alpha: number): boolean {
  const a = e.part
  if (a.hidden !== part.hidden) return false
  if (part.hidden) return true
  return a.hash === part.hash && a.mesh === part.mesh && e.alpha === alpha && e.signature === signatureOf(part) && a.color.length === part.color.length && a.color.every((v, i) => v === part.color[i])
}

/**
 * `mesh` with its points placed by `matrix` (positions, normals, edges and vertices), for code that reads a part's
 * mesh where it sits (box select, N's flat-face test); the mesh itself when the matrix is the identity.
 */
export function placeMesh(mesh: PartMesh, matrix: Matrix4): PartMesh {
  if (matrix.equals(IDENTITY)) return mesh
  const v = new Vector3()
  const points = (src: Float32Array): Float32Array => {
    const out = new Float32Array(src.length)
    for (let i = 0; i + 2 < src.length; i += 3) {
      v.set(src[i] as number, src[i + 1] as number, src[i + 2] as number).applyMatrix4(matrix)
      out[i] = v.x
      out[i + 1] = v.y
      out[i + 2] = v.z
    }
    return out
  }
  const nm = new Matrix3().getNormalMatrix(matrix)
  const normals = new Float32Array(mesh.normals.length)
  for (let i = 0; i + 2 < normals.length; i += 3) {
    v.set(mesh.normals[i] as number, mesh.normals[i + 1] as number, mesh.normals[i + 2] as number).applyMatrix3(nm).normalize()
    normals[i] = v.x
    normals[i + 1] = v.y
    normals[i + 2] = v.z
  }
  return { ...mesh, positions: points(mesh.positions), normals, edges: mesh.edges.map(points), vertices: points(mesh.vertices) }
}

const IDENTITY = new Matrix4()

/**
 * Dispose a geometry that shares its buffers with a key's geometry. The renderer drops the GPU buffers of a disposed
 * geometry's attributes, so they are taken off first (looks.ts does the same for its face overlays).
 */
function disposeSharing(g: BufferGeometry): void {
  g.deleteAttribute('position')
  g.deleteAttribute('normal')
  g.setIndex(null)
  g.dispose()
}
