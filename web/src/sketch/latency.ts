import { RTT_KEEP, summarise, type RttSummary } from '../net/rtt'

export interface DragSummary {
  /** Client send time to the answer's arrival, over the last moves. */
  roundTrip: RttSummary
  /** The server's solve time reported in the same answers. */
  solve: RttSummary
}

/** One answered drag move as uploaded to POST /diagnostics/drag. */
export interface DragSample {
  rtt_ms: number
  solve_ms: number
  /** The client's send time of the move, on the connection's clock. */
  t: number
}

/** Post a batch of drag samples after this many are waiting, during a long drag. */
export const DRAG_POST_EVERY = 50

/**
 * The drag round trip and the server's solve time of the last 200 `sketch.drag.moved` answers, in milliseconds.
 * A move carries the client's send time `t` (the connection's clock, `ConnectionStore.stamp()`); the answer echoes
 * it and adds `solve_ms`. Moves that were replaced by a later one get no answer and are not counted.
 */
export class DragLatency {
  private trips: number[] = []
  private solves: number[] = []
  private unposted: DragSample[] = []
  constructor(private readonly keep = RTT_KEEP) {}

  /** `sentAt` is the move's send time `t` (the connection's clock), kept for the upload. */
  record(roundTrip: number, solve: number, sentAt = 0): void {
    this.unposted.push({ rtt_ms: roundTrip, solve_ms: solve, t: sentAt })
    this.trips.push(roundTrip)
    this.solves.push(solve)
    if (this.trips.length > this.keep) {
      this.trips.splice(0, this.trips.length - this.keep)
      this.solves.splice(0, this.solves.length - this.keep)
    }
  }

  /** How many samples have not been taken for upload yet. */
  get pending(): number {
    return this.unposted.length
  }

  /** The samples recorded since the last call, oldest first; they are not returned again. */
  take(): DragSample[] {
    const out = this.unposted
    this.unposted = []
    return out
  }

  summary(): DragSummary {
    return { roundTrip: summarise(this.trips), solve: summarise(this.solves) }
  }
}

/** The text the debug panel's copy button adds for drags. */
export function describeDrag(s: DragSummary): string {
  const r = s.roundTrip
  if (r.median === null || r.worst === null || s.solve.median === null) return 'drag round trips: none yet'
  return `drag round trips: median ${r.median.toFixed(1)} ms, worst ${r.worst.toFixed(1)} ms, solve median ${s.solve.median.toFixed(1)} ms, over the last ${r.count}`
}
