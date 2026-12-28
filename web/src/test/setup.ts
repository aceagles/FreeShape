/**
 * Loaded before every unit test file (vite.config.ts `test.setupFiles`), card F44.
 *
 * Testing Library waits 1000 ms by default in `waitFor` and `findBy*`. On a loaded CI runner or a busy dev box a render
 * that takes 100 ms alone has taken over a second, and a test failed with nothing wrong in the code (desktopDialog and
 * deviceUpload each cost a CI gate that way). A longer limit costs nothing when the awaited thing arrives: the wait ends
 * as soon as it does. It only makes a genuinely missing element take 5 s to fail instead of 1 s.
 */
import { configure } from '@testing-library/react'
import { vi } from 'vitest'

configure({ asyncUtilTimeout: 5000 })

// Card I2.4: the Part Studio loads from the display manifest and its mesh blocks; the shell's unit tests answer the
// recorded full outputs. See displayShim.ts. A test file that wants the real requests calls vi.unmock on these modules.
vi.mock('../net/api', async (importOriginal) => {
  const real = await importOriginal<typeof import('../net/api')>()
  return {
    ...real,
    fetchDisplayBytes: async (doc: string, tab: string, _etag: string | null, signal?: AbortSignal) => ({ bytes: await real.fetchOutputsBytes(doc, tab, signal), etag: null }),
    fetchMeshBytes: async () => new ArrayBuffer(0),
  }
})
vi.mock('../wire/display', async (importOriginal) => {
  const real = await importOriginal<typeof import('../wire/display')>()
  const { shimDecodeDisplay } = await import('./displayShim')
  return { ...real, decodeDisplay: (input: Parameters<typeof real.decodeDisplay>[0]) => shimDecodeDisplay(real.decodeDisplay, input) }
})
vi.mock('../wire/mesh', async (importOriginal) => {
  const real = await importOriginal<typeof import('../wire/mesh')>()
  const { shimMeshes } = await import('./displayShim')
  return { ...real, decodeMesh: (bytes: ArrayBuffer | ArrayBufferView, key: string) => shimMeshes.get(key) ?? real.decodeMesh(bytes, key) }
})
