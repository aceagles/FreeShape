import { ApiError, fetchDocumentTabs, openDocument, postEdit } from './api'
import { parsePeople } from '../presence/presence'
import type { Person, Pick } from '../presence/presence'
import type { DocumentReply, EditReply, Holder } from './api'
import { documentMessage, MAIN, setWorkspace, workspaceOf } from './workspace'
import { getClientId } from './clientId'
import { parseImportJob } from './importJobs'
import type { ImportJob } from './importJobs'
import { RttLog, type RttSummary } from './rtt'
import { DRAG_POST_EVERY, DragLatency, type DragSample, type DragSummary } from '../sketch/latency'

/** The kinds of tab `POST /documents/<id>/tabs` makes (`NEW_KINDS` in freeshape/session.py). */
export type NewTabKind = 'studio' | 'assembly' | 'variables' | 'drawing'

/** One entry of the server's tab list (session.tabs() plus the tab's revision, null when unknown). */
export interface TabInfo {
  id: string
  kind: string
  name: string
  /** "ok", "error", "crashed", "failed", or "loading": the server is still opening the tab's model (I3.2). */
  state: string
  error: string | null
  dirty: boolean
  revision: number | null
}

/** The note on a tab whose model the server is still loading, and why its tools are off (I3.2). */
export const LOADING_MODEL = 'Loading the model'

/** Whether `tab` is still loading on the server: a `tabs` push says when it is ready. */
export function isLoading(tab: TabInfo | null | undefined): boolean {
  return tab?.state === 'loading'
}

export interface ConnectionState {
  connected: boolean
  client: string
  document: { id: string; name: string } | null
  tabs: readonly TabInfo[]
  /** tab id -> the newest revision heard of */
  revisions: Readonly<Record<string, number>>
  /** bumps on every round trip, so a panel showing `rtt` re-renders */
  rttCount: number
  /** The server opened the Document for someone else (read-only for this client), and who has the lock. */
  readOnly: boolean
  holder: Holder | null
  /** Bumps when what the tabs show may differ from what was loaded (a reconnect that found changes, a take-over). */
  epoch: number
  /** Why the Document being watched is gone: closed on the server (`idle`: after nobody was connected), or not open there any more. */
  ended: 'closed' | 'idle' | 'not-open' | null
  /** The socket is closed and /health does not answer: the host is down or restarting (I7.5). Cleared once the Document is reopened. */
  reconnecting: boolean
}

const CLAIM_TYPES = new Set(['claimed', 'watching', 'unwatched', 'watch.sketch', 'watch.preview'])
const CLAIM_ERRORS = new Set(['watch', 'unwatch'])

/** True for a message of the claims protocol (freeshape/serve.py, I4.1 to I4.3). */
function isClaimMessage(m: Record<string, unknown>): boolean {
  const t = m.type
  if (typeof t !== 'string') return false
  if (CLAIM_TYPES.has(t) || t.startsWith('claim.')) return true
  return t === 'error' && typeof m.for === 'string' && (CLAIM_ERRORS.has(m.for) || m.for.startsWith('claim.'))
}

/** The part of the browser's WebSocket the store uses; tests pass a fake. */
export interface SocketLike {
  readonly readyState: number
  send(data: string): void
  close(): void
  onopen: ((ev: unknown) => void) | null
  onmessage: ((ev: { data: unknown }) => void) | null
  onclose: ((ev: unknown) => void) | null
  onerror: ((ev: unknown) => void) | null
}

export interface ConnectionOptions {
  url?: string
  clientId?: string
  createSocket?: (url: string) => SocketLike
  /** reconnect delay in ms after the nth failed attempt in a row (0 is the first) */
  backoff?: (attempt: number) => number
  pingMs?: number
  now?: () => number
  visible?: () => boolean
  /** Post one batch of drag timings (the body of POST /diagnostics/drag); a failure is dropped. Tests pass a fake. */
  postDragSamples?: (body: DragUpload) => Promise<unknown>
  /** True when the server answers /health (default: GET /health). */
  checkHealth?: () => Promise<boolean>
  /** Open the Document again on the server after a restart (default: POST /documents/<id>/open). */
  reopen?: (id: string) => Promise<DocumentReply>
  /** Fetch the tab list (default: GET /documents/<id>/tabs). */
  fetchTabs?: (id: string) => Promise<DocumentReply>
  /** Post one edit (default: postEdit). */
  post?: typeof postEdit
}

/** The body of POST /diagnostics/drag. */
export interface DragUpload {
  session: string
  client: string
  ua: string
  samples: DragSample[]
}

/** A random id, made once per page load, that groups one page's uploads. */
const PAGE_SESSION = Math.random().toString(36).slice(2, 12) + Date.now().toString(36)

function defaultPostDragSamples(body: DragUpload): Promise<unknown> {
  return fetch('/diagnostics/drag', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
    keepalive: true,
  })
}

const OPEN = 1
export const PING_MS = 250

/** 1 s after the first failure, doubling to 15 s (I7.5). */
export function defaultBackoff(attempt: number): number {
  return Math.min(1000 * 2 ** attempt, 15000)
}

async function defaultCheckHealth(): Promise<boolean> {
  try {
    return (await fetch('/health')).ok
  } catch {
    return false
  }
}

/** An edit whose HTTP call got no answer: it waits here for the server to come back, then goes out once more. */
interface ParkedEdit {
  doc: string
  tab: string
  edit: Record<string, unknown>
  base: number | null
  resolve: (r: EditReply) => void
  reject: (e: unknown) => void
}

function defaultUrl(clientId: string): string {
  const scheme = location.protocol === 'https:' ? 'wss' : 'ws'
  return `${scheme}://${location.host}/ws?client=${encodeURIComponent(clientId)}`
}

type Listener = () => void
type RevisionListener = (revision: number) => void

/** The server's `preview` message: a feature dialog's newest preview is ready to fetch (sent to the client that owns the dialog only). */
export interface PreviewMessage {
  document: string
  tab: string
  dialog: string
  /** The edited feature's id; '' for a dialog of a new feature (the server sends null). */
  feature: string
  preview: number
  /** The committed revision the preview was built on. */
  revision: number
  /** The feature built. False: it failed, and the model is the one before it (when `outputs`). */
  ok: boolean
  /** There is a model to fetch. */
  outputs: boolean
  error: string | null
}

/**
 * The live connection to `freeshape serve`: connects to /ws with this tab's client id, reconnects with backoff when
 * the socket closes, keeps the tab list and each tab's revision, and pings every 250 ms while the page is visible.
 * Use `subscribe` and `getState` (React: useConnection), or `onRevision` to refetch a tab's outputs when it changes.
 */
export class ConnectionStore {
  readonly rtt = new RttLog()
  readonly drag = new DragLatency()
  private state: ConnectionState
  private socket: SocketLike | null = null
  private listeners = new Set<Listener>()
  private tabListeners = new Map<string, Set<RevisionListener>>()
  private previewListeners = new Set<(m: PreviewMessage) => void>()
  private sketchListeners = new Set<(m: Record<string, unknown>) => void>()
  private helloListeners = new Set<() => void>()
  private importJobListeners = new Set<(job: ImportJob) => void>()
  /** The latest `import_job` event of each job since the last hello, for a listener that subscribes after the event came. */
  private heardImportJobs = new Map<string, ImportJob>()
  private presenceListeners = new Set<() => void>()
  private claimListeners = new Set<(m: Record<string, unknown>) => void>()
  private presence: readonly Person[] = []
  private retry: ReturnType<typeof setTimeout> | null = null
  private pinger: ReturnType<typeof setInterval> | null = null
  private attempts = 0
  private parked: ParkedEdit[] = []
  /** The socket closed while /health failed: the next hello means the host came back and the Document must be reopened. */
  private hostWasDown = false
  private wanted: string | null = null
  /** The Workspaces of that Document moved away from: a late push about one of them is not news. */
  private readonly left = new Set<string>()
  /** The Document this client is closing itself (`leaving`): its `closed` message is not news, so it sets no `ended`. */
  private closing: string | null = null
  private stopped = true
  private readonly url: string
  private readonly create: (url: string) => SocketLike
  private readonly backoff: (attempt: number) => number
  private readonly pingMs: number
  private readonly now: () => number
  private readonly visible: () => boolean
  private readonly postDrag: (body: DragUpload) => Promise<unknown>
  private readonly checkHealth: () => Promise<boolean>
  private readonly reopen: (id: string) => Promise<DocumentReply>
  private readonly fetchTabs: (id: string) => Promise<DocumentReply>
  private readonly post: typeof postEdit

  constructor(options: ConnectionOptions = {}) {
    const client = options.clientId ?? getClientId()
    this.url = options.url ?? defaultUrl(client)
    this.create = options.createSocket ?? ((url) => new WebSocket(url) as unknown as SocketLike)
    this.backoff = options.backoff ?? defaultBackoff
    this.pingMs = options.pingMs ?? PING_MS
    this.now = options.now ?? (() => performance.now())
    this.visible = options.visible ?? (() => typeof document === 'undefined' || document.visibilityState !== 'hidden')
    this.postDrag = options.postDragSamples ?? defaultPostDragSamples
    this.checkHealth = options.checkHealth ?? defaultCheckHealth
    this.reopen = options.reopen ?? openDocument
    this.fetchTabs = options.fetchTabs ?? fetchDocumentTabs
    this.post = options.post ?? postEdit
    this.state = {
      connected: false,
      client,
      document: null,
      tabs: [],
      revisions: {},
      rttCount: 0,
      readOnly: false,
      holder: null,
      epoch: 0,
      ended: null,
      reconnecting: false,
    }
  }

  readonly subscribe = (listener: Listener): (() => void) => {
    this.listeners.add(listener)
    return () => this.listeners.delete(listener)
  }

  readonly getState = (): ConnectionState => this.state

  rttSummary(): RttSummary {
    return this.rtt.summary()
  }

  dragSummary(): DragSummary {
    return this.drag.summary()
  }

  /** The connection's clock in ms: stamp a `sketch.drag.move` with it as `t` so its answer gives the round trip. */
  stamp(): number {
    return this.now()
  }

  /** Call `listener` with the new revision whenever `tab`'s revision changes; returns the unsubscribe function. */
  onRevision(tab: string, listener: RevisionListener): () => void {
    let set = this.tabListeners.get(tab)
    if (!set) this.tabListeners.set(tab, (set = new Set()))
    set.add(listener)
    return () => {
      set.delete(listener)
    }
  }

  /** Call `listener` with every `preview` message of the Document being watched; returns the unsubscribe function. */
  onPreview(listener: (m: PreviewMessage) => void): () => void {
    this.previewListeners.add(listener)
    return () => {
      this.previewListeners.delete(listener)
    }
  }

  /** Call `listener` with every `sketch.*` message, and every error for one, that the server sends this client (a sketch session, I7.3); returns the unsubscribe function. */
  onSketch(listener: (m: Record<string, unknown>) => void): () => void {
    this.sketchListeners.add(listener)
    return () => {
      this.sketchListeners.delete(listener)
    }
  }

  /**
   * Call `listener` with every claim message (hosted only, I4): `claimed`, `watching`, `unwatched`, `watch.sketch`, `watch.preview`,
   * the `claim.*` messages, and the errors for `watch`, `unwatch` and `claim.*`; returns the unsubscribe function.
   */
  onClaim(listener: (m: Record<string, unknown>) => void): () => void {
    this.claimListeners.add(listener)
    return () => {
      this.claimListeners.delete(listener)
    }
  }

  /** Call `listener` with the job of every `import_job` message of the Document being watched (an Import job changed, I4.3); returns the unsubscribe function. */
  onImportJob(listener: (job: ImportJob) => void): () => void {
    this.importJobListeners.add(listener)
    return () => {
      this.importJobListeners.delete(listener)
    }
  }

  /** The latest event of each Import job heard since the last hello, including finished ones; the list route is newer than all of these. */
  recentImportJobs(): readonly ImportJob[] {
    return [...this.heardImportJobs.values()]
  }

  /** Call `listener` each time the server greets the socket (the first connection and every reconnect); returns the unsubscribe function. */
  onHello(listener: () => void): () => void {
    this.helloListeners.add(listener)
    return () => {
      this.helloListeners.delete(listener)
    }
  }

  /** Call `listener` whenever the server lists the people of the Workspace anew (card I3.6); an arrow property, so a React store can hold it. */
  readonly onPresence = (listener: () => void): (() => void) => {
    this.presenceListeners.add(listener)
    return () => {
      this.presenceListeners.delete(listener)
    }
  }

  /** The people the server last listed for the Document being watched (oneself included); none in folder mode. */
  people(): readonly Person[] {
    return this.presence
  }

  /** Tell the server which tab one has open and what is selected in it. False when the socket is not open or no Document is watched. */
  sendPresence(tab: string | null, selection: readonly Pick[]): boolean {
    if (this.wanted === null) return false
    return this.send({ type: 'presence', document: this.wanted, tab, selection })
  }

  private setPresence(people: readonly Person[]): void {
    if (people.length === 0 && this.presence.length === 0) return
    this.presence = people
    this.presenceListeners.forEach((l) => l())
  }

  /** Send one JSON message on the socket. False when the socket is not open (nothing is queued). */
  send(msg: Record<string, unknown>): boolean {
    if (!this.socket || this.socket.readyState !== OPEN) return false
    this.socket.send(JSON.stringify(documentMessage(msg)))
    if (msg.type === 'sketch.drag.end') this.uploadDragSamples()
    return true
  }

  /** Post the samples recorded since the last post. One try: a failed post is dropped, never retried. */
  private uploadDragSamples(): void {
    const samples = this.drag.take()
    if (samples.length === 0) return
    const body: DragUpload = {
      session: PAGE_SESSION,
      client: this.state.client,
      ua: typeof navigator === 'undefined' ? '' : navigator.userAgent.slice(0, 250),
      samples,
    }
    try {
      this.postDrag(body).catch(() => undefined)
    } catch {
      // dropped
    }
  }

  /**
   * Follow Document `id`: subscribe the socket to it (again after every reconnect) and keep its tabs, revisions and
   * lock. `seed` is the answer of the open call, so the screen has the Document before the socket's hello.
   */
  watch(id: string, seed?: DocumentReply): void {
    const same = this.state.document?.id === id
    if (!same) this.left.clear()
    if (!same) this.setPresence([])
    this.wanted = id
    this.closing = null
    this.update(same ? { ended: null } : { document: null, tabs: [], revisions: {}, readOnly: false, holder: null, ended: null })
    if (seed) this.apply(seed, false)
    this.sendSubscribe()
  }

  /**
   * This client is about to close Document `id` itself (null: it did not close after all). The server's `closed` for it
   * is then ignored: the leave goes home once the close is answered. Without this the screen would go home before the
   * leave finished, telling the user the Document "was closed on the server".
   */
  leaving(id: string | null): void {
    this.closing = id
  }

  /** Stop following the Document: unsubscribe and forget its tabs. */
  unwatch(): void {
    const id = this.wanted
    this.wanted = null
    this.closing = null
    this.left.clear()
    this.setPresence([])
    if (id !== null) {
      this.sendJson({ type: 'unsubscribe', document: id })
      setWorkspace(id, MAIN) // the next open of it starts on main
    }
    this.update({ document: null, tabs: [], revisions: {}, readOnly: false, holder: null, ended: null })
  }

  /**
   * Move to another Workspace (or a past state) of the Document watched: `go` records it (workspace.ts) and `reply` is
   * the open call's answer for it. The socket leaves the old one first and takes nothing more from it.
   */
  move(reply: DocumentReply, go: () => void): void {
    const id = reply.document.id
    if (this.wanted !== id) return
    this.sendJson({ type: 'unsubscribe', document: id })
    this.left.add(workspaceOf(id))
    go()
    this.left.delete(workspaceOf(id))
    this.setPresence([])
    this.heardImportJobs.clear()
    this.update({ tabs: [], revisions: {}, readOnly: false, holder: null, ended: null })
    this.apply(reply, false)
    this.sendSubscribe()
  }

  /** Take in a tab list the server answered over HTTP (the socket pushes the same list to everyone). */
  setTabs(tabs: readonly TabInfo[]): void {
    this.onTabs(tabs, {})
  }

  /** Take in the lock state the server answered over HTTP. */
  setLock(readOnly: boolean, holder: Holder | null): void {
    this.update({ readOnly, holder })
  }

  /** Ask the panels to load what they show again. */
  reload(): void {
    this.update({ epoch: this.state.epoch + 1 })
  }

  /**
   * One edit of `tab`, made by this client on the revision it last heard of. When the server does not answer at all,
   * the edit waits for the host to come back and is sent once more, with the same base (I7.5); that answer settles the promise.
   */
  async edit(tab: string, edit: Record<string, unknown>): Promise<EditReply> {
    const doc = this.wanted ?? this.state.document?.id
    if (!doc) throw new Error('no Document is open')
    const base = this.state.revisions[tab] ?? null
    try {
      return await this.post(doc, tab, edit, this.state.client, base)
    } catch (e) {
      if (!(e instanceof ApiError) || e.status !== 0 || this.stopped) throw e
      return new Promise((resolve, reject) => this.parked.push({ doc, tab, edit, base, resolve, reject }))
    }
  }

  /** Send each parked edit once more, with its original base. A second failure is the edit's answer. */
  private resendParked(): void {
    const edits = this.parked
    this.parked = []
    for (const p of edits) this.post(p.doc, p.tab, p.edit, this.state.client, p.base).then(p.resolve, p.reject)
  }

  /** The host came back after being down: open the Document again, refetch the tab list, and have the panels load their outputs. */
  private async recover(): Promise<void> {
    const id = this.wanted
    try {
      if (id !== null) {
        const reopened = await this.reopen(id)
        if (this.stopped || this.wanted !== id) return
        this.apply(reopened, false)
        const tabs = await this.fetchTabs(id)
        if (this.stopped || this.wanted !== id) return
        this.apply(tabs, false)
        this.sendSubscribe()
      }
      this.hostWasDown = false
      this.update({ reconnecting: false, epoch: this.state.epoch + 1 })
    } catch (e) {
      // the host went away again (a new close finds that out), or no longer has the Document
      if (this.stopped) return
      if (e instanceof ApiError && e.status !== 0) {
        this.hostWasDown = false
        this.update({ reconnecting: false, document: null, tabs: [], revisions: {}, readOnly: false, holder: null, ended: 'not-open' })
      }
    }
  }

  /** The socket closed: when /health does not answer either, the host is down; say so until it is back. */
  private async noteClose(): Promise<void> {
    const up = await this.checkHealth()
    if (this.stopped || up || this.socket !== null) return
    this.hostWasDown = true
    this.update({ reconnecting: true })
  }

  private sendSubscribe(): void {
    if (this.wanted !== null) this.sendJson({ type: 'subscribe', document: this.wanted })
  }

  private sendJson(msg: object): void {
    if (this.socket && this.socket.readyState === OPEN) this.socket.send(JSON.stringify(documentMessage(msg)))
  }

  start(): void {
    if (!this.stopped) return
    this.stopped = false
    this.pinger = setInterval(() => this.ping(), this.pingMs)
    document.addEventListener?.('visibilitychange', this.onVisible)
    this.open()
  }

  stop(): void {
    this.stopped = true
    if (this.retry !== null) clearTimeout(this.retry)
    if (this.pinger !== null) clearInterval(this.pinger)
    this.retry = this.pinger = null
    const parked = this.parked
    this.parked = []
    for (const p of parked) p.reject(new ApiError(0, 'The connection was stopped before the edit was sent again.'))
    document.removeEventListener?.('visibilitychange', this.onVisible)
    const socket = this.socket
    this.socket = null
    if (socket) {
      socket.onopen = socket.onmessage = socket.onclose = socket.onerror = null
      socket.close()
    }
    this.update({ connected: false, reconnecting: false })
  }

  private readonly onVisible = (): void => {
    // iPadOS drops the socket while the page is hidden; come back at once instead of waiting out the backoff
    if (this.stopped || !this.visible() || this.socket) return
    if (this.retry !== null) clearTimeout(this.retry)
    this.retry = null
    this.open()
  }

  private open(): void {
    this.retry = null
    if (this.socket !== null) return
    let socket: SocketLike
    try {
      socket = this.create(this.url)
    } catch {
      this.scheduleRetry()
      return
    }
    this.socket = socket
    socket.onopen = () => {
      this.attempts = 0
      this.sendSubscribe()
    }
    socket.onmessage = (ev) => this.onMessage(ev.data)
    socket.onclose = () => {
      if (this.socket !== socket) return
      this.socket = null
      this.update({ connected: false })
      void this.noteClose()
      this.scheduleRetry()
    }
    socket.onerror = () => {
      // a close event follows; nothing to do here
    }
  }

  private scheduleRetry(): void {
    if (this.stopped || this.retry !== null) return
    const delay = this.backoff(this.attempts++)
    this.retry = setTimeout(() => void this.retryOpen(), delay)
  }

  /** The backoff timer fired. While the host is down, only /health is asked; the socket is opened once it answers. */
  private async retryOpen(): Promise<void> {
    this.retry = null
    if (this.stopped) return
    if (this.state.reconnecting && !(await this.checkHealth())) {
      if (!this.stopped && this.socket === null) this.scheduleRetry()
      return
    }
    if (!this.stopped && this.socket === null) this.open()
  }

  private ping(): void {
    if (!this.socket || this.socket.readyState !== OPEN || !this.state.connected || !this.visible()) return
    this.socket.send(JSON.stringify({ type: 'ping', t: this.now() }))
  }

  private onMessage(data: unknown): void {
    if (typeof data !== 'string') return
    let msg: unknown
    try {
      msg = JSON.parse(data)
    } catch {
      return
    }
    if (typeof msg !== 'object' || msg === null) return
    const m = msg as Record<string, unknown>
    const about = typeof m.document === 'string' ? m.document : null
    // a push about a Workspace of the Document just left is not news either
    const elsewhere = typeof m.workspace === 'string' && this.left.has(m.workspace)
    if (elsewhere) return
    if (m.type !== 'hello' && about !== null && this.wanted !== null && about !== this.wanted) return
    if (typeof m.type === 'string' && (m.type.startsWith('sketch.') || (m.type === 'error' && typeof m.for === 'string' && m.for.startsWith('sketch.')))) {
      this.sketchListeners.forEach((l) => l(m))
      // the drag round trip is the connection's own (the debug panel), so that answer goes on to the switch below
      if (m.type !== 'sketch.drag.moved') return
    }
    if (isClaimMessage(m)) {
      this.claimListeners.forEach((l) => l(m))
      // a refused sketch.open leaves the sketch store waiting for its answer: it hears the refusal too
      if (m.type === 'claimed' && typeof m.for === 'string' && m.for.startsWith('sketch.')) this.sketchListeners.forEach((l) => l(m))
      return
    }
    switch (m.type) {
      case 'hello': {
        const doc = parseDocument(m.document)
        if (doc === null || (this.wanted !== null && doc.id !== this.wanted)) {
          this.update({ connected: true })
        } else {
          this.apply(m as unknown as DocumentReply, true)
          this.update({ connected: true })
        }
        this.heardImportJobs.clear()
        this.helloListeners.forEach((l) => l())
        if (this.hostWasDown) void this.recover().then(() => this.resendParked())
        else this.resendParked()
        break
      }
      case 'view':
      case 'undone':
        // hosted: this person's own view or undo changed what their reads show, and no `changed` comes for it
        this.reload()
        break
      case 'tabs':
        this.onTabs(m.tabs, {})
        break
      case 'changed':
        this.onChanged(m.revisions)
        break
      case 'lock':
        if (typeof m.read_only === 'boolean') this.update({ readOnly: m.read_only, holder: parseHolder(m.holder) })
        break
      case 'presence':
        this.setPresence(parsePeople(m.people))
        break
      case 'closed':
        this.setPresence([])
        if (about !== null && about === this.closing) break
        this.update({ document: null, tabs: [], revisions: {}, readOnly: false, holder: null, ended: m.reason === 'idle' ? 'idle' : 'closed' })
        break
      case 'error':
        if (about !== null && about === this.wanted && m.id === undefined) {
          this.update({ document: null, tabs: [], revisions: {}, readOnly: false, holder: null, ended: 'not-open' })
        }
        break
      case 'preview': {
        const p = parsePreview(m)
        if (p !== null) this.previewListeners.forEach((l) => l(p))
        break
      }
      case 'import_job': {
        const job = parseImportJob(m.job)
        if (job !== null) {
          this.heardImportJobs.set(job.id, job)
          this.importJobListeners.forEach((l) => l(job))
        }
        break
      }
      case 'sketch.drag.moved':
        if (typeof m.t === 'number' && typeof m.solve_ms === 'number') {
          this.drag.record(this.now() - m.t, m.solve_ms, m.t)
          if (this.drag.pending >= DRAG_POST_EVERY) this.uploadDragSamples()
          this.update({ rttCount: this.state.rttCount + 1 })
        }
        break
      case 'pong':
        if (typeof m.t === 'number') {
          this.rtt.record(this.now() - m.t)
          this.update({ rttCount: this.state.rttCount + 1 })
        }
        break
    }
  }

  /** A Document's state from a hello or an open call. `fromHello` is true for a hello (a reload may follow). */
  private apply(m: DocumentReply, fromHello: boolean): void {
    const doc = parseDocument(m.document)
    if (doc === null) return
    const known = this.state.revisions
    const tabs = Array.isArray(m.tabs) ? (m.tabs.filter(isTabInfo) as TabInfo[]) : []
    // A tab listed with no revision yet (still loading at the open reply) whose first one comes with the greeting may have
    // moved since a panel read it: after a change of Workspace the greeting waits for the one left to close, and an edit in
    // that wait is pushed to nobody.
    const differs = fromHello && tabs.some((t) => t.revision !== null && known[t.id] !== t.revision && (known[t.id] !== undefined || this.state.tabs.some((x) => x.id === t.id)))
    this.onTabs(tabs, {
      document: doc,
      readOnly: m.read_only === true,
      holder: parseHolder(m.holder),
      ended: null,
      ...(differs ? { epoch: this.state.epoch + 1 } : {}),
    }, true)
  }

  private onTabs(raw: unknown, extra: Partial<ConnectionState>, replace = false): void {
    const tabs = Array.isArray(raw) ? (raw.filter(isTabInfo) as TabInfo[]) : this.state.tabs
    const found: Record<string, number> = {}
    for (const t of tabs) if (t.revision !== null) found[t.id] = t.revision
    this.applyRevisions(found, { ...extra, tabs }, replace)
  }

  private onChanged(raw: unknown): void {
    const found: Record<string, number> = {}
    if (typeof raw === 'object' && raw !== null) {
      for (const [id, rev] of Object.entries(raw)) if (typeof rev === 'number') found[id] = rev
    }
    this.applyRevisions(found, {})
  }

  /** Keep the newest revision per tab; tell the listeners of the tabs that moved after the state is in place. */
  private applyRevisions(found: Record<string, number>, extra: Partial<ConnectionState>, replace = false): void {
    const revisions = replace ? {} : { ...this.state.revisions }
    const before = this.state.revisions
    const moved: Array<[string, number]> = []
    for (const [id, rev] of Object.entries(found)) {
      if (revisions[id] === undefined || rev > revisions[id]) {
        if (before[id] !== undefined && rev > before[id]) moved.push([id, rev])
        revisions[id] = rev
      }
    }
    this.update({ ...extra, revisions })
    for (const [id, rev] of moved) this.tabListeners.get(id)?.forEach((l) => l(rev))
  }

  private update(patch: Partial<ConnectionState>): void {
    this.state = { ...this.state, ...patch }
    this.listeners.forEach((l) => l())
  }
}

function parsePreview(m: Record<string, unknown>): PreviewMessage | null {
  if (typeof m.document !== 'string' || typeof m.tab !== 'string' || typeof m.dialog !== 'string' || (typeof m.feature !== 'string' && m.feature !== null)) return null
  if (typeof m.preview !== 'number' || typeof m.revision !== 'number') return null
  return {
    document: m.document,
    tab: m.tab,
    dialog: m.dialog,
    feature: typeof m.feature === 'string' ? m.feature : '', // null for a dialog of a new feature: the engine gives it an id at Accept
    preview: m.preview,
    revision: m.revision,
    ok: m.ok === true,
    outputs: m.outputs === true,
    error: typeof m.error === 'string' ? m.error : null,
  }
}

function parseDocument(raw: unknown): { id: string; name: string } | null {
  if (typeof raw !== 'object' || raw === null) return null
  const { id, name } = raw as { id?: unknown; name?: unknown }
  return typeof id === 'string' && typeof name === 'string' ? { id, name } : null
}

function parseHolder(raw: unknown): Holder | null {
  if (typeof raw !== 'object' || raw === null) return null
  const h = raw as Record<string, unknown>
  if (typeof h.program !== 'string') return null
  return {
    program: h.program,
    instance: typeof h.instance === 'string' ? h.instance : '',
    heartbeat: typeof h.heartbeat === 'number' ? h.heartbeat : 0,
    stale: h.stale === true,
  }
}

function isTabInfo(raw: unknown): raw is TabInfo {
  if (typeof raw !== 'object' || raw === null) return false
  const t = raw as Record<string, unknown>
  return typeof t.id === 'string' && (t.revision === null || typeof t.revision === 'number')
}
