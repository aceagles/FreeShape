import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { Measure } from './measureApi'
import { MEASURE_DELAY_MS, MeasureRequester, NO_MEASURE } from './requester'
import type { MeasureQuery, MeasureView } from './requester'

const q = (n: number, extra: Partial<MeasureQuery> = {}): MeasureQuery => ({ document: 'd', tab: 'T1', revision: 3, picks: Array.from({ length: n }, (_, i) => ({ part: 'P', kind: 'face' as const, index: i + 1 })), ...extra })
const m = (title: string, line: Measure['line'] = null): Measure => ({ title, rows: [['Area', '12 mm²']], line })

/** A fetcher whose answers the test gives when it chooses. */
function server() {
  const calls: { query: MeasureQuery; signal: AbortSignal; answer: (m: Measure | null) => void; fail: () => void }[] = []
  const fetcher = (query: MeasureQuery, signal: AbortSignal) =>
    new Promise<Measure | null>((answer, reject) => {
      calls.push({ query, signal, answer, fail: () => reject(new Error('no')) })
    })
  return { calls, fetcher }
}
const settle = async () => {
  await Promise.resolve()
  await Promise.resolve()
}

let views: MeasureView[]
beforeEach(() => {
  vi.useFakeTimers()
  views = []
})
afterEach(() => vi.useRealTimers())

describe('MeasureRequester', () => {
  it('asks after the selection has rested, and shows the answer', async () => {
    const s = server()
    const r = new MeasureRequester(s.fetcher, (v) => views.push(v))
    r.ask(q(1))
    vi.advanceTimersByTime(MEASURE_DELAY_MS - 1)
    expect(s.calls).toHaveLength(0)
    vi.advanceTimersByTime(1)
    expect(s.calls).toHaveLength(1)
    expect(s.calls[0]!.query).toEqual(q(1))
    expect(views).toEqual([])
    s.calls[0]!.answer(m('Face'))
    await settle()
    expect(views).toEqual([{ measure: m('Face'), pending: false }])
  })

  it('a fast multi-select asks once, for the last selection', async () => {
    const s = server()
    const r = new MeasureRequester(s.fetcher, (v) => views.push(v))
    for (const n of [1, 2, 3, 4]) {
      r.ask(q(n))
      vi.advanceTimersByTime(MEASURE_DELAY_MS / 2)
    }
    expect(s.calls).toHaveLength(0)
    vi.advanceTimersByTime(MEASURE_DELAY_MS)
    expect(s.calls.map((c) => c.query.picks.length)).toEqual([4])
    s.calls[0]!.answer(m('4 faces'))
    await settle()
    expect(views.map((v) => v.measure?.title)).toEqual(['4 faces'])
  })

  it('drops the answer to an older question, even when it arrives after the newer one', async () => {
    const s = server()
    const r = new MeasureRequester(s.fetcher, (v) => views.push(v))
    r.ask(q(1))
    vi.advanceTimersByTime(MEASURE_DELAY_MS)
    r.ask(q(2))
    expect(s.calls[0]!.signal.aborted).toBe(true) // the request in flight is abandoned
    vi.advanceTimersByTime(MEASURE_DELAY_MS)
    expect(s.calls).toHaveLength(2)
    s.calls[1]!.answer(m('Measurement'))
    await settle()
    s.calls[0]!.answer(m('Face')) // a server that answered the aborted one anyway
    await settle()
    expect(views).toEqual([{ measure: m('Measurement'), pending: false }])
    // and the other order: the stale one first
    r.ask(q(3))
    vi.advanceTimersByTime(MEASURE_DELAY_MS)
    r.ask(q(4))
    vi.advanceTimersByTime(MEASURE_DELAY_MS)
    s.calls[2]!.answer(m('3 faces'))
    await settle()
    expect(views.at(-1)).toEqual({ measure: m('Measurement'), pending: true })
    s.calls[3]!.answer(m('4 faces'))
    await settle()
    expect(views.at(-1)).toEqual({ measure: m('4 faces'), pending: false })
    expect(views.some((v) => v.measure?.title === '3 faces')).toBe(false)
  })

  it('keeps the last text as pending while the next answer is on its way, so the line of the old selection can go', async () => {
    const s = server()
    const r = new MeasureRequester(s.fetcher, (v) => views.push(v))
    const two = m('Measurement', [[0, 0, 0], [0, 0, 10]])
    r.ask(q(2))
    vi.advanceTimersByTime(MEASURE_DELAY_MS)
    s.calls[0]!.answer(two)
    await settle()
    r.ask(q(3))
    expect(views.at(-1)).toEqual({ measure: two, pending: true })
    vi.advanceTimersByTime(MEASURE_DELAY_MS)
    s.calls[1]!.answer(m('3 faces'))
    await settle()
    expect(views.at(-1)).toEqual({ measure: m('3 faces'), pending: false })
  })

  it('an empty selection clears at once and asks nothing; an answer still on its way is dropped', async () => {
    const s = server()
    const r = new MeasureRequester(s.fetcher, (v) => views.push(v))
    r.ask(q(1))
    vi.advanceTimersByTime(MEASURE_DELAY_MS)
    s.calls[0]!.answer(m('Face'))
    await settle()
    r.ask(q(2))
    vi.advanceTimersByTime(MEASURE_DELAY_MS)
    r.ask(null)
    expect(views.at(-1)).toEqual(NO_MEASURE)
    expect(s.calls[1]!.signal.aborted).toBe(true)
    s.calls[1]!.answer(m('Measurement'))
    await settle()
    vi.advanceTimersByTime(10 * MEASURE_DELAY_MS)
    expect(views.at(-1)).toEqual(NO_MEASURE)
    expect(s.calls).toHaveLength(2)
    // a selection cleared before the wait ran out never reaches the server
    r.ask(q(5))
    r.ask(null)
    vi.advanceTimersByTime(10 * MEASURE_DELAY_MS)
    expect(s.calls).toHaveLength(2)
  })

  it('a failure and a null measure clear the readout quietly', async () => {
    const s = server()
    const r = new MeasureRequester(s.fetcher, (v) => views.push(v))
    r.ask(q(1))
    vi.advanceTimersByTime(MEASURE_DELAY_MS)
    s.calls[0]!.answer(m('Face'))
    await settle()
    r.ask(q(2))
    vi.advanceTimersByTime(MEASURE_DELAY_MS)
    s.calls[1]!.fail()
    await settle()
    expect(views.at(-1)).toEqual(NO_MEASURE)
    r.ask(q(1))
    vi.advanceTimersByTime(MEASURE_DELAY_MS)
    s.calls[2]!.answer(m('Face'))
    await settle()
    r.ask(q(3))
    vi.advanceTimersByTime(MEASURE_DELAY_MS)
    s.calls[3]!.answer(null)
    await settle()
    expect(views.at(-1)).toEqual(NO_MEASURE)
  })

  it('asks again when the revision changes, not when the same question is repeated; another tab keeps no text', async () => {
    const s = server()
    const r = new MeasureRequester(s.fetcher, (v) => views.push(v))
    r.ask(q(1))
    vi.advanceTimersByTime(MEASURE_DELAY_MS)
    s.calls[0]!.answer(m('Face'))
    await settle()
    r.ask(q(1))
    vi.advanceTimersByTime(MEASURE_DELAY_MS)
    expect(s.calls).toHaveLength(1)
    r.ask(q(1, { revision: 4 }))
    vi.advanceTimersByTime(MEASURE_DELAY_MS)
    expect(s.calls).toHaveLength(2)
    s.calls[1]!.answer(m('Face'))
    await settle()
    r.ask(q(1, { tab: 'T2' }))
    expect(views.at(-1)).toEqual(NO_MEASURE)
  })

  it('dispose stops the question in hand, and the same question can be asked again after it', async () => {
    const s = server()
    const r = new MeasureRequester(s.fetcher, (v) => views.push(v))
    r.ask(q(1))
    r.dispose()
    vi.advanceTimersByTime(10 * MEASURE_DELAY_MS)
    expect(s.calls).toHaveLength(0)
    r.ask(q(1))
    vi.advanceTimersByTime(MEASURE_DELAY_MS)
    expect(s.calls).toHaveLength(1)
    r.dispose()
    s.calls[0]!.answer(m('Face'))
    await settle()
    expect(views).toEqual([])
  })
})
