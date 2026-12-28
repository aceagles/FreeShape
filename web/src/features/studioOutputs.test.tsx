import { act, cleanup, renderHook, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { fixture } from '../test/fixtures'
import { makeStore, stubFetch } from '../test/fakes'
import { noteDrawn, resetLoadTimings, useStudioOutputs } from './studioOutputs'

beforeEach(() => {
  delete window.__fsLoadTimings
})
afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
})

it('reports parts equal to the number of parts drawn', async () => {
  const bracket = fixture('bracket')
  stubFetch((c) => (c.url.endsWith('/outputs') ? { bytes: bracket.bytes } : undefined))
  const { store, sock } = makeStore()
  store.watch('d')
  sock.say({ type: 'hello', client: 'abcdefgh', document: { id: 'd', name: 'B' }, tabs: [], read_only: false, holder: null })
  const { result } = renderHook(() => useStudioOutputs(store, 'T1'))
  expect(window.__fsLoadTimings).toEqual({ firstPart: null, lastPart: null, parts: 0 })
  await waitFor(() => expect(result.current.outputs).not.toBeNull())
  const t = window.__fsLoadTimings!
  expect(t.parts).toBe(bracket.outputs.parts.length)
  expect(t.parts).toBeGreaterThan(0)
  expect(t.firstPart).not.toBeNull()
  expect(t.lastPart).toBeGreaterThanOrEqual(t.firstPart!)
})

it('keeps the first time and moves the last as parts are drawn in steps', () => {
  resetLoadTimings()
  noteDrawn(3)
  const first = window.__fsLoadTimings!.firstPart
  act(() => noteDrawn(10))
  expect(window.__fsLoadTimings!.parts).toBe(10)
  expect(window.__fsLoadTimings!.firstPart).toBe(first)
  noteDrawn(0)
  expect(window.__fsLoadTimings!.parts).toBe(10)
})
