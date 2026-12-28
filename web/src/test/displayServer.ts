import { decodeWire, isDataclass, isNdArray } from '../wire/decode'
import type { DataclassNode, NdArray } from '../wire/decode'
import type { Call } from './fakes'

/**
 * A fake server for the display route, for unit tests (card I2.7).
 *
 * The shell loads a tab from GET .../tabs/<tab>/display (a manifest) and GET .../meshes/<key> (one FSM1 block per mesh).
 * The tests hold recorded full outputs (web/fixtures/*.fsw: meshes inside), so {@link displayReply} turns those into the
 * bytes the real routes send: the manifest in the engine wire format (FSW1) and the mesh blocks in FSM1 (freeshape/display.py),
 * both written here by a small test-only encoder, and the client decodes them with its ordinary decoders. A Drawing,
 * Variables or other tab has no manifest of its own; the server passes its outputs through, and so does this.
 *
 * A stub calls `displayReply(call, outputsBytes, 'T1')` first and returns what it gives back when it is not undefined:
 *
 *   const stub = stubFetch((c) => displayReply(c, bytes, 'T1') ?? (c.url.endsWith('/edit') ? { json: {} } : undefined))
 */
type Reply = { status?: number; json?: unknown; bytes?: ArrayBuffer; headers?: Record<string, string> }

const ALIGN = 8
const pad = (n: number): number => (ALIGN - (n % ALIGN)) % ALIGN

/** Every mesh block served so far, by key. A key is named by the part's geometry hash, as the server's is. */
const blocks = new Map<string, ArrayBuffer>()

class Writer {
  private readonly chunks: Uint8Array[] = []
  private size = 0

  /** Put `raw` in the buffer region, 8-aligned: its [off, len]. */
  buffer(raw: Uint8Array): { off: number; len: number } {
    const off = this.size
    this.chunks.push(raw, new Uint8Array(pad(raw.length)))
    this.size += raw.length + pad(raw.length)
    return { off, len: raw.length }
  }

  finish(): Uint8Array {
    const region = new Uint8Array(this.size)
    let at = 0
    for (const c of this.chunks) {
      region.set(c, at)
      at += c.length
    }
    return region
  }
}

function bytesOf(a: ArrayBufferView): Uint8Array {
  return new Uint8Array(a.buffer as ArrayBuffer, a.byteOffset, a.byteLength)
}

function node(x: unknown, w: Writer): unknown {
  if (x === null || typeof x === 'boolean' || typeof x === 'string') return x
  if (typeof x === 'number') return Number.isFinite(x) ? x : { $: 'float', v: Number.isNaN(x) ? 'nan' : x > 0 ? 'inf' : '-inf' }
  if (typeof x === 'bigint') return { $: 'int', v: x.toString() }
  if (Array.isArray(x)) return x.map((v) => node(v, w))
  if (x instanceof Set) return { $: 'set', v: [...x].map((v) => node(v, w)) }
  if (x instanceof Map) return { $: 'dict', items: [...x].map(([k, v]) => [node(k, w), node(v, w)]) }
  if (x instanceof Uint8Array) return { $: 'bytes', ...w.buffer(x) }
  if (isNdArray(x)) return { $: 'ndarray', dtype: x.dtype, shape: [...x.shape], ...w.buffer(bytesOf(x.data)) }
  if (isDataclass(x)) {
    const f: Record<string, unknown> = {}
    for (const [k, v] of Object.entries(x.fields)) f[k] = node(v, w)
    return { $: 'dc', t: x.cls, f }
  }
  const out: Record<string, unknown> = {}
  for (const [k, v] of Object.entries(x as Record<string, unknown>)) out[k] = node(v, w)
  return out
}

/** The engine wire format (freeshape/engine/wire.py) of a decoded tree: the reverse of decodeWire. */
export function encodeWire(root: unknown): ArrayBuffer {
  const w = new Writer()
  const tree = node(root, w)
  const region = w.finish()
  const json = new TextEncoder().encode(JSON.stringify({ version: 1, buffers_size: region.length, root: tree }))
  const hlen = json.length + pad(json.length)
  const out = new Uint8Array(8 + hlen + region.length)
  out.set([0x46, 0x53, 0x57, 0x31])
  new DataView(out.buffer).setUint32(4, hlen, true)
  out.fill(0x20, 8, 8 + hlen)
  out.set(json, 8)
  out.set(region, 8 + hlen)
  return out.buffer
}

const fieldsOf = (x: unknown): Record<string, unknown> => (x as DataclassNode).fields as Record<string, unknown>

const EMPTY_MESH: Record<string, unknown> = {
  verts: ['<f4', [0, 3], new Float32Array(0)],
  normals: ['<f4', [0, 3], new Float32Array(0)],
  tris: ['<u4', [0, 3], new Uint32Array(0)],
  tri_face: ['<i4', [0], new Int32Array(0)],
  vertices: ['<f4', [0, 3], new Float32Array(0)],
  face_ranges: ['<u4', [0, 2], new Uint32Array(0)],
}

/** One FSM1 block (freeshape/display.py encode_mesh) for a decoded MeshOut, or an empty block for null. */
export function encodeMesh(mesh: unknown): ArrayBuffer {
  const arrays: Array<[string, string, number[], ArrayBufferView]> = []
  if (mesh === null) {
    for (const [name, v] of Object.entries(EMPTY_MESH)) arrays.push([name, ...(v as [string, number[], ArrayBufferView])])
    arrays.push(['edge_points', '<f4', [0, 3], new Float32Array(0)], ['edge_offsets', '<u4', [1], new Uint32Array([0])])
  } else {
    const f = fieldsOf(mesh)
    for (const name of ['verts', 'normals', 'tris', 'tri_face', 'vertices']) {
      const a = f[name] as NdArray
      arrays.push([name, a.dtype, [...a.shape], a.data])
    }
    const ranges = f['face_ranges'] as number[][]
    arrays.push(['face_ranges', '<u4', [ranges.length, 2], new Uint32Array(ranges.flat())])
    const polys = (f['edge_polys'] as NdArray[]).map((p) => p.data as Float32Array)
    const offsets = [0]
    for (const p of polys) offsets.push((offsets[offsets.length - 1] as number) + p.length / 3)
    const points = new Float32Array(offsets[offsets.length - 1]! * 3)
    let at = 0
    for (const p of polys) {
      points.set(p, at)
      at += p.length
    }
    arrays.push(['edge_points', '<f4', [points.length / 3, 3], points], ['edge_offsets', '<u4', [offsets.length], new Uint32Array(offsets)])
  }
  const header = new TextEncoder().encode(JSON.stringify({ version: 1, arrays: arrays.map(([name, dtype, shape]) => ({ name, dtype, shape })) }))
  const head = 8 + header.length
  const total = head + pad(head) + arrays.reduce((n, [, , , d]) => n + d.byteLength + pad(d.byteLength), 0)
  const out = new Uint8Array(total)
  out.set([0x46, 0x53, 0x4d, 0x31])
  new DataView(out.buffer).setUint32(4, header.length, true)
  out.set(header, 8)
  let pos = head + pad(head)
  for (const [, , , d] of arrays) {
    out.set(bytesOf(d), pos)
    pos += d.byteLength + pad(d.byteLength)
  }
  return out.buffer
}

function bboxOf(mesh: unknown): [number[], number[]] {
  const lo = [Infinity, Infinity, Infinity]
  const hi = [-Infinity, -Infinity, -Infinity]
  const p = mesh === null ? new Float32Array(0) : ((fieldsOf(mesh)['verts'] as NdArray).data as Float32Array)
  for (let i = 0; i + 2 < p.length; i += 3) {
    for (let k = 0; k < 3; k++) {
      lo[k] = Math.min(lo[k]!, p[i + k]!)
      hi[k] = Math.max(hi[k]!, p[i + k]!)
    }
  }
  return Number.isFinite(lo[0]) ? [lo, hi] : [[0, 0, 0], [0, 0, 0]]
}

/** A full PartOut as the manifest lists it (DisplayPart), its mesh block filed under the part's hash. */
function displayPart(part: unknown): DataclassNode {
  const f = fieldsOf(part)
  const mesh = f['mesh']
  const hash = f['hash'] as string
  const key = mesh === null ? 'empty' : `mesh-${hash}`
  if (!blocks.has(key)) blocks.set(key, encodeMesh(mesh))
  const tris = mesh === null ? 0 : (fieldsOf(mesh)['tris'] as NdArray).data.length / 3
  return {
    cls: 'DisplayPart',
    fields: {
      id: f['id'], name: f['name'], color: f['color'], hidden: f['hidden'], hash, names: f['names'], face_colors: f['face_colors'] ?? null,
      loc: null, mesh: key, tris, bbox: bboxOf(mesh), group: hash,
    },
  }
}

/** The manifest of full outputs: a Part Studio or Assembly becomes its display class; any other tab is passed through. */
export function displayManifest(outputs: ArrayBuffer): ArrayBuffer {
  let root: unknown
  try {
    root = decodeWire(outputs)
  } catch {
    return outputs // not wire bytes: a test of an unreadable reply wants the client to meet them as they are
  }
  if (!isDataclass(root)) return outputs
  const f = root.fields as Record<string, unknown>
  if (root.cls === 'StudioOutputs') {
    const parts = (f['parts'] as unknown[]).map(displayPart)
    const context = (f['context'] as unknown[]).map(displayPart)
    return encodeWire({ cls: 'StudioDisplay', fields: { ...f, parts, context } })
  }
  if (root.cls === 'AssemblyOutputs') {
    const parts = Object.fromEntries(Object.entries(f['parts'] as Record<string, unknown>).map(([h, p]) => [h, displayPart(p)]))
    return encodeWire({ cls: 'AssemblyDisplay', fields: { ...f, parts } })
  }
  return outputs
}

const DISPLAY = /\/documents\/[^/]+\/tabs\/([^/]+)\/display$/
const MESH = /\/documents\/[^/]+\/meshes\/([^/?]+)$/

/**
 * The reply to a GET .../display or .../meshes/<key> from a stubbed fetch, for a tab whose outputs are `outputs`;
 * undefined for any other request. Give `tab` to answer only that tab's manifest (a mesh request is answered
 * for any key a manifest has listed).
 */
export function displayReply(call: Call, outputs: ArrayBuffer, tab?: string): Reply | undefined {
  if (call.method !== 'GET') return undefined
  const d = DISPLAY.exec(call.url.split('?')[0]!)
  if (d !== null) return tab === undefined || d[1] === tab ? { bytes: displayManifest(outputs) } : undefined
  return meshReply(call)
}

/** The reply to a GET .../meshes/<key> for a key some manifest has listed; undefined for any other request. */
export function meshReply(call: Call): Reply | undefined {
  const m = call.method === 'GET' ? MESH.exec(call.url.split('?')[0]!) : null
  if (m === null) return undefined
  const block = blocks.get(decodeURIComponent(m[1]!))
  return block === undefined ? { status: 404, json: { error: 'no such mesh' } } : { bytes: block }
}

/** {@link displayReply} for a stub of `fetch` that answers with a Response. */
export function displayResponse(url: string, init: RequestInit | undefined, outputs: ArrayBuffer, tab?: string): Response | undefined {
  const r = displayReply({ method: init?.method ?? 'GET', url, body: undefined, headers: {} }, outputs, tab)
  return r === undefined ? undefined : r.bytes ? new Response(r.bytes, { status: r.status ?? 200 }) : new Response(JSON.stringify(r.json ?? {}), { status: r.status ?? 200 })
}
