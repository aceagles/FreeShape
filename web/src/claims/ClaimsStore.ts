import { applyWatchSketch, claimKey, parseClaim, parseWatchPreview, parseWho, TAKE_AFTER_S, takeEnabled } from './claims'
import type { Claim, Who, WatchPreview, WatchSketch } from './claims'

/** What the store needs of the live connection (ConnectionStore has it). */
export interface ClaimsTransport {
  send(msg: Record<string, unknown>): boolean
  onClaim(listener: (m: Record<string, unknown>) => void): () => void
  onSketch(listener: (m: Record<string, unknown>) => void): () => void
  onHello(listener: () => void): () => void
}

/** The claimed feature a person is looking at. */
export interface Watch extends Claim {
  sketch: WatchSketch | null
  preview: WatchPreview | null
  /** When Request was answered by `claim.asked` (ms, the page's clock), or null before a request. */
  asked: number | null
  takeAfterMs: number
  /** The holder refused the request. */
  refused: boolean
  /** The last thing the server said against Request or Take over. */
  note: string | null
}

/** Someone asking this client for a feature it holds. */
export interface Incoming {
  tab: string
  feature: string
  by: Who
  since: string
}

/** A claim of this client's that went to someone else. */
export interface Lost {
  tab: string
  feature: string
  by: Who | null
  reason: 'granted' | 'taken'
  discarded: boolean
  /** Their sketch was committed as a Microversion (I4.4); undefined when the server does not say. */
  committed: boolean | undefined
}

export interface ClaimsState {
  /** Who holds what, as far as this client has heard: from refusals, watches and claim messages. Key `tab/feature`. */
  claims: Readonly<Record<string, Claim>>
  watch: Watch | null
  incoming: readonly Incoming[]
  lost: Lost | null
  /** A sketch opened from someone's draft. */
  restored: { by: Who; updated: string } | null
}

const EMPTY: ClaimsState = { claims: {}, watch: null, incoming: [], lost: null, restored: null }

export interface ClaimsHooks {
  /** A feature's claim came to this client (`claim.granted`): open it. */
  onGranted?: (claim: Claim, how: 'granted' | 'taken') => void
  /** A feature this client held went to someone else: close what it has open on it. */
  onLost?: (lost: Lost) => void
}

export interface ClaimsDeps extends ClaimsHooks {
  /** The Document being watched; null when none. */
  document: () => string | null
}

/**
 * Who holds which feature of the Document, the watch view of one of them, and the requests to this client for one it holds
 * (card I4.5). The server sends no list of claims: this store learns a claim from a refusal (`claimed`), from the claim
 * messages and from asking (`verify`), and forgets it when it learns the claim is over.
 */
export class ClaimsStore {
  private state: ClaimsState = EMPTY
  private listeners = new Set<() => void>()
  private off: Array<() => void> = []
  private seq = 0
  /** `watch` messages sent to check a claim, by id: the answer settles the claim, and a `watching` is followed by `unwatch`. */
  private checks = new Map<string, string>()
  private hooks: ClaimsHooks


  constructor(
    private readonly transport: ClaimsTransport,
    private readonly deps: ClaimsDeps,
  ) {
    this.hooks = { onGranted: deps.onGranted, onLost: deps.onLost }
    this.attach()
  }

  attach(): void {
    if (this.off.length > 0) return
    this.off = [
      this.transport.onClaim((m) => this.onMessage(m)),
      this.transport.onSketch((m) => {
        if (m.type === 'sketch.opened') this.onOpened(m)
      }),
      // a new socket: what was heard may be out of date, and the server forgot who watches
      this.transport.onHello(() => this.hello()),
    ]
  }

  /** Replace what the store tells the shell it must do (the shell sets them again on each render). */
  setHooks(hooks: ClaimsHooks): void {
    this.hooks = hooks
  }

  detach(): void {
    for (const f of this.off) f()
    this.off = []
  }

  readonly subscribe = (listener: () => void): (() => void) => {
    this.listeners.add(listener)
    return () => this.listeners.delete(listener)
  }
  readonly getState = (): ClaimsState => this.state

  private set(patch: Partial<ClaimsState>): void {
    this.state = { ...this.state, ...patch }
    this.listeners.forEach((l) => l())
  }

  private withClaim(c: Claim): Pick<ClaimsState, 'claims'> {
    return { claims: { ...this.state.claims, [claimKey(c.tab, c.feature)]: c } }
  }

  private withoutClaim(tab: string, feature: string): Pick<ClaimsState, 'claims'> {
    const claims = { ...this.state.claims }
    delete claims[claimKey(tab, feature)]
    return { claims }
  }

  private body(tab: string, feature: string): Record<string, unknown> | null {
    const document = this.deps.document()
    return document === null ? null : { document, tab, feature }
  }

  // ------------------------------------------------------------------ what the person does

  /** A refusal said `claim` holds the feature (the `claimed` message, or the 409 body of a dialog): show who, and watch. */
  noteClaimed(raw: Record<string, unknown>): void {
    const c = parseClaim(raw)
    if (c === null) return
    this.beginWatch(c)
  }

  private beginWatch(c: Claim): void {
    const w = this.state.watch
    const same = w !== null && w.tab === c.tab && w.feature === c.feature
    this.set({ ...this.withClaim(c), watch: same ? { ...w, holder: c.holder, since: c.since } : { ...c, sketch: null, preview: null, asked: null, takeAfterMs: TAKE_AFTER_S * 1000, refused: false, note: null } })
  }

  /** Leave the watch view. */
  leave(): void {
    const w = this.state.watch
    if (w === null) return
    const body = this.body(w.tab, w.feature)
    if (body !== null) this.transport.send({ type: 'unwatch', ...body })
    this.set({ watch: null })
  }

  /** Ask the holder for the feature. */
  request(): void {
    const w = this.state.watch
    const body = w && this.body(w.tab, w.feature)
    if (!w || !body) return
    this.set({ watch: { ...w, note: null } })
    if (!this.transport.send({ type: 'claim.request', ...body })) this.set({ watch: { ...w, note: 'The connection is down.' } })
  }

  /** Take the feature over; only after a refusal or the wait (see `takeEnabled`). */
  take(now: number = Date.now()): void {
    const w = this.state.watch
    const body = w && this.body(w.tab, w.feature)
    if (!w || !body || !takeEnabled(w, now)) return
    this.set({ watch: { ...w, note: null } })
    if (!this.transport.send({ type: 'claim.take', ...body })) this.set({ watch: { ...w, note: 'The connection is down.' } })
  }

  /** Answer a request for a feature this client holds: Give (true) or Keep (false). */
  answer(tab: string, feature: string, grant: boolean): void {
    const body = this.body(tab, feature)
    if (body === null) return
    this.transport.send({ type: 'claim.answer', ...body, grant })
    this.set({ incoming: this.state.incoming.filter((r) => !(r.tab === tab && r.feature === feature)) })
  }

  dismissLost(): void {
    this.set({ lost: null })
  }
  dismissRestored(): void {
    this.set({ restored: null })
  }

  /**
   * Ask the server which of the known claims still stand: a `watch` for each (an error means nobody holds it now), and an
   * `unwatch` straight after the answer so the holder's stream is not sent here.
   */
  verify(): void {
    const w = this.state.watch
    for (const c of Object.values(this.state.claims)) {
      if (w !== null && w.tab === c.tab && w.feature === c.feature) continue
      const body = this.body(c.tab, c.feature)
      if (body === null) continue
      const id = `claims-${++this.seq}`
      this.checks.set(id, claimKey(c.tab, c.feature))
      this.transport.send({ type: 'watch', ...body, id })
    }
  }

  private hello(): void {
    const w = this.state.watch
    this.checks.clear()
    // the watch view asks again: the server drops a client's watches with its sockets
    if (w !== null) {
      const body = this.body(w.tab, w.feature)
      if (body !== null) this.transport.send({ type: 'watch', ...body })
    }
    this.verify()
  }

  // ------------------------------------------------------------------ what the server says

  private onOpened(m: Record<string, unknown>): void {
    const r = m.restored
    if (typeof r !== 'object' || r === null) return
    const by = parseWho((r as Record<string, unknown>).by)
    const updated = (r as Record<string, unknown>).updated
    if (by !== null && typeof updated === 'string') this.set({ restored: { by, updated } })
  }

  private onMessage(m: Record<string, unknown>): void {
    switch (m.type) {
      case 'claimed':
        this.noteClaimed(m)
        return
      case 'watching': {
        const c = parseClaim(m)
        if (c === null) return
        const id = typeof m.id === 'string' ? m.id : null
        if (id !== null && this.checks.delete(id)) {
          // a check: the claim stands, and the stream it started is not wanted
          this.set(this.withClaim(c))
          const body = this.body(c.tab, c.feature)
          const w = this.state.watch
          if (body !== null && !(w && w.tab === c.tab && w.feature === c.feature)) this.transport.send({ type: 'unwatch', ...body })
          return
        }
        this.set(this.withClaim(c))
        return
      }
      case 'watch.sketch': {
        const w = this.state.watch
        if (!w || m.tab !== w.tab || m.feature !== w.feature) return
        this.set({ watch: { ...w, sketch: applyWatchSketch(w.sketch, m) } })
        return
      }
      case 'watch.preview': {
        const w = this.state.watch
        if (!w || m.tab !== w.tab || m.feature !== w.feature) return
        this.set({ watch: { ...w, preview: parseWatchPreview(m) } })
        return
      }
      case 'claim.asked': {
        const w = this.state.watch
        const c = parseClaim(m)
        if (!w || !c || c.tab !== w.tab || c.feature !== w.feature) return
        const after = typeof m.take_after === 'number' ? m.take_after : TAKE_AFTER_S
        this.set({ watch: { ...w, holder: c.holder, asked: Date.now(), takeAfterMs: after * 1000, refused: false, note: null } })
        return
      }
      case 'claim.refused': {
        const w = this.state.watch
        if (!w || m.tab !== w.tab || m.feature !== w.feature) return
        this.set({ watch: { ...w, refused: true, note: `${w.holder.name} is keeping it for now.` } })
        return
      }
      case 'claim.granted': {
        const c = parseClaim(m)
        if (c === null) return
        const w = this.state.watch
        const how = m.how === 'taken' ? 'taken' : 'granted'
        this.set({ ...this.withoutClaim(c.tab, c.feature), watch: w && w.tab === c.tab && w.feature === c.feature ? null : w })
        this.hooks.onGranted?.(c, how)
        return
      }
      case 'claim.requested': {
        const by = parseWho(m.by)
        if (by === null || typeof m.tab !== 'string' || typeof m.feature !== 'string') return
        const r: Incoming = { tab: m.tab, feature: m.feature, by, since: typeof m.since === 'string' ? m.since : '' }
        const rest = this.state.incoming.filter((x) => !(x.tab === r.tab && x.feature === r.feature))
        this.set({ incoming: [...rest, r] })
        return
      }
      case 'claim.answered':
        // answered here or on another socket of this client: the prompt is done
        this.set({ incoming: this.state.incoming.filter((r) => !(r.tab === m.tab && r.feature === m.feature)) })
        return
      case 'claim.lost': {
        if (typeof m.tab !== 'string' || typeof m.feature !== 'string') return
        const by = parseWho(m.by)
        const lost: Lost = {
          tab: m.tab,
          feature: m.feature,
          by,
          reason: m.reason === 'granted' ? 'granted' : 'taken',
          discarded: m.discarded === true,
          committed: typeof m.committed === 'boolean' ? m.committed : undefined,
        }
        const now = by === null ? this.withoutClaim(m.tab, m.feature) : this.withClaim({ tab: m.tab, feature: m.feature, holder: by, since: '' })
        this.set({ ...now, lost, incoming: this.state.incoming.filter((r) => !(r.tab === m.tab && r.feature === m.feature)) })
        this.hooks.onLost?.(lost)
        return
      }
      case 'error':
        this.onError(m)
        return
    }
  }

  private onError(m: Record<string, unknown>): void {
    const text = typeof m.message === 'string' ? m.message : 'The server could not do that.'
    const id = typeof m.id === 'string' ? m.id : null
    const checked = id === null ? undefined : this.checks.get(id)
    if (checked !== undefined && id !== null) {
      // nobody holds it now
      this.checks.delete(id)
      const claims = { ...this.state.claims }
      delete claims[checked]
      this.set({ claims })
      return
    }
    const w = this.state.watch
    if (m.for === 'watch' && w !== null) {
      // the claim ended while it was being looked at: the feature is free to open
      this.set({ ...this.withoutClaim(w.tab, w.feature), watch: { ...w, note: 'Nobody has this open now. Close this and open it again.' } })
      return
    }
    if (w !== null && typeof m.for === 'string' && m.for.startsWith('claim.')) this.set({ watch: { ...w, note: text } })
  }
}
