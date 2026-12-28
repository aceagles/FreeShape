import { useCallback, useEffect, useRef, useState } from 'react'
import type { ConnectionStore } from '../net/connection'
import { fetchDisplayBytes } from '../net/api'
import { MeshStore } from '../net/meshStore'
import type { MeshProgress, MeshStoreOptions } from '../net/meshStore'
import { useConnection, useRefetchOnRevision } from '../net/react'
import type { MeshSource } from '../viewport/placedParts'
import { decodeDisplay } from '../wire'
import type { DisplayPart, PartMesh, StudioDisplay, TabDisplay } from '../wire'

/**
 * The load timings the benchmark script (scripts/bench_large.py) reads from the page as `window.__fsLoadTimings`.
 * Times are `performance.now()` values (ms since navigation); the script takes its own `performance.now()` at the tap on
 * the Document and subtracts. `firstPart` is when the first part of the tab on screen was drawn, `lastPart` when the
 * last one was, `parts` how many are drawn so far; `firstPart` and `lastPart` are null until a part is drawn. The values
 * reset when the tab (or Document) on screen changes. The loader draws parts in steps as their meshes arrive and calls
 * {@link noteDrawn} with the running count at each step (see {@link PartsFeed}), so firstPart comes before lastPart.
 */
export interface LoadTimings {
  firstPart: number | null
  lastPart: number | null
  parts: number
}

declare global {
  interface Window {
    __fsLoadTimings?: LoadTimings
  }
}

/** Start the timings again, for a tab whose parts are not drawn yet. */
export function resetLoadTimings(): void {
  if (typeof window === 'undefined') return
  window.__fsLoadTimings = { firstPart: null, lastPart: null, parts: 0 }
}

/** Record that `parts` parts are now drawn (the running total, not the number added). */
export function noteDrawn(parts: number): void {
  if (typeof window === 'undefined' || parts <= 0) return
  const now = performance.now()
  const t = window.__fsLoadTimings ?? { firstPart: null, lastPart: null, parts: 0 }
  window.__fsLoadTimings = { firstPart: t.firstPart ?? now, lastPart: now, parts }
}

/** A display manifest as the server sent it, with its ETag (what the next request sends as If-None-Match). */
export interface DisplayReply {
  display: TabDisplay
  etag: string | null
}

/** Fetch and decode a tab's display manifest; null when `etag` still names it (the server answered 304). */
export async function fetchDisplay(document: string, tab: string, etag: string | null, signal?: AbortSignal): Promise<DisplayReply | null> {
  const r = await fetchDisplayBytes(document, tab, etag, signal)
  return r === null ? null : { display: decodeDisplay(r.bytes), etag: r.etag }
}

/** How far the parts of the manifest on screen are: `loaded` of `total` have their mesh; `failed` have a mesh that did not load. */
export interface PartsProgress {
  loaded: number
  total: number
  failed: number
}

const NO_PROGRESS: PartsProgress = { loaded: 0, total: 0, failed: 0 }

/** "412 of 1,223 parts": the quiet count shown while meshes load. */
export function partsCountText(p: Pick<PartsProgress, 'loaded' | 'total'>): string {
  return `${p.loaded.toLocaleString('en-US')} of ${p.total.toLocaleString('en-US')} parts`
}

/**
 * The meshes of the Part Studio on screen (card I2.4): a {@link MeshStore} per Document, fed the parts of each manifest
 * the hook publishes. The viewport reads meshes from it (`get`) and is told when one arrives (`subscribe`); the count
 * line reads `getProgress` (`subscribeProgress`), so a mesh arriving re-renders the line and the view, not the shell.
 * Each new manifest cancels the requests of the last and asks only for the keys not held; the keys that did fail are
 * asked for again by `retry`, by the next manifest that names them, or by a 304 to the manifest held (`retryFailed`).
 *
 * The first mesh of a load is told at once, so the first part is drawn as soon as it can be. After it the listeners are
 * told on a timer (0 ms), once for every mesh, failure and progress step that came before it: the meshes that arrive
 * together (as they do while the page is busy drawing) are added in one pass over the parts, and the count line is
 * drawn once for them (card I2.8). The mesh listeners hear first, so the count is what is drawn.
 */
export class PartsFeed implements MeshSource {
  private store: MeshStore | null = null
  private doc: string | null = null
  private parts: readonly DisplayPart[] = []
  private progress: PartsProgress = NO_PROGRESS
  private readonly meshListeners = new Set<() => void>()
  private readonly progressListeners = new Set<() => void>()
  /** Told since the last flush: a mesh arrived or failed, and the newest progress; the flush timer while one is due. */
  private meshesDue = false
  private progressDue: MeshProgress | null = null
  private flushTimer: ReturnType<typeof setTimeout> | undefined
  /** No mesh of the newest load has been told yet: the first is told at once. */
  private firstMesh = true

  constructor(private readonly options: Pick<MeshStoreOptions, 'fetchBytes' | 'backoffMs' | 'concurrency'> = {}) {}

  get(key: string): PartMesh | undefined {
    return this.store?.get(key)
  }

  failed(key: string): boolean {
    return this.store?.failures.has(key) ?? false
  }

  subscribe(listener: () => void): () => void {
    this.meshListeners.add(listener)
    return () => this.meshListeners.delete(listener)
  }

  readonly subscribeProgress = (listener: () => void): (() => void) => {
    this.progressListeners.add(listener)
    return () => this.progressListeners.delete(listener)
  }

  readonly getProgress = (): PartsProgress => this.progress

  /** Fetch the meshes `parts` name that are not held, for Document `doc`; what an earlier call still had in flight is cancelled. */
  load(doc: string, parts: readonly DisplayPart[]): void {
    if (this.store === null || doc !== this.doc) {
      this.store?.abort()
      this.doc = doc
      this.store = new MeshStore({
        ...this.options,
        onMesh: () => this.due(true, null),
        onProgress: (p) => this.due(false, p),
        onFail: () => this.due(true, this.progressDue ?? this.progress),
      })
    } else this.store.abort()
    this.parts = parts
    this.firstMesh = true
    void this.store.load(doc, parts)
  }

  /** Ask again for the meshes of the manifest on screen that failed. */
  readonly retry = (): void => {
    if (this.doc !== null && this.store !== null) this.load(this.doc, this.parts)
  }

  /**
   * Ask again for the meshes that failed, if any: called when the server answers 304 to the manifest on screen. A page
   * left open across a server restart has its mesh requests fail (the host down, then the keys unknown until the new
   * server builds the tab's display); the reconnect's refetch is a 304, which on its own would leave them failed for
   * good. A key that fails again stays failed until the next manifest or 304.
   */
  retryFailed(): void {
    if ((this.store?.failures.size ?? 0) > 0) this.retry()
  }

  /** Cancel the requests in flight. */
  abort(): void {
    this.store?.abort()
  }

  private due(mesh: boolean, progress: MeshProgress | null): void {
    if (mesh) this.meshesDue = true
    if (progress !== null) this.progressDue = progress
    // the store tells the progress right after each mesh, so the first mesh's count goes with it
    if (this.firstMesh && this.meshesDue && progress !== null) {
      this.firstMesh = false
      clearTimeout(this.flushTimer)
      this.flush()
    } else this.flushTimer ??= setTimeout(this.flush, 0)
  }

  private readonly flush = (): void => {
    this.flushTimer = undefined
    const mesh = this.meshesDue
    const progress = this.progressDue
    this.meshesDue = false
    this.progressDue = null
    if (mesh) this.emit(this.meshListeners)
    if (progress !== null) this.report(progress)
  }

  private report(p: MeshProgress): void {
    const failures = this.store?.failures
    const failed = failures && failures.size > 0 ? this.parts.filter((x) => failures.has(x.mesh)).length : 0
    this.progress = { loaded: p.loaded, total: p.total, failed }
    // the viewport adds a part in the same call that tells it the mesh arrived (onMesh comes before onProgress), so the
    // running count is what is drawn now
    noteDrawn(p.loaded)
    this.emit(this.progressListeners)
  }

  private emit(listeners: ReadonlySet<() => void>): void {
    for (const l of [...listeners]) l()
  }
}

/** What {@link useStudioOutputs} gives. */
export interface StudioLoad {
  /**
   * The display manifest last loaded (features, sketches, planes, and the parts without their meshes), or null before
   * the first. It is published as soon as it arrives, before any mesh: the meshes come through `meshes`.
   */
  outputs: StudioDisplay | null
  /** Why the newest load for the tab on screen failed (the fetch or the decoding), or null when it did not. */
  error: unknown
  /** Ask for the tab's manifest again. */
  retry: () => void
  /** The parts' meshes as they arrive, and how many have (one object for the life of the hook). */
  meshes: PartsFeed
}

/** Stand-ins for the server, for tests (the Part Studio's and the Assembly's loaders both take them). */
export interface PartsLoad {
  fetchDisplay?: typeof fetchDisplay
  meshes?: ConstructorParameters<typeof PartsFeed>[0]
}
export type StudioLoadOptions = PartsLoad

/**
 * The display manifest of the Part Studio `tab` (card I2.4), loaded again whenever the tab's revision rises (or `epoch`
 * does: a reconnect or take-over). The viewport and the feature panel both read this one copy. The manifest is published
 * at once, then its meshes load through `meshes`, largest first; the viewport adds each part as its mesh arrives.
 *
 * A reload sends the ETag of the manifest held as If-None-Match: a 304 changes nothing. A new manifest keeps on screen
 * every part whose mesh is held and asks only for the keys that are not (the viewport removes the parts that are gone).
 * A tab that is not a Part Studio leaves the last manifest in place (see `outputs.tab`: compare it with the tab you mean).
 * A slower, older answer never replaces a newer one.
 *
 * A load that fails is reported in `error`, never dropped: with nothing said, the panel read "Loading the features" for
 * ever over a blank view (FS-78). The next load that succeeds clears it.
 */
export function useStudioOutputs(store: ConnectionStore, tab: string | null, options: StudioLoadOptions = {}): StudioLoad {
  const { document, epoch } = useConnection(store)
  const documentId = document?.id ?? null
  const [outputs, setOutputs] = useState<StudioDisplay | null>(null)
  const [failure, setFailure] = useState<{ document: string; tab: string; error: unknown } | null>(null)
  const [meshes] = useState(() => new PartsFeed(options.meshes))
  const fetcher = useRef(options.fetchDisplay ?? fetchDisplay)
  const latest = useRef(0)
  /** The manifest on screen: its ETag is sent with the next load of the same tab. */
  const held = useRef<{ document: string; tab: string; etag: string | null } | null>(null)
  const load = useCallback(
    (id: string) => {
      if (!documentId) return
      const mine = ++latest.current
      const h = held.current
      const etag = h !== null && h.document === documentId && h.tab === id ? h.etag : null
      fetcher.current(documentId, id, etag).then(
        (r) => {
          if (mine !== latest.current) return
          setFailure(null)
          // null is a 304: the manifest on screen is still the tab's, and its meshes that failed are worth asking for again
          if (r === null) return meshes.retryFailed()
          if (r.display.kind !== 'studio') return
          const display = r.display as StudioDisplay
          held.current = { document: documentId, tab: id, etag: r.etag }
          setOutputs(display)
          meshes.load(documentId, [...display.parts, ...display.context])
        },
        (error: unknown) => {
          if (mine === latest.current) setFailure({ document: documentId, tab: id, error })
        },
      )
    },
    [documentId, meshes],
  )
  useEffect(() => {
    resetLoadTimings()
  }, [tab, documentId])
  useEffect(() => () => meshes.abort(), [meshes, documentId])
  useEffect(() => {
    if (tab) load(tab)
  }, [tab, load, epoch])
  useRefetchOnRevision(store, tab ?? '', () => tab && load(tab))
  const retry = useCallback(() => {
    if (tab) load(tab)
  }, [tab, load])
  const error = failure !== null && failure.tab === tab && failure.document === documentId ? failure.error : null
  return { outputs, error, retry, meshes }
}
