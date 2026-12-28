import { WireError } from './errors'
import type { PartMesh } from './types'

/**
 * The reader for an FSM1 display mesh block (freeshape/display.py), the body of GET /documents/<id>/meshes/<key>.
 *
 *   "FSM1", u32 LE header length H, H bytes of JSON {version: 1, arrays: [{name, dtype, shape}]}, zero padding to 8,
 *   then each array's bytes in header order, every array starting on a multiple of 8.
 *
 * It gives the {@link PartMesh} the viewport draws, with the arrays as views over `input` (no copy at an aligned
 * offset). The block is one geometry in its own frame: a part is drawn by placing it with `DisplayPart.loc`.
 * `edges` is not built until it is read: a mesh that is only drawn as triangles never pays for its polylines.
 */

const VERSION = 1
const ALIGN = 8
const LITTLE_ENDIAN = new Uint8Array(new Uint16Array([1]).buffer)[0] === 1

type Ctor = { new (buffer: ArrayBuffer, byteOffset: number, length: number): Float32Array | Uint32Array | Int32Array; BYTES_PER_ELEMENT: number }
const DTYPES: Record<string, Ctor> = { '<f4': Float32Array, '<u4': Uint32Array, '<i4': Int32Array }

/** name -> [dtype, trailing dimension (0: one-dimensional)] of the arrays a block must hold. */
const REQUIRED: Record<string, readonly [string, number]> = {
  verts: ['<f4', 3],
  normals: ['<f4', 3],
  tris: ['<u4', 3],
  tri_face: ['<i4', 0],
  vertices: ['<f4', 3],
  face_ranges: ['<u4', 2],
  edge_points: ['<f4', 3],
  edge_offsets: ['<u4', 0],
}

function pad(n: number): number {
  return (ALIGN - (n % ALIGN)) % ALIGN
}

/** Decode one FSM1 block. `key` is the mesh key it was fetched under: every error names it. Throws {@link WireError}. */
export function decodeMesh(input: ArrayBuffer | ArrayBufferView, key: string): PartMesh {
  const bad = (what: string): WireError => new WireError('bad-mesh', `mesh ${key}: ${what}`)
  if (!LITTLE_ENDIAN) throw new WireError('unsupported', 'big-endian hosts are not supported')
  const bytes = ArrayBuffer.isView(input) ? new Uint8Array(input.buffer as ArrayBuffer, input.byteOffset, input.byteLength) : new Uint8Array(input)
  if (bytes.length < 8) throw bad(`block is ${bytes.length} bytes, shorter than the 8-byte prefix`)
  if (bytes[0] !== 0x46 || bytes[1] !== 0x53 || bytes[2] !== 0x4d || bytes[3] !== 0x31) throw bad('block does not start with the FSM1 magic')
  const hlen = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength).getUint32(4, true)
  if (8 + hlen > bytes.length) throw bad(`header length ${hlen} runs past the end of the ${bytes.length}-byte block (truncated)`)
  let header: unknown
  try {
    header = JSON.parse(new TextDecoder('utf-8', { fatal: true }).decode(bytes.subarray(8, 8 + hlen)))
  } catch (e) {
    throw bad(`header is not valid UTF-8 JSON: ${(e as Error).message}`)
  }
  const h = header as { version?: unknown; arrays?: unknown } | null
  if (typeof h !== 'object' || h === null || !Array.isArray(h.arrays)) throw bad('header has no array list')
  if (h.version !== VERSION) throw bad(`unsupported FSM1 version ${String(h.version)}`)

  let pos = 8 + hlen
  pos += pad(pos)
  const got = new Map<string, Float32Array | Uint32Array | Int32Array>()
  for (const spec of h.arrays as unknown[]) {
    const s = spec as { name?: unknown; dtype?: unknown; shape?: unknown }
    const want = typeof s?.name === 'string' ? REQUIRED[s.name] : undefined
    if (typeof s?.name !== 'string' || typeof s.dtype !== 'string' || !Array.isArray(s.shape)) throw bad('header has a malformed array entry')
    const ctor = DTYPES[s.dtype]
    if (!ctor) throw bad(`array ${s.name} has unsupported dtype ${s.dtype}`)
    const dims = s.shape as unknown[]
    if (dims.length > 2 || dims.some((d) => typeof d !== 'number' || !Number.isInteger(d) || d < 0)) throw bad(`array ${s.name} has a bad shape`)
    const count = (dims as number[]).reduce((a, b) => a * b, 1)
    const len = count * ctor.BYTES_PER_ELEMENT
    if (pos + len > bytes.length) throw bad(`block is truncated: array ${s.name} needs ${len} bytes at offset ${pos}, the block ends at ${bytes.length}`)
    if (want) {
      const ok = s.dtype === want[0] && (want[1] === 0 ? dims.length === 1 : dims.length === 2 && dims[1] === want[1])
      if (!ok) throw bad(`array ${s.name} is ${s.dtype} [${dims.join(', ')}], not the ${want[0]} shape the format needs`)
    }
    const abs = bytes.byteOffset + pos
    // 8-aligned in the block; a block sliced at an odd offset of a larger buffer is copied (this one array)
    const data =
      abs % ctor.BYTES_PER_ELEMENT === 0
        ? new ctor(bytes.buffer as ArrayBuffer, abs, count)
        : new ctor(bytes.slice(pos, pos + len).buffer as ArrayBuffer, 0, count)
    got.set(s.name, data)
    pos += len + pad(len)
  }
  for (const name of Object.keys(REQUIRED)) if (!got.has(name)) throw bad(`block has no ${name} array`)

  const positions = got.get('verts') as Float32Array
  const normals = got.get('normals') as Float32Array
  const indices = got.get('tris') as Uint32Array
  const triFace = got.get('tri_face') as Int32Array
  const ranges = got.get('face_ranges') as Uint32Array
  const points = got.get('edge_points') as Float32Array
  const offsets = got.get('edge_offsets') as Uint32Array
  const triangles = indices.length / 3
  if (triFace.length !== triangles) throw bad(`${triFace.length} face ids for ${triangles} triangles`)
  if (normals.length !== positions.length) throw bad('normals and verts differ in length')
  const pointCount = points.length / 3
  if (offsets.length === 0 || offsets[0] !== 0 || offsets[offsets.length - 1] !== pointCount) {
    throw bad(`edge_offsets do not run from 0 to the ${pointCount} edge points`)
  }
  for (let i = 1; i < offsets.length; i++) if ((offsets[i] as number) < (offsets[i - 1] as number)) throw bad('edge_offsets are not in order')
  const faceRanges: (readonly [number, number])[] = []
  for (let i = 0; i < ranges.length; i += 2) {
    const a = ranges[i] as number
    const b = ranges[i + 1] as number
    if (a > b || b > triangles) throw bad(`face_ranges[${i / 2}] is not a [start, end] inside the ${triangles} triangles`)
    faceRanges.push([a, b])
  }
  const triangleFace = new Int32Array(triFace.length)
  for (let t = 0; t < triFace.length; t++) triangleFace[t] = (triFace[t] as number) - 1

  let edges: Float32Array[] | null = null
  return {
    positions,
    normals,
    indices,
    triangleFace,
    faceRanges,
    get edges(): readonly Float32Array[] {
      if (edges === null) {
        edges = []
        for (let i = 0; i + 1 < offsets.length; i++) edges.push(points.subarray(3 * (offsets[i] as number), 3 * (offsets[i + 1] as number)))
      }
      return edges
    },
    vertices: got.get('vertices') as Float32Array,
  }
}
