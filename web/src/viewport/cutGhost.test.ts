// @vitest-environment node
import { readFileSync } from 'node:fs'
import { describe, expect, it } from 'vitest'
import type { Mesh, ShaderMaterial } from 'three'
import { decodeOutputs, isStudio } from '../wire'
import type { Part, PartMesh, StudioOutputs } from '../wire'
import { STANDARD_VIEWS, ViewCamera } from './camera'
import { PickIndex, rayPoint, viewRay } from './pick'
import { buildScene, REMOVED_ALPHA, REMOVED_RGB, replacedParts } from './scene'
import { sceneDraw } from '../theme/tokens'

// FS-78: a preview that takes material away (Extrude Remove, Hole ...) is drawn as the desktop draws a cut (#57): the
// base parts it replaces see-through and still picked, its result solid, and the material it takes away as a red ghost.

const bytes = readFileSync(new URL('../../fixtures/bracket.outputs.fsw', import.meta.url))
function bracket(): StudioOutputs {
  const out = decodeOutputs(bytes.buffer.slice(bytes.byteOffset, bytes.byteOffset + bytes.byteLength) as ArrayBuffer)
  if (!isStudio(out)) throw new Error('fixture is not a studio')
  return out
}

function shifted(mesh: PartMesh, dx: number): PartMesh {
  return { ...mesh, positions: Float32Array.from(mesh.positions, (v, i) => (i % 3 === 0 ? v + dx : v)) }
}

/** A cut's preview: the bracket's first part with another BREP, and `removed` its mesh moved `dx` along x. */
function cutPreview(base: StudioOutputs, dx = 0): StudioOutputs {
  const part = base.parts[0]!
  const after: Part = { ...part, hash: `${part.hash}-cut` }
  return { ...base, parts: [after, ...base.parts.slice(1)], removed: shifted(part.mesh as PartMesh, dx) }
}

function centroid(view: ViewCamera, mesh: PartMesh): { x: number; y: number } {
  const c = [0, 0, 0]
  for (let k = 0; k < 3; k++) for (let a = 0; a < 3; a++) c[a]! += mesh.positions[3 * mesh.indices[k]! + a]! / 3
  return view.project([c[0]!, c[1]!, c[2]!])
}

it('a committed model, and a preview that removes nothing, carry no removed material', () => {
  const base = bracket()
  expect(base.removed).toBeNull()
  const built = buildScene(base, { ghost: { ...base, parts: base.parts.map((p) => ({ ...p, hash: `${p.hash}-x` })) } })
  expect(built.stats.cutParts).toBe(0)
  expect(built.stats.removedTriangles).toBe(0)
  expect(built.root.getObjectByName('removed-ghost')).toBeUndefined()
  built.dispose()
})

it('the parts a cut replaces are the base parts it changes or takes away', () => {
  const base = bracket()
  const id = base.parts[0]!.id
  expect([...replacedParts(cutPreview(base), base)]).toEqual([id])
  expect([...replacedParts({ ...base, parts: base.parts.slice(1) }, base)]).toEqual([id])
  expect(replacedParts(base, base).size).toBe(0)
})

describe.each([
  [1024, 768],
  [1366, 1024],
])('a cut previewed at %i x %i', (w, h) => {
  it('draws the replaced part see-through and picked, the result solid, and the removed material red and never picked', () => {
    const base = bracket()
    const preview = cutPreview(base, -70)
    const built = buildScene(base, { ghost: preview })
    expect(built.stats.cutParts).toBe(1)
    expect(built.stats.ghostParts).toBe(1)
    const removed = preview.removed as PartMesh
    expect(built.stats.removedTriangles).toBe(removed.indices.length / 3)

    const red = built.root.getObjectByName('removed-ghost') as Mesh
    const rm = red.material as ShaderMaterial
    expect(rm.transparent).toBe(true)
    expect(rm.uniforms['alpha']!.value).toBe(REMOVED_ALPHA)
    const rc = rm.uniforms['baseColor']!.value as { x: number; y: number; z: number }
    expect(rc.x).toBeGreaterThan(rc.y)
    expect(rc.x).toBeGreaterThan(rc.z)
    expect(REMOVED_RGB).toEqual([0.85, 0.15, 0.12])

    const id = base.parts[0]!.id
    const faded = built.root.getObjectByName(`part:${id}`) as Mesh
    const fm = (Array.isArray(faded.material) ? faded.material : [faded.material]) as ShaderMaterial[]
    expect(fm.every((m) => m.uniforms['alpha']!.value === sceneDraw.contextAlpha)).toBe(true)
    const result = built.root.getObjectByName(`ghost:${id}`) as Mesh
    expect((result.material as ShaderMaterial).uniforms['alpha']!.value).toBe(1)

    const view = new ViewCamera()
    view.resize(w, h)
    view.setBack(STANDARD_VIEWS.front)
    view.fit(built.fitBounds)
    const index = new PickIndex(base, built)
    // the see-through base part is still what a pick lands on
    const on = centroid(view, base.parts[0]!.mesh as PartMesh)
    const hit = index.pick(view, on.x, on.y, 'mouse', ['face'])
    expect(hit && 'part' in hit ? hit.part : null).toBe(id)
    // the red ghost, moved clear of the model, is never picked and stops no ray
    const off = centroid(view, removed)
    expect(index.pick(view, off.x, off.y, 'mouse', ['face'])).toBeNull()
    expect(rayPoint(built.root, viewRay(view, off.x, off.y))).toBeNull()
    built.dispose()
  })
})
