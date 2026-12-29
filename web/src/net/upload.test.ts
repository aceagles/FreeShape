import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { FakeXhr, installFakeXhr } from '../test/fakeXhr'
import { ApiError } from './api'
import { FakeUploadServer } from '../test/fakeUploadServer'
import { UploadTooLarge, uploadChunked, uploadFile, uploadUrl } from './upload'
import type { ChunkedOptions } from './upload'

beforeEach(() => void installFakeXhr())
afterEach(() => vi.unstubAllGlobals())

const file = (name = 'box.step', bytes = 'ISO-10303-21;') => new File([bytes], name)

describe('uploadFile', () => {
  it('posts the file itself as application/octet-stream with its name in the query', async () => {
    const f = file('my box.step')
    const done = uploadFile(f, { url: '/documents/d/tabs/T1/import', query: { name: f.name, new_tab: '1' } })
    const x = FakeXhr.all[0]!
    expect(x.method).toBe('POST')
    expect(x.url).toBe('/documents/d/tabs/T1/import?name=my+box.step&new_tab=1')
    expect(x.headers['Content-Type']).toBe('application/octet-stream')
    expect(x.body).toBe(f)
    x.reply(200, { tab: { id: 'T1' } })
    await expect(done).resolves.toEqual({ tab: { id: 'T1' } })
  })

  it('reports progress as the body goes out, only when the browser knows the total', async () => {
    const seen: Array<[number, number]> = []
    const done = uploadFile(file(), { url: '/u', onProgress: (a, b) => seen.push([a, b]) })
    const x = FakeXhr.all[0]!
    x.progress(10, 100)
    x.upload.onprogress?.({ lengthComputable: false, loaded: 50, total: 0 })
    x.progress(100, 100)
    expect(seen).toEqual([
      [10, 100],
      [100, 100],
    ])
    x.reply(200, {})
    await done
  })

  it('stops on Cancel: the request is aborted and the promise rejects with an AbortError', async () => {
    const ctl = new AbortController()
    const done = uploadFile(file(), { url: '/u', signal: ctl.signal })
    ctl.abort()
    expect(FakeXhr.all[0]!.aborted).toBe(true)
    await expect(done).rejects.toMatchObject({ name: 'AbortError' })
  })

  it('makes no request when already cancelled', async () => {
    const ctl = new AbortController()
    ctl.abort()
    await expect(uploadFile(file(), { url: '/u', signal: ctl.signal })).rejects.toMatchObject({ name: 'AbortError' })
    expect(FakeXhr.all.length).toBe(0)
  })

  it('refuses a file over the limit without a request, and takes one exactly at it', async () => {
    const big = file('big.step', 'x'.repeat(11))
    await expect(uploadFile(big, { url: '/u', limit: 10 })).rejects.toBeInstanceOf(UploadTooLarge)
    expect(FakeXhr.all.length).toBe(0)
    const done = uploadFile(file('ok.step', 'x'.repeat(10)), { url: '/u', limit: 10 })
    expect(FakeXhr.all.length).toBe(1)
    FakeXhr.all[0]!.reply(200, {})
    await done
  })

  it("rejects with the server's own text on a refusal, and says so when the server did not answer", async () => {
    const a = uploadFile(file(), { url: '/u' })
    FakeXhr.all[0]!.reply(413, { error: 'body over 67108864 bytes' })
    await expect(a).rejects.toMatchObject({ status: 413, message: 'body over 67108864 bytes' })
    await a.catch((e: unknown) => expect(e).toBeInstanceOf(ApiError))
    const b = uploadFile(file(), { url: '/u' })
    FakeXhr.all[1]!.onerror?.()
    await expect(b).rejects.toMatchObject({ status: 0 })
  })

  it('adds the query to a route that has one', () => {
    expect(uploadUrl('/a', {})).toBe('/a')
    expect(uploadUrl('/a?x=1', { name: 'n' })).toBe('/a?x=1&name=n')
  })
})

describe('uploadChunked (fake server)', () => {
  const MB = 2 ** 20
  const blob = (bytes: number, name = 'big.step') => new File([new Uint8Array(bytes)], name)
  const memory = () => {
    const m = new Map<string, string>()
    return { m, getItem: (k: string) => m.get(k) ?? null, setItem: (k: string, v: string) => void m.set(k, v), removeItem: (k: string) => void m.delete(k) }
  }
  const run = (_srv: FakeUploadServer, file: File, extra: Partial<ChunkedOptions> = {}) =>
    uploadChunked(file, { doc: 'd', storage: memory(), retryDelay: () => 1, ...extra })

  it('sends 70 MB as 3 chunks, never more than 3 in flight, none larger than chunk_bytes, and completes', async () => {
    const srv = new FakeUploadServer()
    srv.install()
    const seen: number[] = []
    const got = await run(srv, blob(70 * 10 ** 6), { onProgress: (s) => seen.push(s) })
    expect(got).toBe('blob-u1')
    expect(srv.chunkNumbers().sort()).toEqual([0, 1, 2])
    expect(srv.maxInFlight).toBeLessThanOrEqual(3)
    expect(srv.maxInFlight).toBeGreaterThan(1)
    expect(Math.max(...srv.log.map((r) => r.bytes))).toBeLessThanOrEqual(srv.chunkBytes)
    expect(srv.chunks().map((r) => r.bytes).sort((a, b) => a - b)).toEqual([70 * 10 ** 6 - 2 * 32 * MB, 32 * MB, 32 * MB])
    expect(seen.at(-1)).toBe(70 * 10 ** 6)
    expect(srv.where('POST', /\/complete$/).length).toBe(1)
  })

  it('a failure on chunk 1 is followed by a GET and a resend of chunk 1 only', async () => {
    const srv = new FakeUploadServer()
    srv.install()
    let failed = false
    srv.fail = (r) => (!failed && r.method === 'PUT' && r.url.endsWith('/1') ? ((failed = true), 'network') : undefined)
    await run(srv, blob(70 * 10 ** 6))
    expect(srv.chunkNumbers().filter((n) => n === 1).length).toBe(2)
    expect(srv.chunkNumbers().filter((n) => n !== 1).sort()).toEqual([0, 2])
    const i = srv.log.findIndex((r) => r.url.endsWith('/1') && r.method === 'PUT')
    expect(srv.log.slice(i + 1).find((r) => r.method === 'GET')?.url).toBe('/documents/d/uploads/u1')
    expect(srv.log.slice(i + 1).filter((r) => r.method === 'PUT' && r.url.endsWith('/1')).length).toBe(1)
  })

  it('after a reload the same file (name and size) sends only the missing chunks', async () => {
    const srv = new FakeUploadServer()
    srv.install()
    const store = memory()
    const file = blob(70 * 10 ** 6)
    srv.fail = (r) => (r.method === 'PUT' && r.url.endsWith('/2') ? 400 : undefined)
    await expect(run(srv, file, { storage: store })).rejects.toBeInstanceOf(ApiError)
    expect([...store.m.keys()]).toEqual(['freeshape.upload:d:70000000:big.step'])
    expect([...srv.held.get('u1')!].sort()).toEqual([0, 1])
    srv.fail = () => undefined
    srv.log = []
    const blobKey = await run(srv, blob(70 * 10 ** 6), { storage: store })
    expect(blobKey).toBe('blob-u1')
    expect(srv.chunkNumbers()).toEqual([2])
    expect(srv.where('POST', /\/uploads$/).length).toBe(0)
    expect(store.m.size).toBe(0)
    // another size is another file: it starts its own upload
    srv.log = []
    store.m.set('freeshape.upload:d:70000001:big.step', 'u1')
    await run(srv, blob(70 * 10 ** 6 + 1), { storage: store })
    expect(srv.where('POST', /\/uploads$/).length).toBe(1)
  })

  it('starts again when the remembered upload is gone from the server', async () => {
    const srv = new FakeUploadServer()
    srv.install()
    const store = memory()
    store.m.set('freeshape.upload:d:100:a.step', 'old')
    await run(srv, blob(100, 'a.step'), { storage: store })
    expect(srv.where('POST', /\/uploads$/).length).toBe(1)
    expect(srv.chunkNumbers()).toEqual([0])
  })

  it('Cancel sends DELETE and no further chunk', async () => {
    const srv = new FakeUploadServer()
    srv.chunkMs = 20
    srv.install()
    const ctl = new AbortController()
    const store = memory()
    const done = run(srv, blob(200 * 10 ** 6), { signal: ctl.signal, storage: store, parallel: 3 })
    await vi.waitFor(() => expect(srv.inFlight).toBe(3))
    ctl.abort()
    await expect(done).rejects.toMatchObject({ name: 'AbortError' })
    const sentBefore = srv.chunks().length
    await new Promise((r) => setTimeout(r, 60))
    expect(srv.chunks().length).toBe(sentBefore)
    expect(srv.where('DELETE', /\/uploads\/u1$/).length).toBe(1)
    expect(srv.where('POST', /\/complete$/).length).toBe(0)
    expect(store.m.size).toBe(0)
  })

  it('gives up on a refusal without resending, and keeps the upload for a resume', async () => {
    const srv = new FakeUploadServer()
    srv.install()
    srv.fail = (r) => (r.method === 'POST' && /\/uploads$/.test(r.url) ? 413 : undefined)
    await expect(run(srv, blob(10))).rejects.toMatchObject({ status: 413 })
    expect(srv.chunks().length).toBe(0)
  })
})
