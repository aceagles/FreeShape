// @vitest-environment node
import { readFileSync } from 'node:fs'
import { describe, expect, it } from 'vitest'
import { decodeOutputs, decodeWire, elementName, faceOfTriangle, isStudio, WireError } from './index'
import type { AssemblyOutputs, ElementKind, StudioOutputs } from './index'

const dir = new URL('../../fixtures/', import.meta.url)
const bytes = readFileSync(new URL('bracket.outputs.fsw', dir))
const expected = JSON.parse(readFileSync(new URL('bracket.expected.json', dir), 'utf8')) as {
  tab: string
  kind: string
  parts: number
  triangles: number
  edges: number
  faces: number
  vertices: number
  sketches: number
  features: [id: string, type: string, label: string, name: string][]
  rollback: number
  can_undo: boolean
  can_redo: boolean
  names: { part: number; kind: ElementKind; engine_index: number; index: number; name: string }[]
}

/** An ArrayBuffer holding exactly the fixture, as fetch().arrayBuffer() would give it. */
function payload(): ArrayBuffer {
  return bytes.buffer.slice(bytes.byteOffset, bytes.byteOffset + bytes.byteLength) as ArrayBuffer
}

function studio(): StudioOutputs {
  const out = decodeOutputs(payload())
  if (!isStudio(out)) throw new Error('fixture is not a studio')
  return out
}

function codeOf(fn: () => unknown): string {
  try {
    fn()
  } catch (e) {
    expect(e).toBeInstanceOf(WireError)
    return (e as WireError).code
  }
  throw new Error('did not throw')
}

describe('decoding the bracket fixture', () => {
  it('matches the counts the generator stored', () => {
    const out = studio()
    expect(out.tab).toBe(expected.tab)
    expect(out.kind).toBe(expected.kind)
    expect(out.parts).toHaveLength(expected.parts)
    expect(out.sketches).toHaveLength(expected.sketches)
    const meshes = out.parts.map((p) => p.mesh!)
    expect(meshes.reduce((n, m) => n + m.indices.length / 3, 0)).toBe(expected.triangles)
    expect(meshes.reduce((n, m) => n + m.edges.length, 0)).toBe(expected.edges)
    expect(meshes.reduce((n, m) => n + m.faceRanges.length, 0)).toBe(expected.faces)
    expect(meshes.reduce((n, m) => n + m.vertices.length / 3, 0)).toBe(expected.vertices)
  })

  it('views the mesh arrays on the response buffer without copying', () => {
    const buf = payload()
    const out = decodeOutputs(buf) as StudioOutputs
    const m = out.parts[0]!.mesh!
    for (const a of [m.positions, m.normals, m.indices, m.vertices, m.edges[0]!]) expect(a.buffer).toBe(buf)
    expect(m.positions.length).toBe(m.normals.length)
  })

  it('also decodes a payload that is not aligned inside its buffer', () => {
    const shifted = new Uint8Array(bytes.length + 3)
    shifted.set(bytes, 3)
    const out = decodeOutputs(shifted.subarray(3)) as StudioOutputs
    expect(out.parts[0]!.mesh!.positions).toEqual(studio().parts[0]!.mesh!.positions)
  })

  it('keeps face ranges, triangle faces and indices consistent (0-based)', () => {
    for (const p of studio().parts) {
      const m = p.mesh!
      let next = 0
      m.faceRanges.forEach(([start, end], face) => {
        expect(start).toBe(next)
        next = end
        for (let t = start; t < end; t++) expect(faceOfTriangle(m, t)).toBe(face)
      })
      expect(next).toBe(m.indices.length / 3)
      const vertexCount = m.positions.length / 3
      for (const i of m.indices) expect(i).toBeLessThan(vertexCount)
      for (const e of m.edges) expect(e.length % 3).toBe(0)
    }
  })

  it('maps every face index to an Element name', () => {
    for (const p of studio().parts) {
      const m = p.mesh!
      expect(p.names.face.size).toBeGreaterThan(0)
      for (let face = 0; face < m.faceRanges.length; face++) {
        expect(typeof elementName(p, 'face', face)).toBe('string')
      }
      for (const key of [...p.names.face.keys(), ...p.names.edge.keys(), ...p.names.vertex.keys()]) {
        expect(key).toBeGreaterThanOrEqual(0)
      }
      expect(Math.max(...p.names.face.keys())).toBeLessThan(m.faceRanges.length)
      expect(Math.max(...p.names.edge.keys())).toBeLessThan(m.edges.length)
      expect(Math.max(...p.names.vertex.keys())).toBeLessThan(m.vertices.length / 3)
    }
  })

  it('looks up three stored names by (part, kind, index)', () => {
    const out = studio()
    expect(expected.names).toHaveLength(3)
    for (const n of expected.names) {
      expect(n.index).toBe(n.engine_index - 1)
      expect(elementName(out.parts[n.part]!, n.kind, n.index)).toBe(n.name)
    }
  })

  it('decodes sketches', () => {
    const s = studio().sketches[0]!
    expect(s.plane.normal).toHaveLength(3)
    expect(s.regions).toHaveLength(s.regionNames.length)
    expect(s.names.face.get(0)).toBe(s.regionNames[0])
  })
})

interface TreeExpected {
  features: { id: string; type: string; label: string; name: string; suppressed: boolean; error: string | null; folder: string | null; hidden: boolean }[]
  folders: { id: string; name: string; open: boolean; suppressed: boolean; failed: number }[]
  rollback: number
  can_undo: boolean
  can_redo: boolean
  errors: Record<string, string>
}

function treeFixture(): { out: StudioOutputs; want: TreeExpected } {
  const b = readFileSync(new URL('tree.outputs.fsw', dir))
  const out = decodeOutputs(b.buffer.slice(b.byteOffset, b.byteOffset + b.byteLength) as ArrayBuffer)
  if (!isStudio(out)) throw new Error('fixture is not a studio')
  const want = JSON.parse(readFileSync(new URL('tree.expected.json', dir), 'utf8')) as TreeExpected
  return { out, want }
}

describe('the manipulators of a preview', () => {
  it('decodes the depth arrow of an extrude preview', () => {
    const b = readFileSync(new URL('preview.outputs.fsw', dir))
    const out = decodeOutputs(b.buffer.slice(b.byteOffset, b.byteOffset + b.byteLength) as ArrayBuffer)
    if (!isStudio(out)) throw new Error('fixture is not a studio')
    const want = JSON.parse(readFileSync(new URL('preview.expected.json', dir), 'utf8')) as {
      manipulators: { field: string; flip: string; origin: number[]; dir: number[]; value: number; symmetric: boolean; snap: string; min: number | null; label: string }[]
    }
    expect(out.manipulators).toEqual(want.manipulators)
    expect(out.manipulators).toHaveLength(1)
    expect(out.manipulators[0]).toMatchObject({ field: 'depth', flip: 'flip', value: 12, symmetric: false, min: null, snap: 'view', label: '12 mm' })
  })

  it('gives none for committed outputs and for a payload that predates the field', () => {
    expect(studio().manipulators).toEqual([])
  })
})

describe('the feature tree', () => {
  it('lists the bracket features in file order with their types, labels and names', () => {
    const out = studio()
    expect(out.hasTree).toBe(true)
    expect(out.features.map((f) => [f.id, f.type, f.label, f.name])).toEqual(expected.features)
    expect(out.features.map((f) => f.type)).toEqual(['sketch', 'extrude', 'fillet', 'sketch', 'hole', 'sketch', 'extrude', 'chamfer'])
    expect(out.features.map((f) => f.name).slice(0, 3)).toEqual(['Bracket profile', 'Extrude 1', 'Fillet 1'])
    expect(out.features.every((f) => !f.suppressed && f.error === null && f.folder === null)).toBe(true)
    expect(out.folders).toEqual([])
  })

  it('reports no rollback, no undo and no redo on a freshly opened tab', () => {
    const out = studio()
    expect(out.rollback).toBe(out.features.length)
    expect([out.rollback, out.canUndo, out.canRedo]).toEqual([expected.rollback, expected.can_undo, expected.can_redo])
    expect(out.canUndo).toBe(false)
    expect(out.canRedo).toBe(false)
  })

  it('decodes suppressed, failed, folder, hidden and rolled-back states', () => {
    const { out, want } = treeFixture()
    expect(out.features).toEqual(want.features)
    const by = (id: string) => out.features.find((f) => f.id === id)!
    expect(by('F3').suppressed).toBe(true)
    expect(by('F9').error).toBe('Select edges to fillet')
    expect(by('F9').error).toBe(out.errors['F9'])
    expect(by('F4').folder).toBe('D1')
    expect(by('F4').hidden).toBe(true)
    expect(out.features.map((f) => f.id)).toEqual(['F1', 'F2', 'F3', 'F4', 'F5', 'F9', 'F6', 'F7', 'F8'])
    expect(out.folders).toEqual(want.folders)
    expect(out.folders[0]).toMatchObject({ id: 'D1', name: 'Holes', open: true, suppressed: false, failed: 0 })
    expect(out.rollback).toBe(7)
    expect(out.features.slice(out.rollback).map((f) => f.id)).toEqual(['F7', 'F8'])
    expect(by('F2').name).toBe('Body')
    expect(by('F1').name).toBe('Bracket profile')
    expect([out.canUndo, out.canRedo]).toEqual([true, true])
  })

  it('decodes an older payload without the tree fields as an empty tree', () => {
    const root = decodeWire(payload()) as { fields: Record<string, unknown> }
    for (const k of ['features', 'folders', 'rollback', 'can_undo', 'can_redo']) expect(root.fields[k]).toBeDefined()
    // re-encode the header without the five fields: the same buffers, an older sender
    const view = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength)
    const hlen = view.getUint32(4, true)
    const header = JSON.parse(new TextDecoder().decode(bytes.subarray(8, 8 + hlen)))
    for (const k of ['features', 'folders', 'rollback', 'can_undo', 'can_redo']) delete header.root.f[k]
    const text = new TextEncoder().encode(JSON.stringify(header))
    const headerLen = text.length + ((8 - ((8 + text.length) % 8)) % 8)
    const start = 8 + hlen + ((8 - ((8 + hlen) % 8)) % 8)
    const buffers = bytes.subarray(start)
    const old = new Uint8Array(8 + headerLen + buffers.length)
    old.set(bytes.subarray(0, 4))
    new DataView(old.buffer).setUint32(4, headerLen, true)
    old.set(text, 8)
    old.fill(0x20, 8 + text.length, 8 + headerLen)
    old.set(buffers, 8 + headerLen)
    const out = decodeOutputs(old) as StudioOutputs
    expect(out.hasTree).toBe(false)
    expect(out.features).toEqual([])
    expect(out.folders).toEqual([])
    expect([out.rollback, out.canUndo, out.canRedo]).toEqual([0, false, false])
    expect(out.parts).toHaveLength(expected.parts)
  })
})

describe('the configuration table (I1.5)', () => {
  /** The bracket fixture's header rewritten by `edit`, the buffers untouched. */
  function rewritten(edit: (f: Record<string, unknown>) => void): StudioOutputs {
    const view = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength)
    const hlen = view.getUint32(4, true)
    const header = JSON.parse(new TextDecoder().decode(bytes.subarray(8, 8 + hlen)))
    edit(header.root.f)
    const text = new TextEncoder().encode(JSON.stringify(header))
    const headerLen = text.length + ((8 - ((8 + text.length) % 8)) % 8)
    const start = 8 + hlen + ((8 - ((8 + hlen) % 8)) % 8)
    const buffers = bytes.subarray(start)
    const out = new Uint8Array(8 + headerLen + buffers.length)
    out.set(bytes.subarray(0, 4))
    new DataView(out.buffer).setUint32(4, headerLen, true)
    out.set(text, 8)
    out.fill(0x20, 8 + text.length, 8 + headerLen)
    out.set(buffers, 8 + headerLen)
    return decodeOutputs(out) as StudioOutputs
  }

  it('reads the rows, their names and the active index', () => {
    const rows = [
      { name: 'Short', vars: { len: '10' }, suppress: [] },
      { name: 'Long', vars: { len: '20' }, suppress: ['F9'] },
    ]
    const out = rewritten((f) => {
      f['configs'] = rows
      f['config_names'] = ['Short', 'Long']
      f['active_config'] = 1
    })
    expect(out.configs).toEqual(rows)
    expect(out.configNames).toEqual(['Short', 'Long'])
    expect(out.activeConfig).toBe(1)
  })

  it('defaults them when the payload predates them', () => {
    const out = rewritten((f) => {
      for (const k of ['configs', 'config_names', 'active_config']) delete f[k]
    })
    expect([out.configs, out.configNames, out.activeConfig]).toEqual([[], [], 0])
    expect(studio().configs).toEqual([])
  })
})

describe('refusing bad payloads', () => {
  it('throws bad-magic for a wrong magic', () => {
    const b = new Uint8Array(bytes)
    b[0] = 0x58
    expect(codeOf(() => decodeWire(b))).toBe('bad-magic')
    expect(() => decodeWire(b)).toThrow(/FSW1/)
  })

  it('throws too-short for fewer than 8 bytes', () => {
    expect(codeOf(() => decodeWire(new Uint8Array(bytes.subarray(0, 5))))).toBe('too-short')
  })

  it('throws truncated-header when the header runs past the end', () => {
    expect(codeOf(() => decodeWire(new Uint8Array(bytes.subarray(0, 40))))).toBe('truncated-header')
  })

  it('throws truncated-buffers when the buffer region is cut', () => {
    expect(codeOf(() => decodeWire(new Uint8Array(bytes.subarray(0, bytes.length - 8))))).toBe('truncated-buffers')
  })

  it('throws trailing-bytes for extra bytes', () => {
    const b = new Uint8Array(bytes.length + 8)
    b.set(bytes)
    expect(codeOf(() => decodeWire(b))).toBe('trailing-bytes')
  })

  it('throws bad-header for a header that is not JSON', () => {
    const b = new Uint8Array(bytes)
    b[8] = 0x7b
    b[9] = 0x7b
    expect(codeOf(() => decodeWire(b))).toBe('bad-header')
  })

  it('throws bad-structure for a valid payload that is not outputs', () => {
    const header = new TextEncoder().encode('{"version":1,"buffers_size":0,"root":[1,2]}')
    const padded = new Uint8Array(Math.ceil((8 + header.length) / 8) * 8)
    padded.set([0x46, 0x53, 0x57, 0x31])
    new DataView(padded.buffer).setUint32(4, padded.length - 8, true)
    padded.set(header, 8)
    padded.fill(0x20, 8 + header.length)
    expect(codeOf(() => decodeOutputs(padded))).toBe('bad-structure')
  })
})

/** A fixture file as the ArrayBuffer fetch().arrayBuffer() would give. */
function fixture(name: string): ArrayBuffer {
  const b = readFileSync(new URL(name, dir))
  return b.buffer.slice(b.byteOffset, b.byteOffset + b.byteLength) as ArrayBuffer
}

/** A payload with `root` as its header's root and no buffers. */
function headerOnly(root: unknown): Uint8Array {
  const text = new TextEncoder().encode(JSON.stringify({ version: 1, buffers_size: 0, root }))
  const out = new Uint8Array(Math.ceil((8 + text.length) / 8) * 8)
  out.set([0x46, 0x53, 0x57, 0x31])
  new DataView(out.buffer).setUint32(4, out.length - 8, true)
  out.set(text, 8)
  out.fill(0x20, 8 + text.length)
  return out
}

// FS-78: the Python writer sends a dict or dataclass it meets twice as one "share" and then "ref" nodes (wire.py, since #74).
// The fixtures below come from that writer (web/fixtures/make_tags_fixture.py, make_two_boxes_fixture.py), and
// tests/test_wire_web_fixtures.py fails when the writer knows a tag the tags fixture lacks.
describe('every tag the Python writer sends', () => {
  const want = JSON.parse(readFileSync(new URL('tags.expected.json', dir), 'utf8')) as { tags: Record<string, number> }
  type Sample = Record<string, unknown> & { meshes: { cls: string; fields: Record<string, { data: Float32Array }> }[]; names: unknown[]; outers: { names: unknown; label: string }[] }
  const root = (): Sample => decodeWire(fixture('tags.fsw')) as Sample

  it('is in the fixture, shares and refs among them', () => {
    expect(Object.keys(want.tags).sort()).toEqual(['bytes', 'dc', 'dict', 'float', 'frozenset', 'int', 'ndarray', 'npscalar', 'ref', 'set', 'share', 'tuple'])
    expect(want.tags['share']).toBeGreaterThan(0)
    expect(want.tags['ref']).toBeGreaterThan(0)
  })

  it('decodes to the values the writer was given', () => {
    const r = root()
    expect(r['tuple']).toEqual([1, 'a', null])
    expect(r['set']).toEqual(new Set([7]))
    expect(r['frozenset']).toEqual(new Set(['x']))
    expect(r['dict']).toEqual(new Map<unknown, unknown>([[1, 'one'], [[2, 3], 'pair']]))
    expect(r['int']).toEqual([2n ** 60n, -(2n ** 60n)])
    expect(r['float']).toEqual([NaN, Infinity, -Infinity])
    expect(new TextDecoder().decode(r['bytes'] as Uint8Array)).toBe('FreeShape')
    expect(r['ndarray']).toMatchObject({ dtype: '<f8', shape: [2, 3], data: new Float64Array([0, 1, 2, 3, 4, 5]) })
    expect(r['npscalar']).toEqual([1.5, -4])
    expect(r.meshes[0]!.cls).toBe('MeshOut')
    expect(Array.from(r.meshes[0]!.fields['verts']!.data)).toEqual([0, 0, 0, 1, 0, 0, 0, 1, 0])
    expect(r.outers[0]!.label).toBe('outer')
  })

  it('gives one object for a share and each ref to it, never a copy', () => {
    const r = root()
    expect(r.meshes).toHaveLength(3)
    expect(r.meshes[1]).toBe(r.meshes[0])
    expect(r.meshes[2]).toBe(r.meshes[0])
    expect(r.names[1]).toBe(r.names[0])
    expect(r.outers[1]).toBe(r.outers[0])
    // a share inside a share: the names dict the shared `outer` holds is the one `names` holds
    expect(r.outers[0]!.names).toBe(r.names[0])
    expect((r.names[0] as { face: Map<number, string> }).face.get(1)).toBe('Face1')
  })

  it('refuses a ref with no earlier share, a share number used twice, and a share without a value', () => {
    const shared = { $: 'share', n: 0, v: { k: 1 } }
    expect(decodeWire(headerOnly([shared, { $: 'ref', n: 0 }]))).toEqual([{ k: 1 }, { k: 1 }])
    expect(() => decodeWire(headerOnly([shared, { $: 'ref', n: 7 }]))).toThrow(/'ref' names 7/)
    expect(codeOf(() => decodeWire(headerOnly([{ $: 'ref', n: 0 }, shared])))).toBe('bad-node')
    expect(codeOf(() => decodeWire(headerOnly([shared, { $: 'ref', n: '0' }])))).toBe('bad-node')
    expect(() => decodeWire(headerOnly([shared, { $: 'share', n: 0, v: 1 }]))).toThrow(/'share' needs a new integer/)
    expect(codeOf(() => decodeWire(headerOnly([{ $: 'share', n: 0 }])))).toBe('bad-node')
    // a share is known only once its value is read, so it cannot hold a ref to itself
    expect(codeOf(() => decodeWire(headerOnly([{ $: 'share', n: 0, v: [{ $: 'ref', n: 0 }] }])))).toBe('bad-node')
    expect(codeOf(() => decodeWire(headerOnly([{ $: 'bogus' }])))).toBe('bad-node')
  })
})

describe('a Part Studio whose parts share one name map (an imported STEP of two solids)', () => {
  const want = JSON.parse(readFileSync(new URL('two_boxes.expected.json', dir), 'utf8')) as {
    parts: { id: string; name: string; triangles: number; names: Record<ElementKind, Record<string, string>> }[]
    one_names_dict: boolean
    share: number
    ref: number
  }
  const out = (): StudioOutputs => {
    const o = decodeOutputs(fixture('two_boxes.outputs.fsw'))
    if (!isStudio(o)) throw new Error('fixture is not a studio')
    return o
  }

  it('is a payload with a share and a ref in it', () => {
    expect(want.one_names_dict).toBe(true)
    expect(want.share).toBeGreaterThan(0)
    expect(want.ref).toBeGreaterThan(0)
  })

  it('decodes every part with its mesh and its names', () => {
    const parts = out().parts
    expect(parts.map((p) => [p.id, p.name, p.mesh!.indices.length / 3])).toEqual(want.parts.map((p) => [p.id, p.name, p.triangles]))
    parts.forEach((p, i) => {
      for (const kind of ['face', 'edge', 'vertex'] as const) {
        const names = Object.entries(want.parts[i]!.names[kind])
        expect(p.names[kind].size).toBe(names.length)
        for (const [engineIndex, name] of names) expect(elementName(p, kind, Number(engineIndex) - 1)).toBe(name)
      }
    })
  })

  it('keeps one name map for the parts that share it', () => {
    const parts = out().parts
    expect(parts).toHaveLength(2)
    expect(parts[1]!.names).toBe(parts[0]!.names)
    expect(parts[1]!.mesh).not.toBe(parts[0]!.mesh)
  })
})

describe('the relations of an Assembly (I2.3)', () => {
  const asm = readFileSync(new URL('hinge.assembly.fsw', dir))

  /** The hinge Assembly fixture's header rewritten by `edit`, the buffers untouched. */
  function rewritten(edit: (f: Record<string, unknown>) => void): AssemblyOutputs {
    const view = new DataView(asm.buffer, asm.byteOffset, asm.byteLength)
    const hlen = view.getUint32(4, true)
    const header = JSON.parse(new TextDecoder().decode(asm.subarray(8, 8 + hlen)))
    edit(header.root.f)
    const text = new TextEncoder().encode(JSON.stringify(header))
    const headerLen = text.length + ((8 - ((8 + text.length) % 8)) % 8)
    const start = 8 + hlen + ((8 - ((8 + hlen) % 8)) % 8)
    const buffers = asm.subarray(start)
    const out = new Uint8Array(8 + headerLen + buffers.length)
    out.set(asm.subarray(0, 4))
    new DataView(out.buffer).setUint32(4, headerLen, true)
    out.set(text, 8)
    out.fill(0x20, 8 + text.length, 8 + headerLen)
    out.set(buffers, 8 + headerLen)
    return decodeOutputs(out) as AssemblyOutputs
  }

  it('decodes a relation: id, type, both mate freedoms, ratio, flags and error', () => {
    const out = rewritten((f) => {
      f['relations'] = [
        {
          $: 'dc',
          t: 'RelationOut',
          f: {
            id: 'R1',
            name: 'Gear 1',
            type: 'gear',
            a: { mate: 'M4', dof: 'rz' },
            b: { mate: 'M5', dof: 'rz' },
            ratio: -2.5,
            reverse: true,
            suppressed: false,
            error: "Can't be solved together",
          },
        },
      ]
    })
    expect(out.relations).toEqual([
      {
        id: 'R1',
        name: 'Gear 1',
        type: 'gear',
        a: { mate: 'M4', dof: 'rz' },
        b: { mate: 'M5', dof: 'rz' },
        ratio: -2.5,
        reverse: true,
        suppressed: false,
        error: "Can't be solved together",
      },
    ])
  })

  it('gives [] for an older payload and for an Assembly with no relations', () => {
    expect(rewritten((f) => delete f['relations']).relations).toEqual([])
    expect(rewritten(() => undefined).relations).toEqual([])
  })
})
