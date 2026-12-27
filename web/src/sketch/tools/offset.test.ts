import { describe, expect, it } from 'vitest'
import { SketchStore } from '../store'
import type { SketchTransport } from '../store'
import { openedMessage, rectAndCircle } from '../testFixture'
import type { SketchData, Uv } from '../wire'
import { OffsetTools } from './offset'
import { chainOf, chainOutlines, distanceTo, offsetShape } from './offsetShape'

// Offset (card I3.6): the geometry that previews it, and the tool's pick, pad, drag and send.

/** The fixture's 60 x 48 rectangle and circle, without its construction diagonal (three curves at a corner end a chain). */
function box(): SketchData {
  const sk = rectAndCircle()
  delete sk.entities['e6']
  return sk
}
const near = (a: Uv, b: Uv) => Math.hypot(a[0] - b[0], a[1] - b[1]) < 1e-6

/** A chain of two lines meeting at p2, not closed. */
function open(): SketchData {
  return {
    points: { origin: [0, 0], p1: [0, 0], p2: [10, 0], p3: [10, 10] },
    entities: { a: { type: 'line', p1: 'p1', p2: 'p2' }, b: { type: 'line', p1: 'p2', p2: 'p3' } },
    constraints: [],
  }
}

describe('the chain a pick offsets', () => {
  it('a rectangle side takes the other three with it, closed; a lone circle has no chain', () => {
    const c = chainOf(box(), 'e2')!
    expect(c.closed).toBe(true)
    expect(c.chain.map((l) => l.eid).sort()).toEqual(['e1', 'e2', 'e3', 'e4'])
    expect(chainOf(box(), 'e5')).toBeNull()
    expect(chainOutlines(box(), 'e5')).toHaveLength(1)
    expect(chainOutlines(box(), 'e2')).toHaveLength(4)
  })

  it('an open chain runs from the picked line both ways', () => {
    const c = chainOf(open(), 'b')!
    expect(c.closed).toBe(false)
    expect(c.chain.map((l) => l.eid)).toEqual(['a', 'b'])
  })
})

describe('where the copy lands', () => {
  it('a positive distance goes outward on a closed chain: 2 mm out of the 60 x 48 box makes a 64 x 52 box', () => {
    const s = offsetShape(box(), 'e1', 2, false)!
    const xs = s.outlines.flat().map((p) => p[0])
    const ys = s.outlines.flat().map((p) => p[1])
    expect([Math.min(...xs), Math.max(...xs), Math.min(...ys), Math.max(...ys)].map((v) => Math.round(v * 1e6) / 1e6)).toEqual([-2, 62, -2, 50])
    expect(s.outlines).toHaveLength(4)
  })

  it('a negative distance goes inward; Both sides gives both boxes', () => {
    const inward = offsetShape(box(), 'e1', -2, false)!.outlines.flat()
    expect(Math.min(...inward.map((p) => p[0]))).toBeCloseTo(2)
    expect(offsetShape(box(), 'e1', 2, true)!.outlines).toHaveLength(8)
  })

  it('an open chain goes to the left of its first segment; the handle mark is on the picked curve', () => {
    const s = offsetShape(open(), 'a', 3, false)!
    // a runs +x, so its left is +y; the corner joins the two copies
    expect(near(s.outlines[0]![0]!, [0, 3])).toBe(true)
    expect(near(s.outlines[0]![1]!, [7, 3])).toBe(true)
    expect(near(s.mark, [3.5, 3])).toBe(true)
  })

  it('a circle gets a larger radius with a positive distance, and refuses one that takes the radius away', () => {
    const s = offsetShape(box(), 'e5', 4, false)!
    expect(Math.hypot(s.outlines[0]![0]![0] - 30, s.outlines[0]![0]![1] - 24)).toBeCloseTo(14)
    expect(offsetShape(box(), 'e5', -10, false)).toBeNull()
    expect(offsetShape(box(), 'e5', -4, true)!.outlines).toHaveLength(2)
  })

  it('a distance of zero, a distance the shape cannot take, and a spline give nothing', () => {
    expect(offsetShape(box(), 'e1', 0, false)).toBeNull()
    expect(offsetShape(box(), 'e1', -30, false)).toBeNull()
    const sk = box()
    sk.entities['s'] = { type: 'spline', pts: ['p1', 'p2', 'p3'] }
    expect(offsetShape(sk, 's', 2, false)).toBeNull()
  })
})

describe('the distance a pointer names', () => {
  it('is the signed gap to the curve, in the sign the server takes', () => {
    expect(distanceTo(box(), 'e1', [30, -2])).toBeCloseTo(2)
    expect(distanceTo(box(), 'e1', [30, 3])).toBeCloseTo(-3)
    expect(distanceTo(open(), 'a', [4, 3])).toBeCloseTo(3)
    expect(distanceTo(open(), 'a', [4, -3])).toBeCloseTo(-3)
    expect(distanceTo(box(), 'e5', [30, 40])).toBeCloseTo(6)
  })

  it('round-trips with the copy it draws', () => {
    for (const d of [2, -3, 7.5]) {
      const s = offsetShape(box(), 'e2', d, false)!
      expect(distanceTo(box(), 'e2', s.mark)).toBeCloseTo(d, 5)
    }
  })
})

function rig() {
  const sent: Record<string, unknown>[] = []
  const listeners = new Set<(m: Record<string, unknown>) => void>()
  const transport: SketchTransport = {
    send: (m) => (sent.push(m), true),
    onSketch: (l) => (listeners.add(l), () => listeners.delete(l)),
    onHello: () => () => {},
  }
  const store = new SketchStore(transport)
  const pads = { opened: 0, closed: 0 }
  const tool = new OffsetTools({ sketch: store, transport, openPad: () => pads.opened++, closePad: () => pads.closed++ })
  tool.attach()
  const say = (m: Record<string, unknown>) => listeners.forEach((l) => l(m))
  say(openedMessage(box()))
  store.chooseTool('offset')
  return { store, tool, sent, say, pads }
}

describe('the Offset tool', () => {
  it('Aim highlights the chain; a Commit on a curve picks it, opens the pad and shows the copy', () => {
    const r = rig()
    expect(r.tool.getState().on).toBe(true)
    r.store.aimTools({ kind: 'entity', id: 'e2' }, null, 'pen')
    expect(r.store.getState().preview).toMatchObject({ kind: 'offset', copies: [] })
    expect((r.store.getState().preview as { chain: readonly unknown[] }).chain).toHaveLength(4)
    expect(r.store.commitTools({ kind: 'entity', id: 'e2' }, null, 'pen')).toBe(true)
    expect(r.pads.opened).toBe(1)
    const s = r.tool.getState()
    expect(s.entity).toBe('e2')
    expect(s.distance).toBe(5)
    expect(s.pad?.value).toBe('5 mm')
    expect((r.store.getState().preview as { copies: readonly unknown[] }).copies).toHaveLength(4)
    expect(r.tool.mark()).not.toBeNull()
  })

  it('a spline or a point is refused in words, and nothing is picked', () => {
    const r = rig()
    r.say({ ...openedMessage({ ...box(), entities: { ...box().entities, sp: { type: 'spline', pts: ['p1', 'p2', 'p3'] } } }), type: 'sketch.changed' })
    r.store.commitTools({ kind: 'entity', id: 'sp' }, null, 'pen')
    expect(r.tool.getState().entity).toBeNull()
    expect(r.tool.getState().hint).toMatch(/lines, arcs and circles/)
    r.store.commitTools(null, null, 'pen')
    expect(r.pads.opened).toBe(0)
  })

  it('the handle drags the distance in steps of 0.1 and the pad shows it when the handle is let go', () => {
    const r = rig()
    r.store.commitTools({ kind: 'entity', id: 'e1' }, null, 'pen')
    r.tool.dragTo([30, -2.04])
    expect(r.tool.getState().distance).toBeCloseTo(2)
    expect(r.tool.getState().dragging).toBe(true)
    // a drag onto the curve (distance 0) or past what the shape takes leaves the copy where it was
    r.tool.dragTo([30, 0])
    r.tool.dragTo([30, 80])
    expect(r.tool.getState().distance).toBeCloseTo(2)
    const seq = r.tool.getState().pad!.seq
    r.tool.dragEnd()
    expect(r.tool.getState().pad).toMatchObject({ value: '2 mm', seq: seq + 1 })
    expect(r.tool.getState().dragging).toBe(false)
  })

  it('Enter sends sketch.offset with the typed distance and Both sides; the made reply lets the pick go and the tool stays on', () => {
    const r = rig()
    r.store.commitTools({ kind: 'entity', id: 'e1' }, null, 'pen')
    r.tool.setBoth(true)
    r.tool.padChange('2')
    expect((r.store.getState().preview as { copies: readonly unknown[] }).copies).toHaveLength(8)
    r.tool.padCommit('2')
    expect(r.sent.filter((m) => m['type'] === 'sketch.offset')).toEqual([{ type: 'sketch.offset', entity: 'e1', distance: 2, both: true }])
    r.say({ ...openedMessage(box()), type: 'sketch.changed', made: { entities: ['n1'], constraint: 'k9' } })
    expect(r.tool.getState().pad).toBeNull()
    expect(r.tool.getState().entity).toBeNull()
    expect(r.pads.closed).toBe(1)
    expect(r.store.getState().tool).toBe('offset')
    expect(r.store.getState().preview).toBeNull()
  })

  it('left as it opened, Enter sends the number the preview shows; a refusal stays on the pad in the server\'s words', () => {
    const r = rig()
    r.store.commitTools({ kind: 'entity', id: 'e1' }, null, 'pen')
    r.tool.padCommit('5 mm')
    expect(r.sent.find((m) => m['type'] === 'sketch.offset')).toEqual({ type: 'sketch.offset', entity: 'e1', distance: 5, both: false })
    r.say({ type: 'error', for: 'sketch.offset', message: 'Offset is too large for this shape' })
    expect(r.tool.getState().pad).toMatchObject({ pending: false, error: 'Offset is too large for this shape' })
    expect(r.tool.getState().entity).toBe('e1')
  })

  it('Esc lets the pick go; leaving the tool clears the preview and closes the pad', () => {
    const r = rig()
    r.store.commitTools({ kind: 'entity', id: 'e1' }, null, 'pen')
    expect(r.store.escapeTools()).toBe(true)
    expect(r.tool.getState()).toMatchObject({ entity: null, pad: null })
    expect(r.store.escapeTools()).toBe(false)
    r.store.commitTools({ kind: 'entity', id: 'e1' }, null, 'pen')
    r.store.chooseTool('line')
    expect(r.tool.getState().on).toBe(false)
    expect(r.store.getState().preview).toBeNull()
    expect(r.pads.closed).toBeGreaterThan(0)
  })
})
