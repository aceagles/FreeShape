import { describe, expect, it } from 'vitest'
import { fixture } from '../test/fixtures'
import { decodeOutputs } from '../wire'
import type { Sketch, StudioOutputs } from '../wire'
import { inRegion, regionsOfSketch } from './regions'

// FS-78: the server sends each region's outline, so regions that crossing curves cut out of each other are drawn and
// picked. Before, the client rebuilt outlines from the sketch's closed loops only, and such pieces had no shape.

/** The bracket fixture's bytes with `outlines` added to its one sketch, as a server with FS-78 sends it. */
function bracketWithOutlines(outlines: unknown): StudioOutputs {
  const { bytes } = fixture('bracket')
  const raw = new Uint8Array(bytes)
  const hlen = new DataView(bytes).getUint32(4, true)
  const header = JSON.parse(new TextDecoder().decode(raw.subarray(8, 8 + hlen)))
  header.root.f.sketches[0].f.outlines = outlines
  const text = new TextEncoder().encode(JSON.stringify(header))
  const padded = new Uint8Array(Math.ceil((8 + text.length) / 8) * 8 - 8).fill(0x20)
  padded.set(text)
  const out = new Uint8Array(8 + padded.length + (raw.length - 8 - hlen))
  out.set(raw.subarray(0, 8))
  new DataView(out.buffer).setUint32(4, padded.length, true)
  out.set(padded, 8)
  out.set(raw.subarray(8 + hlen), 8 + padded.length)
  return decodeOutputs(out.buffer) as StudioOutputs
}

/**
 * Two 10 x 10 squares on the Top plane that overlap in a 4 x 10 band: three regions, none of them bounded by one closed
 * loop of the sketch. The server's regions (centroid, area) and outlines are written out as it gives them.
 */
const sq = (x0: number): Record<string, unknown> => ({ [`a${x0}`]: [x0, 0], [`b${x0}`]: [x0 + 10, 0], [`c${x0}`]: [x0 + 10, 10], [`d${x0}`]: [x0, 10] })
const lines = (x0: number) =>
  Object.fromEntries(
    ['a', 'b', 'c', 'd'].map((k, i, all) => [`l${k}${x0}`, { type: 'line', p1: `${k}${x0}`, p2: `${all[(i + 1) % 4]}${x0}`, construction: false }]),
  )
const box = (u0: number, u1: number): [number, number][] => [
  [u0, 0],
  [u1, 0],
  [u1, 10],
  [u0, 10],
]
function overlapping(outlines?: [number, number][][][]): Sketch {
  return {
    id: 'F1',
    name: 'Sketch 1',
    plane: { origin: [0, 0, 0], xdir: [1, 0, 0], normal: [0, 0, 1] },
    sketch: { points: { origin: [0, 0], ...sq(0), ...sq(6) }, entities: { ...lines(0), ...lines(6) }, constraints: [] },
    regions: [
      { c: [3, 5, 0], area: 60, loops: 1, edges: 4 },
      { c: [8, 5, 0], area: 40, loops: 1, edges: 4 },
      { c: [13, 5, 0], area: 60, loops: 1, edges: 4 },
    ],
    names: {} as Sketch['names'],
    regionNames: [null, null, null],
    hash: '',
    ...(outlines ? { outlines } : {}),
  }
}

describe('region outlines from the server', () => {
  it('are decoded from the wire, and are empty from a server that sends none', () => {
    const loop = [
      [0, 0],
      [60, 0],
      [60, 6],
    ]
    expect(bracketWithOutlines([[loop]]).sketches[0]!.outlines).toEqual([[loop]])
    expect(fixture('bracket').outputs.sketches[0]!.outlines).toEqual([])
  })

  it('give every region of overlapping profiles a shape that picks it', () => {
    const shapes = regionsOfSketch(overlapping([[box(0, 6)], [box(6, 10)], [box(10, 16)]]))!.shapes
    expect(shapes.map((s) => s.index)).toEqual([0, 1, 2])
    // the overlap band picks the middle region only
    expect(shapes.filter((s) => inRegion(s, 8, 5)).map((s) => s.index)).toEqual([1])
    expect(shapes.filter((s) => inRegion(s, 2, 5)).map((s) => s.index)).toEqual([0])
    expect(shapes.filter((s) => inRegion(s, 14, 5)).map((s) => s.index)).toEqual([2])
  })

  it('without them, the pieces of overlapping profiles have no shape (the fallback outline is a whole loop)', () => {
    expect(regionsOfSketch(overlapping())!.shapes).toEqual([])
  })

  it('a region the server sent no outline for falls back to the outline made from the sketch', () => {
    const { outputs } = fixture('bracket')
    const sk = outputs.sketches[0]!
    const shapes = regionsOfSketch({ ...sk, outlines: [[]] })!.shapes
    expect(shapes.map((s) => s.index)).toEqual([0])
    expect(shapes[0]!.loops[0]!.length).toBeGreaterThanOrEqual(6)
  })
})
