import type { ConnectionStore } from './connection'

/**
 * The client build a page belongs to: the files under /assets/ that its index.html names (the entry script and the
 * stylesheet, whose names carry a content hash), sorted and joined. Null when it names none: the Vite dev server, a
 * test page, or anything that is not the built client's index.html (a login page, an error page).
 */
export function buildOf(doc: Document): string | null {
  const files: string[] = []
  doc.querySelectorAll('script[src], link[rel="stylesheet"][href]').forEach((el) => {
    const file = el.getAttribute('src') ?? el.getAttribute('href') ?? ''
    if (file.startsWith('/assets/')) files.push(file)
  })
  return files.length > 0 ? files.sort().join(' ') : null
}

/** The build the server hands a tab that loads now: `/` again (the server sends it no-store). Null when it cannot be told. */
export async function fetchServedBuild(fetcher: typeof fetch = fetch): Promise<string | null> {
  try {
    const res = await fetcher('/', { cache: 'no-store' })
    if (!res.ok) return null
    return buildOf(new DOMParser().parseFromString(await res.text(), 'text/html'))
  } catch {
    return null
  }
}

export interface BuildState {
  /** The server serves a different client build from the one this page runs. */
  stale: boolean
  /** The user put the prompt off; the next check that still finds a different build brings it back. */
  dismissed: boolean
}

/**
 * Finds out whether this page runs an older client than the server now serves, so the shell can offer a reload
 * (UpdateBanner). It never reloads. `own` is this page's build (`buildOf(document)`, taken when the page starts);
 * with no build (null) `check` does nothing. A check that cannot tell (the server is down, the answer is not the
 * client's page) changes nothing.
 */
export class BuildCheck {
  private state: BuildState = { stale: false, dismissed: false }
  private listeners = new Set<() => void>()
  private running: Promise<void> | null = null

  constructor(
    private readonly own: string | null,
    private readonly served: () => Promise<string | null> = fetchServedBuild,
  ) {}

  readonly subscribe = (listener: () => void): (() => void) => {
    this.listeners.add(listener)
    return () => this.listeners.delete(listener)
  }

  readonly getState = (): BuildState => this.state

  /** Compare with the server once; calls made while one check is under way share it. */
  check(): Promise<void> {
    if (this.own === null) return Promise.resolve()
    this.running ??= this.served()
      .then(
        (served) => {
          if (served !== null) this.set({ stale: served !== this.own, dismissed: false })
        },
        () => {},
      )
      .finally(() => {
        this.running = null
      })
    return this.running
  }

  /** Hide the prompt until the next check. */
  dismiss(): void {
    if (this.state.stale) this.set({ stale: true, dismissed: true })
  }

  /**
   * Check when the server may have been restarted: on every hello after the first (a restart always drops the socket,
   * and the first hello belongs to the page load that fetched this build) and when the page comes back into view (a
   * tab or the installed app left in the background). No timer. Returns the function that stops it.
   */
  follow(store: Pick<ConnectionStore, 'onHello'>, doc: Document = document): () => void {
    let greeted = false
    const offHello = store.onHello(() => {
      if (greeted) void this.check()
      greeted = true
    })
    const onVisible = () => {
      if (doc.visibilityState !== 'hidden') void this.check()
    }
    doc.addEventListener('visibilitychange', onVisible)
    return () => {
      offHello()
      doc.removeEventListener('visibilitychange', onVisible)
    }
  }

  private set(next: BuildState): void {
    if (next.stale === this.state.stale && next.dismissed === this.state.dismissed) return
    this.state = next
    this.listeners.forEach((l) => l())
  }
}
