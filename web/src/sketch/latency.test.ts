import { expect, it } from 'vitest'
import { ConnectionStore, type DragUpload, type SocketLike } from '../net/connection'
import { DragLatency, describeDrag } from './latency'

it('summarises the round trip and the solve time of recorded drag answers', () => {
  const d = new DragLatency()
  expect(describeDrag(d.summary())).toBe('drag round trips: none yet')
  for (const [trip, solve] of [[30, 4], [10, 2], [20, 3]] as const) d.record(trip, solve)
  const s = d.summary()
  expect(s.roundTrip).toEqual({ count: 3, median: 20, worst: 30 })
  expect(s.solve.median).toBe(3)
  expect(describeDrag(s)).toBe('drag round trips: median 20.0 ms, worst 30.0 ms, solve median 3.0 ms, over the last 3')
})

it('keeps the last 200 moves', () => {
  const d = new DragLatency()
  for (let i = 0; i < 260; i++) d.record(i, 1)
  expect(d.summary().roundTrip).toEqual({ count: 200, median: 159.5, worst: 259 })
})

class Sock implements SocketLike {
  readyState = 1
  onopen: SocketLike['onopen'] = null
  onmessage: SocketLike['onmessage'] = null
  onclose: SocketLike['onclose'] = null
  onerror: SocketLike['onerror'] = null
  send() {}
  close() {}
}

function dragging(post: (b: DragUpload) => Promise<unknown>) {
  const sock = new Sock()
  let now = 1000
  const store = new ConnectionStore({
    clientId: 'abcdefgh',
    url: 'ws://t/ws',
    createSocket: () => sock,
    now: () => now,
    visible: () => true,
    pingMs: 3_600_000,
    postDragSamples: post,
  })
  store.start()
  const answer = (t: number) => sock.onmessage?.({ data: JSON.stringify({ type: 'sketch.drag.moved', t, solve_ms: 2 }) })
  return { store, answer, setNow: (n: number) => (now = n) }
}

it('posts the samples of a drag in batches of 50 and the rest at the end, once each', () => {
  const posts: DragUpload[] = []
  const { store, answer, setNow } = dragging((b) => (posts.push(b), Promise.resolve()))
  for (let i = 0; i < 120; i++) {
    setNow(1000 + i * 10 + 7)
    answer(1000 + i * 10)
  }
  expect(posts.map((p) => p.samples.length)).toEqual([50, 50])
  store.send({ type: 'sketch.drag.end' })
  expect(posts.map((p) => p.samples.length)).toEqual([50, 50, 20])
  expect(posts[0]?.samples[0]).toEqual({ rtt_ms: 7, solve_ms: 2, t: 1000 })
  expect(new Set(posts.map((p) => p.session)).size).toBe(1)
  expect(posts[0]?.client).toBe('abcdefgh')
  store.send({ type: 'sketch.drag.end' })
  expect(posts).toHaveLength(3)
})

it('drops a failed post without retrying it', async () => {
  let calls = 0
  const { store, answer } = dragging(() => (calls++, Promise.reject(new Error('offline'))))
  answer(990)
  store.send({ type: 'sketch.drag.end' })
  await new Promise((r) => setTimeout(r, 20))
  store.send({ type: 'sketch.drag.end' })
  await new Promise((r) => setTimeout(r, 20))
  expect(calls).toBe(1)
})
