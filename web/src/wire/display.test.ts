// @vitest-environment node
import { readFileSync } from 'node:fs'
import { describe, expect, it } from 'vitest'
import { decodeDisplay, decodeMesh, WireError } from './index'
import type { AssemblyDisplay, StudioDisplay } from './index'

// Golden bytes written by scripts/web/display_fixtures.py (--check keeps them equal to what the server writes).
const dir = new URL('./fixtures/', import.meta.url)
const read = (name: string): Uint8Array => new Uint8Array(readFileSync(new URL(name, dir)))
const expected = JSON.parse(readFileSync(new URL('expected.json', dir), 'utf8')) as {
  meshes: Record<string, { tris: number; edges: number; edge_points: number; faces: number; verts: number }>
  parts: { id: string; mesh: string; group: string; tris: number; loc: number[][] | null; bbox: number[][] }[]
  instances: { id: string; part: string; T: number[][] }[]
  assembly_parts: string[]
}

function studio(): StudioDisplay {
  const d = decodeDisplay(read('studio.display.fsw'))
  if (d.kind !== 'studio') throw new Error('not a studio')
  return d as StudioDisplay
}

describe('decodeDisplay', () => {
  it('decodes the studio manifest: 8 parts, 2 mesh keys, placements as the fixture grid', () => {
    const d = studio()
    expect(d.parts).toHaveLength(8)
    expect(new Set(d.parts.map((p) => p.mesh)).size).toBe(2)
    expect(new Set(d.parts.map((p) => p.group)).size).toBe(2)
    expect(Object.keys(expected.meshes).sort()).toEqual([...new Set(d.parts.map((p) => p.mesh))].sort())
    d.parts.forEach((p, i) => {
      const e = expected.parts[i]!
      expect(p.id).toBe(e.id)
      expect(p.mesh).toBe(e.mesh)
      expect(p.tris).toBe(e.tris)
      expect(p.loc).toEqual(e.loc === null ? null : e.loc.flat())
      expect(p.bbox).toEqual(e.bbox)
    })
  })

  it('gives loc as 16 numbers, row-major: the translation is in elements 3, 7 and 11', () => {
    const d = studio()
    const p = d.parts[1]!
    expect(p.loc).toHaveLength(16)
    // copy 1 of shape 0 sits one pitch (50 mm) along x from copy 0
    const a = d.parts[0]!.loc!
    expect(p.loc![3]! - a[3]!).toBeCloseTo(50)
    expect(p.loc![7]! - a[7]!).toBeCloseTo(0)
    expect(p.loc!.slice(12)).toEqual([0, 0, 0, 1])
  })

  it('has no BREP and no mesh on a part', () => {
    const p = studio().parts[0]! as unknown as Record<string, unknown>
    expect(p['brep']).toBeUndefined()
    expect(p['mesh']).toEqual(expect.any(String))
  })

  it('decodes the assembly manifest: instances keep T, parts are DisplayParts by hash', () => {
    const d = decodeDisplay(read('assembly.display.fsw')) as AssemblyDisplay
    expect(d.kind).toBe('assembly')
    expect(Object.keys(d.parts).sort()).toEqual(expected.assembly_parts)
    expect(d.instances.map((i) => i.id)).toEqual(expected.instances.map((i) => i.id))
    for (const [i, inst] of d.instances.entries()) {
      expect(inst.T).toEqual(expected.instances[i]!.T)
      expect(d.parts[inst.part!]!.mesh).toEqual(expect.any(String))
    }
  })

  it('refuses a payload that is not a display', () => {
    expect(() => decodeDisplay(read('studio.display.fsw').subarray(0, 40))).toThrow(WireError)
  })
})

describe('decodeMesh', () => {
  for (const [key, want] of Object.entries(expected.meshes)) {
    it(`decodes ${key.slice(0, 8)}: triangle and edge counts as the Python writer recorded`, () => {
      const m = decodeMesh(read(`${key}.fsm1`), key)
      expect(m.indices.length / 3).toBe(want.tris)
      expect(m.triangleFace).toHaveLength(want.tris)
      expect(m.positions.length / 3).toBe(want.verts)
      expect(m.faceRanges).toHaveLength(want.faces)
      expect(m.edges).toHaveLength(want.edges)
      expect(m.edges.reduce((n, e) => n + e.length / 3, 0)).toBe(want.edge_points)
      expect(m.edges).toBe(m.edges) // unpacked once
      expect(Math.max(...m.triangleFace)).toBe(want.faces - 1)
    })
  }

  it('reads a block that sits at an unaligned offset of a larger buffer', () => {
    const [key, want] = Object.entries(expected.meshes)[0]!
    const block = read(`${key}.fsm1`)
    const big = new Uint8Array(block.length + 3)
    big.set(block, 3)
    expect(decodeMesh(big.subarray(3), key).indices.length / 3).toBe(want.tris)
  })

  it('throws an error naming the mesh key for a truncated block', () => {
    const key = Object.keys(expected.meshes)[0]!
    const block = read(`${key}.fsm1`)
    for (const cut of [block.length - 9, block.length >> 1, 20, 5]) {
      expect(() => decodeMesh(block.subarray(0, cut), key)).toThrow(key)
    }
    expect(() => decodeMesh(block.subarray(0, block.length - 9), key)).toThrow(WireError)
  })

  it('throws an error naming the mesh key for a wrong magic', () => {
    const key = Object.keys(expected.meshes)[0]!
    const block = read(`${key}.fsm1`).slice()
    block.set([0x58, 0x58, 0x58, 0x58])
    expect(() => decodeMesh(block, key)).toThrow(key)
    expect(() => decodeMesh(block, key)).toThrow(/FSM1 magic/)
  })
})
