// @vitest-environment node
import { afterEach, describe, expect, it, vi } from 'vitest'
import { MeshStore } from './meshStore'
import type { MeshProgress } from './meshStore'
import type { DisplayPart, PartMesh } from '../wire/types'

afterEach(() => vi.useRealTimers())

const part = (mesh: string, tris: number): DisplayPart => ({ mesh, tris }) as DisplayPart
// 12 keys k0..k11 with tris 100..1200 shuffled, each used by two parts.
const parts = (): DisplayPart[] => {
  const order = [5, 0, 11, 3, 8, 1, 10, 2, 7, 4, 9, 6]
  return order.flatMap((i) => [part(`k${i}`, (i + 1) * 100), part(`k${i}`, (i + 1) * 100)])
}

function rig(opts: { fail?: (key: string, n: number) => boolean } = {}) {
  const requested: string[] = []
  const attempts = new Map<string, number>()
  let inFlight = 0
  let peak = 0
  const pending: Array<() => void> = []
  const fetchBytes = (_d: string, key: string, signal: AbortSignal): Promise<ArrayBuffer> => {
    requested.push(key)
    const n = (attempts.get(key) ?? 0) + 1
    attempts.set(key, n)
    inFlight++
    peak = Math.max(peak, inFlight)
    return new Promise((resolve, reject) => {
      const done = (): void => {
        inFlight--
        if (opts.fail?.(key, n)) reject(new Error('boom'))
        else resolve(new ArrayBuffer(0))
      }
      signal.addEventListener('abort', () => { inFlight--; reject(new DOMException('x', 'AbortError')) }, { once: true })
      pending.push(done)
    })
  }
  const decode = (_b: ArrayBuffer, key: string): PartMesh => ({ key }) as unknown as PartMesh
  const progress: MeshProgress[] = []
  const meshed: string[] = []
  const failed: string[] = []
  const store = new MeshStore({
    fetchBytes, decode, backoffMs: [10, 20],
    onProgress: (p) => progress.push(p), onMesh: (k) => meshed.push(k), onFail: (k) => failed.push(k),
  })
  return { store, requested, attempts, progress, meshed, failed, peak: () => peak, pending }
}

/** Settle every request as it appears, until the load is done. */
async function drain(r: ReturnType<typeof rig>, p: Promise<void>): Promise<void> {
  let done = false
  void p.then(() => { done = true })
  while (!done) {
    await vi.advanceTimersByTimeAsync(50)
    while (r.pending.length) r.pending.shift()!()
    await vi.advanceTimersByTimeAsync(0)
  }
}

describe('MeshStore', () => {
  it('requests 12 keys by descending tris, at most 6 at once; a second load makes 0 requests', async () => {
    vi.useFakeTimers()
    const r = rig()
    const p = r.store.load('d', parts())
    await vi.advanceTimersByTimeAsync(0)
    expect(r.requested).toEqual(['k11', 'k10', 'k9', 'k8', 'k7', 'k6'])
    await drain(r, p)
    expect(r.requested).toEqual(Array.from({ length: 12 }, (_, i) => `k${11 - i}`))
    expect(r.peak()).toBe(6)
    expect(r.progress.at(-1)).toEqual({ loaded: 24, total: 24 })
    const before = r.requested.length
    await r.store.load('d', parts())
    expect(r.requested.length).toBe(before)
    expect(r.progress.at(-1)).toEqual({ loaded: 24, total: 24 })
  })

  it('abort cancels those in flight and starts no more', async () => {
    vi.useFakeTimers()
    const r = rig()
    const p = r.store.load('d', parts())
    await vi.advanceTimersByTimeAsync(0)
    r.store.abort()
    await p
    expect(r.requested).toHaveLength(6)
    expect(r.meshed).toEqual([])
    expect(r.failed).toEqual([])
  })

  it('a key failing three times is reported once; the other 11 load; progress counts arrived parts', async () => {
    vi.useFakeTimers()
    const r = rig({ fail: (k) => k === 'k3' })
    await drain(r, r.store.load('d', parts()))
    expect(r.attempts.get('k3')).toBe(3)
    expect(r.failed).toEqual(['k3'])
    expect(r.meshed).toHaveLength(11)
    expect(r.store.has('k3')).toBe(false)
    expect(r.progress.at(-1)).toEqual({ loaded: 22, total: 24 })
  })

  it('a key that fails once then succeeds is not reported', async () => {
    vi.useFakeTimers()
    const r = rig({ fail: (k, n) => k === 'k3' && n === 1 })
    await drain(r, r.store.load('d', parts()))
    expect(r.attempts.get('k3')).toBe(2)
    expect(r.failed).toEqual([])
    expect(r.meshed).toHaveLength(12)
    expect(r.progress.at(-1)).toEqual({ loaded: 24, total: 24 })
  })
})
