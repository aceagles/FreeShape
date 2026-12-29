import { vi } from 'vitest'
import type { Call } from './fakes'

export interface UploadRequest {
  method: string
  url: string
  /** Bytes in the body: a chunk's length, or the JSON's. */
  bytes: number
  body: unknown
}

type Reply = { status?: number; json?: unknown }

/**
 * A stand-in for the server's upload, tab and import-job routes (freeshape/uploads.py, I4.1; I4.3). Chunks go by XMLHttpRequest
 * and the rest by fetch, as the app sends them; `log` holds every request in order, and `fail` can refuse one (a status, or
 * 'network' for no answer at all).
 */
export class FakeUploadServer {
  chunkBytes: number
  log: UploadRequest[] = []
  /** upload id -> chunk numbers held. */
  held = new Map<string, Set<number>>()
  sizes = new Map<string, number>()
  jobs: Array<{ tab: string; blob: string; name: string }> = []
  tabsAdded: string[] = []
  inFlight = 0
  maxInFlight = 0
  /** Decides before the server does: return a status or 'network' to fail this request. */
  fail: (r: UploadRequest) => number | 'network' | undefined = () => undefined
  /** How long (ms of real time) a chunk takes, so several can be in flight at once. */
  chunkMs = 5
  private next = 1

  constructor(chunkBytes = 32 * 2 ** 20) {
    this.chunkBytes = chunkBytes
  }

  /** Requests to a path pattern, in order. */
  where(method: string, re: RegExp): UploadRequest[] {
    return this.log.filter((r) => r.method === method && re.test(r.url))
  }
  chunks(): UploadRequest[] {
    return this.where('PUT', /\/uploads\/[^/]+\/\d+$/)
  }
  /** Chunk numbers sent, in order. */
  chunkNumbers(): number[] {
    return this.chunks().map((r) => Number(r.url.split('/').at(-1)))
  }

  /** The answer for a request, or undefined when it is not one of this server's routes. */
  answer(method: string, url: string, bytes: number, body: unknown): Reply | undefined {
    const m = /^\/documents\/([^/]+)\/(?:uploads(?:\/([^/]+)(?:\/(complete|\d+))?)?|tabs\/([^/]+)\/import-jobs|tabs)$/.exec(url)
    if (m === null) return undefined
    const req: UploadRequest = { method, url, bytes, body }
    this.log.push(req)
    const refused = this.fail(req)
    if (refused !== undefined) return { status: refused === 'network' ? 0 : refused, json: { error: 'refused' } }
    if (method === 'POST' && body === undefined) return { status: 415, json: { error: 'Content-Type must be application/json' } }   // the server wants a JSON body on every POST
    const [, , up, sub, tab] = m
    if (url.endsWith('/tabs')) {
      this.tabsAdded.push((body as { name: string }).name)
      return { json: { tab: { id: 'T2', kind: 'studio', name: (body as { name: string }).name, state: 'ok', error: null, dirty: false, revision: 1 }, tabs: [] } }
    }
    if (tab !== undefined) {
      const b = body as { blob: string; name: string }
      this.jobs.push({ tab, blob: b.blob, name: b.name })
      return { json: { id: 'J1', document: 'd', tab, name: b.name, blob: b.blob, state: 'queued' } }
    }
    if (up === undefined) {
      const b = body as { name: string; size: number }
      const id = `u${this.next++}`
      this.held.set(id, new Set())
      this.sizes.set(id, b.size)
      return { json: { upload: id, chunk_bytes: this.chunkBytes } }
    }
    const held = this.held.get(up)
    if (held === undefined) return { status: 404, json: { error: 'not found' } }
    if (method === 'DELETE') {
      this.held.delete(up)
      return { json: { upload: up, dropped: true } }
    }
    if (sub === undefined) return { json: { received: [...held].sort((a, b) => a - b), size: this.sizes.get(up), chunk_bytes: this.chunkBytes } }
    if (sub === 'complete') {
      const need = Math.ceil(this.sizes.get(up)! / this.chunkBytes)
      if (held.size < need) return { status: 409, json: { error: 'a chunk is missing' } }
      return { json: { blob: `blob-${up}` } }
    }
    held.add(Number(sub))
    return { json: { upload: up, chunk: Number(sub) } }
  }

  /** For stubFetch: answers the JSON routes. */
  fetchAnswer = (c: Call): Reply | undefined => this.answer(c.method, c.url, JSON.stringify(c.body ?? '').length, c.body)

  /** Puts this server behind fetch (the JSON routes) and XMLHttpRequest (the chunks). `other` answers any other fetch. */
  install(other: (c: Call) => Reply | undefined = () => undefined): void {
    // eslint-disable-next-line @typescript-eslint/no-this-alias
    const self = this
    vi.stubGlobal('fetch', async (url: string, init?: RequestInit) => {
      const body = typeof init?.body === 'string' ? (JSON.parse(init.body) as unknown) : undefined
      const call: Call = { method: init?.method ?? 'GET', url, body, headers: (init?.headers ?? {}) as Record<string, string> }
      const r = self.fetchAnswer(call) ?? other(call)
      if (r === undefined) return new Response('', { status: 404 })
      if (r.status === 0) throw new TypeError('network')
      return new Response(JSON.stringify(r.json ?? {}), { status: r.status ?? 200 })
    })
    this.installXhr()
  }

  /** Puts this server behind XMLHttpRequest only (the chunks); a test that has its own fetch stub uses `fetchAnswer` in it. */
  installXhr(): void {
    // eslint-disable-next-line @typescript-eslint/no-this-alias
    const self = this
    vi.stubGlobal(
      'XMLHttpRequest',
      class {
        method = ''
        url = ''
        headers: Record<string, string> = {}
        status = 0
        responseText = ''
        upload: { onprogress: ((e: { lengthComputable: boolean; loaded: number; total: number }) => void) | null } = { onprogress: null }
        onload: (() => void) | null = null
        onerror: (() => void) | null = null
        onabort: (() => void) | null = null
        private timer: ReturnType<typeof setTimeout> | null = null
        open(method: string, url: string) {
          this.method = method
          this.url = url
        }
        setRequestHeader(k: string, v: string) {
          this.headers[k] = v
        }
        send(body: Blob) {
          self.inFlight++
          self.maxInFlight = Math.max(self.maxInFlight, self.inFlight)
          this.upload.onprogress?.({ lengthComputable: true, loaded: Math.floor(body.size / 2), total: body.size })
          this.timer = setTimeout(() => {
            this.timer = null
            self.inFlight--
            const r = self.answer(this.method, this.url, body.size, undefined) ?? { status: 404, json: {} }
            if (r.status === 0) return this.onerror?.()
            this.upload.onprogress?.({ lengthComputable: true, loaded: body.size, total: body.size })
            this.status = r.status ?? 200
            this.responseText = JSON.stringify(r.json ?? {})
            this.onload?.()
          }, self.chunkMs)
        }
        abort() {
          if (this.timer === null) return
          clearTimeout(this.timer)
          this.timer = null
          self.inFlight--
          this.onabort?.()
        }
      },
    )
  }
}
