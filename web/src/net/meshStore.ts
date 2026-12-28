import { decodeMesh } from '../wire/mesh'
import type { DisplayPart, PartMesh } from '../wire/types'
import { fetchMeshBytes } from './api'

/** Parts whose mesh is held, out of the parts the load was given. */
export interface MeshProgress {
  loaded: number
  total: number
}

export interface MeshStoreOptions {
  onMesh?: (key: string) => void
  onProgress?: (p: MeshProgress) => void
  /** A key that failed all its attempts. The other keys carry on. */
  onFail?: (key: string, error: unknown) => void
  /** Requests in flight at once. */
  concurrency?: number
  /** Delays before the first and second retry, in ms. */
  backoffMs?: readonly number[]
  fetchBytes?: (doc: string, key: string, signal: AbortSignal) => Promise<ArrayBuffer>
  decode?: (bytes: ArrayBuffer, key: string) => PartMesh
}

const isAbort = (e: unknown): boolean => e instanceof DOMException && e.name === 'AbortError'

/**
 * Decoded meshes by key for the life of the page. `load` fetches each distinct key of the parts once, the mesh
 * with the most triangles first, a few at a time, and keeps what it gets. A key already held is not fetched again;
 * the browser's HTTP cache covers repeat visits (the requests are plain GETs).
 */
export class MeshStore {
  private readonly meshes = new Map<string, PartMesh>()
  private readonly failed = new Map<string, unknown>()
  private ctl = new AbortController()
  private readonly o: Required<Pick<MeshStoreOptions, 'concurrency' | 'backoffMs' | 'fetchBytes' | 'decode'>> & MeshStoreOptions

  constructor(options: MeshStoreOptions = {}) {
    this.o = {
      concurrency: 6,
      backoffMs: [250, 1000],
      fetchBytes: fetchMeshBytes,
      decode: decodeMesh,
      ...options,
    }
  }

  get(key: string): PartMesh | undefined {
    return this.meshes.get(key)
  }

  has(key: string): boolean {
    return this.meshes.has(key)
  }

  /** Keys that failed their last load, with the error. */
  get failures(): ReadonlyMap<string, unknown> {
    return this.failed
  }

  /** Cancel the requests in flight and start no more. A later `load` starts afresh. */
  abort(): void {
    this.ctl.abort()
    this.ctl = new AbortController()
  }

  /** Resolves when every key is held, failed or the load was aborted. */
  async load(doc: string, parts: readonly DisplayPart[]): Promise<void> {
    const signal = this.ctl.signal
    const tris = new Map<string, number>()
    const partsOf = new Map<string, number>()
    for (const p of parts) {
      tris.set(p.mesh, Math.max(tris.get(p.mesh) ?? 0, p.tris))
      partsOf.set(p.mesh, (partsOf.get(p.mesh) ?? 0) + 1)
    }
    let loaded = 0
    for (const [key, n] of partsOf) if (this.meshes.has(key)) loaded += n
    const total = parts.length
    const report = (): void => this.o.onProgress?.({ loaded, total })
    report()

    const queue = [...partsOf.keys()].filter((k) => !this.meshes.has(k)).sort((a, b) => (tris.get(b) ?? 0) - (tris.get(a) ?? 0))
    const worker = async (): Promise<void> => {
      while (!signal.aborted) {
        const key = queue.shift()
        if (key === undefined) return
        this.failed.delete(key)
        try {
          const mesh = await this.fetchWithRetry(doc, key, signal)
          if (signal.aborted) return
          this.meshes.set(key, mesh)
          loaded += partsOf.get(key) ?? 0
          this.o.onMesh?.(key)
          report()
        } catch (e) {
          if (signal.aborted || isAbort(e)) return
          this.failed.set(key, e)
          this.o.onFail?.(key, e)
        }
      }
    }
    await Promise.all(Array.from({ length: Math.min(this.o.concurrency, queue.length) }, worker))
  }

  private async fetchWithRetry(doc: string, key: string, signal: AbortSignal): Promise<PartMesh> {
    for (let attempt = 0; ; attempt++) {
      try {
        return this.o.decode(await this.o.fetchBytes(doc, key, signal), key)
      } catch (e) {
        const wait = this.o.backoffMs[attempt]
        if (signal.aborted || isAbort(e) || wait === undefined) throw e
        await new Promise<void>((resolve) => {
          const t = setTimeout(resolve, wait)
          signal.addEventListener('abort', () => { clearTimeout(t); resolve() }, { once: true })
        })
        if (signal.aborted) throw e
      }
    }
  }
}
