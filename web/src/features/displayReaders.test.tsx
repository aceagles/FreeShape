import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { cleanup, render, renderHook, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { useStudioParts } from '../assembly/PartPicker'
import { featureCandidates } from '../dialog/featureField'
import { itemLabel } from '../dialog/selectionFields'
import { useDrawingOutputs } from '../drawing/useDrawingOutputs'
import { makeStore } from '../test/fakes'
import { useVariablesOutputs } from '../variables/useVariables'
import { decodeDisplay } from '../wire'
import type { StudioDisplay } from '../wire'

// Card I2.6: the part picker, Drawing, Variable Studio and the feature dialog read GET .../display, never .../outputs.
// The fake server below answers only that route; any other request is a 404 and fails the test.
vi.unmock('../net/api')
vi.unmock('../wire/display')
vi.unmock('../wire/mesh')

const DISPLAY = new Uint8Array(readFileSync(resolve(process.cwd(), 'src/wire/fixtures/studio.display.fsw')))
const manifest = (): StudioDisplay => decodeDisplay(DISPLAY) as StudioDisplay

let urls: string[] = []
beforeEach(() => {
  urls = []
  vi.stubGlobal('fetch', async (url: string) => {
    urls.push(url)
    return url.endsWith('/display') ? new Response(DISPLAY.slice(), { status: 200, headers: { ETag: '"v1"' } }) : new Response('', { status: 404 })
  })
})
afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
})

it('the part picker lists a Part Studio from its manifest and asks for no outputs and no meshes', async () => {
  const { store } = makeStore()
  const { result } = renderHook(() => useStudioParts(store, 'doc-1', [{ id: 'T1', kind: 'studio', name: 'Bolts' }]))
  await waitFor(() => expect(result.current[0]!.parts).not.toBeNull())
  expect(result.current[0]!.parts!.map((p) => p.name)).toEqual(manifest().parts.map((p) => p.name))
  expect(urls).toEqual(['/documents/doc-1/tabs/T1/display'])
})

it('Drawing and Variable Studio ask the display route, and a Part Studio reply is neither of their tabs', async () => {
  const { store, sock } = makeStore()
  store.watch('doc-1')
  sock.say({ type: 'hello', client: 'abcdefgh', document: { id: 'doc-1', name: 'D' }, tabs: [], read_only: false, holder: null })
  const drawing = renderHook(() => useDrawingOutputs(store, 'T1', true))
  const variables = renderHook(() => useVariablesOutputs(store, 'T1', true))
  await waitFor(() => expect(urls.length).toBeGreaterThanOrEqual(2))
  expect(new Set(urls)).toEqual(new Set(['/documents/doc-1/tabs/T1/display']))
  expect(drawing.result.current).toBeNull()
  expect(variables.result.current).toBeNull()
})

it('the dialog helpers read candidates and names from a manifest', () => {
  const m = manifest()
  expect(Array.isArray(featureCandidates(m, null))).toBe(true)
  expect(typeof itemLabel({ ok: true, kind: 'part', ref: {}, name: null }, m)).toBe('string')
  render(<span data-testid="x">{m.parts.length}</span>)
  expect(screen.getByTestId('x').textContent).toBe(String(m.parts.length))
})
