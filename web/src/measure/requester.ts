import type { Pick } from '../tools/picks'
import type { Measure } from './measureApi'

/** What to measure: the picks on one tab at one revision. A new revision is a new question (the model changed). */
export interface MeasureQuery {
  document: string
  tab: string
  revision: number
  picks: readonly Pick[]
}

/**
 * What the readout shows. `pending`: the selection changed and its answer has not arrived, so `measure` is the one
 * before it: the text stays (no blink between two picks) and the line, which belongs to the old selection, is not drawn.
 */
export interface MeasureView {
  measure: Measure | null
  pending: boolean
}

export const NO_MEASURE: MeasureView = { measure: null, pending: false }

/** How long the selection has to rest before the server is asked: a fast multi-select asks once. */
export const MEASURE_DELAY_MS = 120

export type MeasureFetcher = (query: MeasureQuery, signal: AbortSignal) => Promise<Measure | null>

/**
 * Asks the server for the measurement of the newest question only. `ask` waits `delayMs`, and a newer `ask` in that time
 * replaces the one waiting; a request already sent is aborted, and its answer is dropped if it arrives anyway. null (nothing
 * selected, or a dialog or sketch owns picking) clears at once. A failed answer clears too: the desktop shows nothing then.
 */
export class MeasureRequester {
  private seq = 0
  /** The question last asked; undefined before the first and after `dispose`, so the next `ask` always starts. */
  private key: string | null | undefined = undefined
  private timer: ReturnType<typeof setTimeout> | null = null
  private sent: AbortController | null = null
  private shown: Measure | null = null
  private shownOn: string | null = null

  constructor(
    private readonly fetcher: MeasureFetcher,
    private readonly emit: (view: MeasureView) => void,
    private readonly delayMs: number = MEASURE_DELAY_MS,
  ) {}

  ask(query: MeasureQuery | null): void {
    const key = query === null ? null : JSON.stringify(query)
    if (key === this.key) return
    this.key = key
    this.cancel()
    const seq = ++this.seq
    if (query === null) {
      this.show(null, null)
      return
    }
    const on = `${query.document}/${query.tab}`
    // the last answer's text stays while this one is on its way, unless it was for another tab
    if (this.shown !== null && this.shownOn === on) this.emit({ measure: this.shown, pending: true })
    else this.show(null, null)
    this.timer = setTimeout(() => {
      this.timer = null
      const ctl = new AbortController()
      this.sent = ctl
      this.fetcher(query, ctl.signal).then(
        (m) => {
          if (seq === this.seq) this.show(m, on)
        },
        () => {
          if (seq === this.seq) this.show(null, null)
        },
      )
    }, this.delayMs)
  }

  /** Stops the question in hand: nothing is emitted for it. A later `ask` starts afresh. */
  dispose(): void {
    this.seq++
    this.key = undefined
    this.cancel()
  }

  private cancel(): void {
    if (this.timer !== null) clearTimeout(this.timer)
    this.timer = null
    this.sent?.abort()
    this.sent = null
  }

  private show(measure: Measure | null, on: string | null): void {
    const changed = measure !== this.shown
    this.shown = measure
    this.shownOn = on
    this.sent = null
    if (changed || measure !== null) this.emit(measure === null ? NO_MEASURE : { measure, pending: false })
  }
}
