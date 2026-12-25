import { expect, it } from 'vitest'
import { SketchStore } from '../store'
import type { SketchTransport } from '../store'
import { openedMessage, rectAndCircle } from '../testFixture'
import { ExtendTools, extendEnd } from './extend'

// Extend (card I3.7). The fixture's bottom side e1 runs p1 (0,0) to p2 (60,0).

function rig() {
  const sent: Record<string, unknown>[] = []
  const listeners = new Set<(m: Record<string, unknown>) => void>()
  const transport: SketchTransport = { send: (m) => (sent.push(m), true), onSketch: (l) => (listeners.add(l), () => listeners.delete(l)), onHello: () => () => {} }
  const store = new SketchStore(transport)
  const tool = new ExtendTools({ sketch: store, transport })
  tool.attach()
  const say = (m: Record<string, unknown>) => listeners.forEach((l) => l(m))
  say(openedMessage(rectAndCircle()))
  store.chooseTool('extend')
  return { sent, store, tool, say }
}

it('the end nearer the pen is the one that moves', () => {
  const sk = rectAndCircle()
  expect(extendEnd(sk, 'e1', [50, 1])?.end).toBe('p2')
  expect(extendEnd(sk, 'e1', [5, -1])?.end).toBe('p1')
  expect(extendEnd(sk, 'e5', [5, 0])).toBeNull()
})

it('Aim marks the stretch next to the moving end; Commit sends sketch.extend with that end and keeps the tool on', () => {
  const r = rig()
  expect(r.tool.getState().on).toBe(true)
  r.store.aimTools({ kind: 'entity', id: 'e1' }, [50, 0], 'pen', 1)
  const p = r.store.getState().preview
  expect(p?.kind).toBe('extend')
  if (p?.kind === 'extend') expect(p.points[0]).toEqual([60, 0])
  r.store.commitTools({ kind: 'entity', id: 'e1' }, [50, 0], 'pen', 1)
  expect(r.sent).toEqual([{ type: 'sketch.extend', line: 'e1', end: 'p2' }])
  expect(r.store.getState().preview).toBeNull()
  expect(r.tool.getState().on).toBe(true)
})

it('a Commit on nothing or on a circle sends nothing and says what to aim at; a refusal is put in words', () => {
  const r = rig()
  r.store.commitTools(null, null, 'pen', 1)
  r.store.commitTools({ kind: 'entity', id: 'e5' }, [40, 24], 'pen', 1)
  expect(r.sent).toEqual([])
  expect(r.tool.getState().hint).toMatch(/line/)
  r.say({ type: 'error', for: 'sketch.extend', message: 'extend: nothing lies beyond that end to reach' })
  expect(r.tool.getState().hint).toBe('extend: nothing lies beyond that end to reach')
})
