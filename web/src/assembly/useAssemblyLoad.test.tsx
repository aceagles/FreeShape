import { cleanup, render, waitFor } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import { PartsLoading } from '../features/PartsLoading'
import { makeStore } from '../test/fakes'
import type { AssemblyDisplay, DisplayPart, InstanceEntry, PartMesh } from '../wire'
import { buildAssemblyScene } from './scene'
import { assemblyWithMeshes, useAssembly } from './useAssembly'
import type { AssemblyState } from './useAssembly'

// The manifest and the mesh requests are the test's own; the mesh bytes are empty and decodeMesh is replaced by a lookup
// of the mesh held under the key.
const meshes = vi.hoisted(() => new Map<string, unknown>())
vi.mock('../wire/mesh', async (importOriginal) => {
  const real = await importOriginal<typeof import('../wire/mesh')>()
  return { ...real, decodeMesh: (bytes: ArrayBuffer | ArrayBufferView, key: string) => meshes.get(key) ?? real.decodeMesh(bytes, key) }
})
const IDENTITY = [[1, 0, 0, 0], [0, 1, 0, 0], [0, 0, 1, 0], [0, 0, 0, 1]]

/** A one-triangle mesh `size` wide. */
function triangle(size: number): PartMesh {
  return {
    positions: new Float32Array([0, 0, 0, size, 0, 0, 0, size, 0]),
    normals: new Float32Array([0, 0, 1, 0, 0, 1, 0, 0, 1]),
    indices: new Uint32Array([0, 1, 2]),
    triangleFace: new Int32Array([0]),
    faceRanges: [],
    edges: [],
    vertices: new Float32Array(0),
  }
}

const HASHES = ['pa', 'pb', 'pc']

function display(copies: number, revision = 1): AssemblyDisplay {
  const parts: Record<string, DisplayPart> = {}
  HASHES.forEach((h, i) => {
    meshes.set(`k-${h}`, triangle(i + 1))
    parts[h] = { id: h, name: h, color: [0.5, 0.5, 0.5], hidden: false, hash: h, names: { faces: [], edges: [], vertices: [] } as never, faceColors: null, loc: null, mesh: `k-${h}`, tris: 100 * (i + 1), bbox: [[0, 0, 0], [i + 1, i + 1, 0]], group: h, errors: {}, consumes: [] } as unknown as DisplayPart
  })
  const instances: InstanceEntry[] = Array.from({ length: copies }, (_, n) => ({
    id: `I${n}`,
    name: `I${n}`,
    part: HASHES[n % 3]!,
    T: IDENTITY.map((r, k) => (k === 0 ? [r[0]!, r[1]!, r[2]!, 10 * n] : [...r])),
    hidden: false,
    fixed: false,
    color: [0.5, 0.5, 0.5],
    connectors: [],
  })) as unknown as InstanceEntry[]
  return { kind: 'assembly', tab: 'T2', name: 'A', revision, errors: {}, consumes: [], parts, instances, mates: [], relations: [], dof: 0 } as unknown as AssemblyDisplay
}

afterEach(cleanup)

it('30 instances of 3 parts make 3 mesh requests and end with 30 instances drawn', async () => {
  const asked: string[] = []
  const fetchDisplay = vi.fn(async () => ({ display: display(30), etag: '"v1"' }))
  const { store, sock } = makeStore()
  store.watch('d')
  sock.say({ type: 'hello', client: 'abcdefgh', document: { id: 'd', name: 'A' }, tabs: [{ id: 'T2', kind: 'assembly', name: 'A', state: 'ok', error: null, dirty: false, revision: 1 }], read_only: false, holder: null })
  let state: AssemblyState | null = null
  function Probe() {
    state = useAssembly({
      store,
      tab: 'T2',
      tabKind: 'assembly',
      readOnly: false,
      documentName: 'D',
      onError: () => {},
      load: {
        fetchDisplay,
        meshes: {
          fetchBytes: async (_doc, key) => {
            asked.push(key)
            return new ArrayBuffer(0)
          },
        },
      },
    })
    return <PartsLoading feed={state.meshes} />
  }
  render(<Probe />)
  await waitFor(() => expect(state!.outputs).not.toBeNull())
  // the manifest is on screen before any mesh; the instances draw as meshes arrive
  await waitFor(() => expect(buildAssemblyScene(state!.outputs!).stats.drawn).toBe(30))
  expect(asked.slice().sort()).toEqual(['k-pa', 'k-pb', 'k-pc'])
  expect(fetchDisplay).toHaveBeenCalledTimes(1)
  expect(buildAssemblyScene(state!.outputs!).stats.geometries).toBe(3)
})

it('draws an instance only once its part has a mesh, placing the mesh by its loc and then the instance by T', () => {
  const d = display(3)
  const moved: AssemblyDisplay = { ...d, parts: { ...d.parts, pa: { ...d.parts['pa']!, loc: [1, 0, 0, 5, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1] } } }
  const none = assemblyWithMeshes(moved, () => undefined)
  expect(buildAssemblyScene(none).stats.drawn).toBe(0)
  const out = assemblyWithMeshes(moved, (k) => meshes.get(k) as PartMesh | undefined)
  expect(buildAssemblyScene(out).stats.drawn).toBe(3)
  expect(Array.from(out.parts['pa']!.mesh!.positions.slice(0, 3))).toEqual([5, 0, 0])
  expect(Array.from(out.parts['pb']!.mesh!.positions.slice(0, 3))).toEqual([0, 0, 0])
})

it('keeps an instance drawn with its old part until the new part mesh arrives, then draws the new one', async () => {
  const one = (part: string, revision: number): AssemblyDisplay => {
    const d = display(1, revision)
    return { ...d, instances: [{ ...d.instances[0]!, id: 'I1', part }] } as AssemblyDisplay
  }
  const fetchDisplay = vi.fn(async (...args: [string, string, string | null]) => (void args, { display: one('pa', 1), etag: '"v1"' }))
  let release: (() => void) | null = null
  const held = new Promise<void>((r) => (release = r))
  const { store, sock } = makeStore()
  store.watch('d')
  sock.say({ type: 'hello', client: 'abcdefgh', document: { id: 'd', name: 'A' }, tabs: [{ id: 'T2', kind: 'assembly', name: 'A', state: 'ok', error: null, dirty: false, revision: 1 }], read_only: false, holder: null })
  let state: AssemblyState | null = null
  function Probe() {
    state = useAssembly({
      store,
      tab: 'T2',
      tabKind: 'assembly',
      readOnly: false,
      documentName: 'D',
      onError: () => {},
      load: {
        fetchDisplay,
        meshes: {
          // part B's mesh request stays open until released
          fetchBytes: async (_doc, key) => {
            if (key === 'k-pb') await held
            return new ArrayBuffer(0)
          },
        },
      },
    })
    return <PartsLoading feed={state.meshes} />
  }
  render(<Probe />)
  const width = () => {
    const out = state?.outputs
    if (!out) return null
    const scene = buildAssemblyScene(out)
    if (!scene.stats.drawnIds.includes('I1')) return null
    const part = out.parts[out.instances.find((i) => i.id === 'I1')!.part!]!
    return part.mesh!.positions[3]
  }
  await waitFor(() => expect(width()).toBe(1))
  // manifest 2 moves I1 to part B, whose mesh is still on its way
  fetchDisplay.mockImplementation(async () => ({ display: one('pb', 2), etag: '"v2"' }))
  sock.say({ type: 'changed', revisions: { T2: 2 } })
  await waitFor(() => expect(state!.outputs!.revision).toBe(2))
  await new Promise((r) => setTimeout(r, 120))
  expect(state!.outputs!.parts['pb']!.mesh).toBeNull()
  expect(width()).toBe(1)
  release!()
  await waitFor(() => expect(width()).toBe(2))
})

it('after a server restart the Assembly asks again for the meshes that failed when the reconnect\'s refetch is a 304', async () => {
  let served = false
  const asked: string[] = []
  // the first answer is the manifest; the reconnect's, sent with its ETag, is a 304 (null)
  const fetchDisplay = vi.fn(async (_doc: string, _tab: string, etag: string | null) => (etag === '"v1"' ? null : { display: display(30), etag: '"v1"' }))
  const { store, sock } = makeStore()
  store.watch('d')
  sock.say({ type: 'hello', client: 'abcdefgh', document: { id: 'd', name: 'A' }, tabs: [{ id: 'T2', kind: 'assembly', name: 'A', state: 'ok', error: null, dirty: false, revision: 1 }], read_only: false, holder: null })
  let state: AssemblyState | null = null
  function Probe() {
    state = useAssembly({
      store,
      tab: 'T2',
      tabKind: 'assembly',
      readOnly: false,
      documentName: 'D',
      onError: () => {},
      load: {
        fetchDisplay,
        meshes: {
          backoffMs: [],
          fetchBytes: async (_doc, key) => {
            asked.push(key)
            if (!served) throw Object.assign(new Error('not found'), { status: 404 })
            return new ArrayBuffer(0)
          },
        },
      },
    })
    return <PartsLoading feed={state.meshes} />
  }
  render(<Probe />)
  await waitFor(() => expect(['k-pa', 'k-pb', 'k-pc'].every((k) => state!.meshes.failed(k))).toBe(true))
  expect(buildAssemblyScene(state!.outputs!).stats.drawn).toBe(0)
  served = true
  store.reload()
  await waitFor(() => expect(fetchDisplay).toHaveBeenCalledTimes(2))
  expect(fetchDisplay.mock.calls[1]![2]).toBe('"v1"')
  await waitFor(() => expect(buildAssemblyScene(state!.outputs!).stats.drawn).toBe(30))
  expect(asked).toHaveLength(6)
})
