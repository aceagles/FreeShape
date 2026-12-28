import { decodeOutputs } from '../wire/outputs'
import type { WireInput } from '../wire/decode'
import type { AssemblyDisplay, AssemblyOutputs, DisplayPart, Part, PartMesh, StudioDisplay, StudioOutputs, TabDisplay, Vec3 } from '../wire/types'

/**
 * Card I2.4 moved the Part Studio loader from GET .../outputs to the display manifest and its mesh blocks. The unit tests
 * that drive the shell answer .../outputs with the recorded fixtures (web/fixtures/*.fsw: full outputs, meshes inside),
 * and the client has no wire encoder to turn those into a manifest and FSM1 blocks. So for unit tests only (setup.ts):
 * a display request asks the fixture's .../outputs, a full Part Studio root decodes to the manifest it stands for (each
 * part's mesh keyed by its hash, unplaced), and a mesh request for such a key is answered from memory. A real manifest
 * (web/src/wire/fixtures) decodes as itself, so the loader's own tests (studioOutputs.test.tsx) see the real thing.
 */
export const shimMeshes = new Map<string, PartMesh>()

const EMPTY: PartMesh = {
  positions: new Float32Array(0),
  normals: new Float32Array(0),
  indices: new Uint32Array(0),
  triangleFace: new Int32Array(0),
  faceRanges: [],
  edges: [],
  vertices: new Float32Array(0),
}

function bboxOf(mesh: PartMesh): readonly [Vec3, Vec3] {
  const lo = [Infinity, Infinity, Infinity]
  const hi = [-Infinity, -Infinity, -Infinity]
  const p = mesh.positions
  for (let i = 0; i + 2 < p.length; i += 3) {
    for (let k = 0; k < 3; k++) {
      lo[k] = Math.min(lo[k]!, p[i + k]!)
      hi[k] = Math.max(hi[k]!, p[i + k]!)
    }
  }
  if (!Number.isFinite(lo[0])) return [[0, 0, 0], [0, 0, 0]]
  return [lo as unknown as Vec3, hi as unknown as Vec3]
}

/** A full outputs part as the manifest lists it; its mesh is held under the returned key. */
export function partAsDisplay(p: Part): DisplayPart {
  const mesh = p.mesh ?? EMPTY
  const key = p.mesh === null ? 'shim-empty' : `shim-${p.hash}`
  shimMeshes.set(key, mesh)
  return { id: p.id, name: p.name, color: p.color, hidden: p.hidden, hash: p.hash, names: p.names, faceColors: p.faceColors, loc: null, mesh: key, tris: mesh.indices.length / 3, bbox: bboxOf(mesh), group: p.hash }
}

export function outputsAsDisplay(o: StudioOutputs): StudioDisplay {
  return { ...o, parts: o.parts.map(partAsDisplay), context: o.context.map(partAsDisplay) }
}

/** An Assembly's full outputs as the manifest they stand for: each part's mesh keyed by its hash (card I2.5). */
export function assemblyAsDisplay(o: AssemblyOutputs): AssemblyDisplay {
  return { ...o, parts: Object.fromEntries(Object.entries(o.parts).map(([h, p]) => [h, partAsDisplay(p)])) }
}

/** decodeDisplay for unit tests: the real one, or for full outputs, the manifest they stand for. */
export function shimDecodeDisplay(real: (input: WireInput) => TabDisplay, input: WireInput): TabDisplay {
  try {
    return real(input)
  } catch (e) {
    if (!(e instanceof Error) || !e.message.includes('not a display manifest')) throw e
    const o = decodeOutputs(input)
    return (o.kind === 'studio' ? outputsAsDisplay(o as StudioOutputs) : o.kind === 'assembly' ? assemblyAsDisplay(o as AssemblyOutputs) : o) as TabDisplay
  }
}
