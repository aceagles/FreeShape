import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { act, cleanup, render, screen } from '@testing-library/react'
import { afterEach, expect, it } from 'vitest'
import { DimensionTool, dimensionKinds, dimensionSpec, labelPlace } from './dimension'
import type { DimensionType } from './dimension'
import { DimensionPad } from './DimensionPad'
import { SketchStore } from './store'
import type { SketchTransport } from './store'
import { drawSketch } from './draw'
import { layoutSketch } from './layout'
import { pickSketch } from './pick'
import type { Dim } from './draw'
import { openedMessage, rectAndCircle, statusOf } from './testFixture'
import type { SketchConstraint, SketchData, Uv } from './wire'

afterEach(cleanup)

// Card F39: the pad's chooser of what a new dimension measures. The cases file is the one tests/test_dimension_kinds.py
// reads for the server's sketch_ops.dim_spec and dim_kinds, so the client's copy of the inference cannot drift from it.
// Its sketch: e1 the line (0,0)-(60,0), e2 (60,0)-(60,48), e3 (60,48)-(0,48), e7 (10,10)-(50,13), 4.29 degrees off e1.
interface Case {
  a: string
  b: string | null
  pos: Uv | null
  kind: DimensionType | null
  kinds: DimensionType[]
  spec: { type: DimensionType; refs: string[]; value: number } | null
}
const CASES = JSON.parse(readFileSync(resolve(process.cwd(), '../tests/dimension_kinds_cases.json'), 'utf8')) as { sketch: SketchData; cases: Case[] }

function rig(data: SketchData = CASES.sketch) {
  const sent: Record<string, unknown>[] = []
  const listeners = new Set<(m: Record<string, unknown>) => void>()
  const transport: SketchTransport = {
    send: (m) => (sent.push(m), true),
    onSketch: (l) => (listeners.add(l), () => listeners.delete(l)),
    onHello: () => () => {},
  }
  const store = new SketchStore(transport)
  const dock = { opened: 0, closed: 0 }
  const tool = new DimensionTool({ sketch: store, transport, openPad: () => dock.opened++, closePad: () => dock.closed++, now: () => 1000 })
  tool.attach()
  const say = (m: Record<string, unknown>) => act(() => listeners.forEach((l) => l(m)))
  say(openedMessage(data))
  render(<DimensionPad tool={tool} variables={[]} />)
  act(() => tool.setActive(true))
  const tap = (...names: string[]) => names.forEach((n) => act(() => screen.getByRole('button', { name: n }).click()))
  const pick = (id: string, pointer: 'pen' | 'mouse' = 'pen') => act(() => void tool.commit({ kind: id in data.points ? 'point' : 'entity', id }, [0, 0], pointer))
  const place = (uv: Uv, pointer: 'pen' | 'mouse' = 'pen') => act(() => void tool.commit(null, uv, pointer))
  return {
    sent,
    say,
    store,
    tool,
    tap,
    pick,
    place,
    field: () => screen.getByTestId('pad-field').textContent,
    label: () => screen.getByTestId('pad-field').parentElement!.querySelector('.pad-field-label')!.textContent,
    /** The chooser's segments as [name, chosen]; null when the pad shows none. */
    chooser: () => {
      const group = screen.queryByRole('radiogroup', { name: 'Measure' })
      return group === null ? null : [...group.querySelectorAll('[role="radio"]')].map((b) => [b.textContent, b.getAttribute('aria-checked') === 'true'])
    },
    choose: (name: string) => act(() => screen.getByRole('radio', { name }).click()),
    /** The dimension drawn on the view before it is made. */
    preview: () => store.getState().live?.extra?.[0] ?? null,
    /** That dimension as the view lays it out (the measured points, the corner of an angle, where its label sits): what a drag's preview draws. */
    drawn: () => drawnOf(store.getState().live?.extra?.[0] ?? null, data),
  }
}

function drawnOf(c: SketchConstraint | null, data: SketchData = CASES.sketch): Dim | null {
  if (c === null) return null
  const sk = { ...data, constraints: [c] }
  return drawSketch(sk, statusOf(sk)).dims.find((d) => d.id === '__preview') ?? null
}

it('the client and the server agree on the kinds each pair of picks can take, and on the refs and value of each', () => {
  expect(CASES.cases.length).toBeGreaterThan(60)
  for (const c of CASES.cases) {
    const at = `${c.a} ${c.b} ${c.kind} ${JSON.stringify(c.pos)}`
    expect(dimensionKinds(CASES.sketch, c.a, c.b), at).toEqual(c.kinds)
    const got = dimensionSpec(CASES.sketch, c.a, c.b, c.pos, c.kind ?? undefined)
    if (c.spec === null) expect(got, at).toBeNull()
    else {
      expect(got, at).toMatchObject({ type: c.spec.type, refs: c.spec.refs })
      expect(got!.value, at).toBeCloseTo(c.spec.value, 6)
    }
  }
})

it('the valid kinds: three for two points or centres, angle and distance for two lines, one for everything else', () => {
  const sk = CASES.sketch
  expect(dimensionKinds(sk, 'p1', 'p3')).toEqual(['distance', 'hdistance', 'vdistance'])
  expect(dimensionKinds(sk, 'e5', 'e11')).toEqual(['distance', 'hdistance', 'vdistance']) // a circle's centre and a point entity
  expect(dimensionKinds(sk, 'e1', 'e7')).toEqual(['angle', 'distance'])
  expect(dimensionKinds(sk, 'e1', 'e3')).toEqual(['distance']) // parallel
  expect(dimensionKinds(sk, 'p3', 'e1')).toEqual(['distance'])
  expect(dimensionKinds(sk, 'e1', null)).toEqual(['distance'])
  expect(dimensionKinds(sk, 'e5', null)).toEqual(['diameter'])
  expect(dimensionKinds(sk, 'e10', null)).toEqual(['radius'])
  expect(dimensionKinds(sk, 'p1', null)).toEqual([])
})

it('two lines that are not parallel open on Angle; Distance changes the label, the value and the preview, and Enter sends it', () => {
  const r = rig()
  r.pick('e1')
  r.pick('e7')
  r.place([30, 30])
  expect(r.chooser()).toEqual([['Angle', true], ['Distance', false]])
  expect(r.label()).toBe('Angle')
  expect(r.field()).toBe('4.289 deg')
  expect(r.preview()).toMatchObject({ type: 'angle', refs: ['e1', 'e7'], pos: [30, 30] })
  expect(r.drawn()).toMatchObject({ kind: 'angle', text: '4.289°', at: [30, 30] })
  expect(r.drawn()?.dirs).toHaveLength(2)
  r.choose('Distance')
  expect(r.chooser()).toEqual([['Angle', false], ['Distance', true]])
  expect(r.label()).toBe('Distance')
  // the end of the second line farther from the first: p6 at v = 13
  expect(r.field()).toBe('13 mm')
  // the label was tapped off the end of the measured segment (50,13)-(50,0): it goes beside its middle, on the side tapped
  expect(r.preview()).toEqual({ id: '__preview', type: 'distance', refs: ['p6', 'e1'], value: 13, pos: [37, 6.5] })
  // drawn as a drag's preview is: a dimension line from the point to the foot of its perpendicular, the label beside it
  expect(r.drawn()).toMatchObject({ kind: 'length', a: [50, 13], b: [50, 0], text: '13 mm', at: [37, 6.5] })
  expect(r.sent).toEqual([])
  r.tap('Enter')
  // Enter places it where the preview showed it
  expect(r.sent).toEqual([{ type: 'sketch.dimension', picks: ['e1', 'e7'], pos: [37, 6.5], kind: 'distance' }])
  // the answer closes the pad and takes the preview off the view
  r.say({ ...openedMessage(CASES.sketch), type: 'sketch.changed', made: { constraint: 'k9', type: 'distance', value: 13 } })
  expect(r.tool.getState().pad).toBeNull()
  expect(r.preview()).toBeNull()
})

it('a value typed after the kind is chosen goes with it; back on Angle the angle is asked for by name', () => {
  const r = rig()
  r.pick('e1')
  r.pick('e7')
  r.place([30, 30])
  r.choose('Distance')
  r.tap('2', '0')
  r.tap('Enter')
  expect(r.sent).toEqual([{ type: 'sketch.dimension', picks: ['e1', 'e7'], pos: [37, 6.5], kind: 'distance', value: 20 }])
  // a refusal keeps the pad, the chooser and the preview
  r.say({ type: 'error', for: 'sketch.dimension', message: 'dimension.picks: this is already set' })
  expect(screen.getByTestId('dimension-refusal').textContent).toContain('already set')
  expect(r.chooser()).toEqual([['Angle', false], ['Distance', true]])
  expect(r.field()).toBe('20')
  expect(r.preview()).toMatchObject({ type: 'distance', refs: ['p6', 'e1'], pos: [37, 6.5] })
  // choosing again starts on that kind's measure, with the refusal gone
  r.choose('Angle')
  expect(screen.queryByTestId('dimension-refusal')).toBeNull()
  expect(r.field()).toBe('4.289 deg')
  // the angle's label is back where it was tapped
  expect(r.preview()).toMatchObject({ type: 'angle', refs: ['e1', 'e7'], pos: [30, 30] })
  r.tap('Enter')
  expect(r.sent.at(-1)).toEqual({ type: 'sketch.dimension', picks: ['e1', 'e7'], pos: [30, 30], kind: 'angle' })
})

it('two points list Distance, Horizontal and Vertical with the one the label place gives chosen; each can be sent', () => {
  const r = rig()
  r.pick('p1')
  r.pick('p3')
  r.place([30, 70]) // above their box: horizontal, as the desktop's drag gives
  expect(r.chooser()).toEqual([['Distance', false], ['Horizontal', true], ['Vertical', false]])
  expect([r.label(), r.field()]).toEqual(['Horizontal distance', '60 mm'])
  expect(r.preview()).toMatchObject({ type: 'hdistance', refs: ['p1', 'p3'], value: 60, pos: [30, 70] })
  expect(r.drawn()).toMatchObject({ kind: 'hlen', a: [0, 0], b: [60, 48], text: '60 mm', at: [30, 70] })
  r.choose('Vertical')
  expect([r.label(), r.field()]).toEqual(['Vertical distance', '48 mm'])
  // tapped above the box, 22 from it: a vertical distance sits beside the box, as far out, level with its middle
  expect(r.preview()).toMatchObject({ type: 'vdistance', refs: ['p1', 'p3'], value: 48, pos: [82, 24] })
  expect(r.drawn()).toMatchObject({ kind: 'vlen', a: [0, 0], b: [60, 48], text: '48 mm', at: [82, 24] })
  r.choose('Horizontal')
  expect(r.preview()).toMatchObject({ type: 'hdistance', pos: [30, 70] })
  r.choose('Distance')
  expect([r.label(), r.field()]).toEqual(['Distance', '76.837 mm'])
  expect(r.preview()).toMatchObject({ type: 'distance', refs: ['p1', 'p3'], pos: [30, 70] })
  expect(r.drawn()).toMatchObject({ kind: 'length', a: [0, 0], b: [60, 48], text: '76.837 mm', at: [30, 70] })
  r.tap('Enter')
  // the label is above the box, where the server would make it horizontal: the kind says otherwise
  expect(r.sent).toEqual([{ type: 'sketch.dimension', picks: ['p1', 'p3'], pos: [30, 70], kind: 'distance' }])
})

it('picks that take one kind show no chooser and send no kind: a line, parallel lines, a point and a line, a circle', () => {
  for (const [picks, label, shown] of [
    [['e1'], 'Length', '60 mm'],
    [['e1', 'e3'], 'Distance', '48 mm'],
    [['p3', 'e1'], 'Distance', '48 mm'],
    [['e5'], 'Diameter', '20 mm'],
  ] as const) {
    const r = rig()
    picks.forEach((id) => r.pick(id))
    r.place([20, 60])
    expect(r.tool.getState().pad?.mode, picks.join()).toBe('new')
    expect(r.chooser(), picks.join()).toBeNull()
    expect(r.tool.getState().pad?.kinds).toBeUndefined()
    expect([r.label(), r.field()]).toEqual([label, shown])
    // it is still drawn on the view while the pad is open
    expect(r.preview()).toMatchObject({ id: '__preview', pos: [20, 60] })
    r.tap('Enter')
    expect(r.sent).toEqual([{ type: 'sketch.dimension', picks: [...picks], pos: [20, 60] }])
    cleanup()
  }
})

it('Cancel takes the preview off; a kind the pad does not list is ignored', () => {
  const r = rig()
  r.pick('e1')
  r.pick('e7')
  r.place([30, 30])
  act(() => r.tool.setKind('hdistance'))
  expect(r.label()).toBe('Angle')
  expect(r.preview()).toMatchObject({ type: 'angle' })
  r.tap('Cancel')
  expect(r.preview()).toBeNull()
  expect(r.sent).toEqual([])
  act(() => r.tool.setKind('distance'))
  expect(r.tool.getState().pad).toBeNull()
})

it('a placed dimension keeps its kind: the pad of a double tap has no chooser and draws no preview', () => {
  const r = rig(rectAndCircle())
  act(() => void r.tool.doubleTap({ kind: 'dimension', id: 'k3' }))
  expect(r.tool.getState().pad?.mode).toBe('set')
  expect(r.chooser()).toBeNull()
  expect(r.preview()).toBeNull()
  act(() => r.tool.setKind('hdistance'))
  expect(r.label()).toBe('Length')
})

it('Desktop mode with a mouse keeps the inline box as it was: no chooser, no preview under the box, the label place decides', () => {
  const r = rig()
  act(() => r.tool.setDesktop(true))
  r.pick('p1', 'mouse')
  r.pick('p3', 'mouse')
  r.place([30, 70], 'mouse')
  const pad = r.tool.getState().pad
  expect(pad?.inline).toBe(true)
  expect(pad?.label).toBe('Horizontal distance')
  expect(pad?.kinds).toBeUndefined()
  expect(r.preview()).toBeNull()
  act(() => r.tool.padCommit('60 mm'))
  expect(r.sent).toEqual([{ type: 'sketch.dimension', picks: ['p1', 'p3'], pos: [30, 70], kind: 'hdistance' }])
})

it('the label place per kind: where it was tapped when that suits the kind, else the natural side nearest the tap', () => {
  const sk = CASES.sketch
  const place = (a: string, b: string, kind: DimensionType, at: Uv) => labelPlace(sk, dimensionSpec(sk, a, b, at, kind)!, at)
  // p1 (0,0) and p3 (60,48). A plain distance and an angle take any place
  expect(place('p1', 'p3', 'distance', [30, 70])).toEqual([30, 70])
  expect(place('e1', 'e7', 'angle', [200, -90])).toEqual([200, -90])
  // horizontal: above or below the box suits; beside it the label goes above or below, as far out as the tap was
  expect(place('p1', 'p3', 'hdistance', [30, 70])).toEqual([30, 70])
  expect(place('p1', 'p3', 'hdistance', [30, -20])).toEqual([30, -20])
  expect(place('p1', 'p3', 'hdistance', [90, 40])).toEqual([30, 78]) // right of the box by 30, nearer its top: above by 30
  expect(place('p1', 'p3', 'hdistance', [-25, 10])).toEqual([30, -25]) // left by 25, nearer its bottom: below by 25
  expect(place('p1', 'p3', 'hdistance', [90, 70])).toEqual([30, 70]) // off a corner: its height is kept, over the middle
  // inside the box the tap is no distance out: a fifth of the diagonal
  expect(place('p1', 'p3', 'hdistance', [20, 30])[0]).toBe(20)
  expect(place('p1', 'p3', 'hdistance', [20, 30])[1]).toBeCloseTo(48 + 0.2 * Math.hypot(60, 48), 9)
  // vertical: the same with the axes swapped
  expect(place('p1', 'p3', 'vdistance', [90, 24])).toEqual([90, 24])
  expect(place('p1', 'p3', 'vdistance', [30, 70])).toEqual([82, 24])
  expect(place('p1', 'p3', 'vdistance', [10, -20])).toEqual([-20, 24])
  // a point (or the far end of the second line) and a line: beside the measured segment suits. p6 (50,13) to its foot (50,0) on e1
  expect(place('e1', 'e7', 'distance', [58, 4])).toEqual([58, 4])
  expect(place('e1', 'e7', 'distance', [44, 12])).toEqual([44, 12])
  expect(place('e1', 'e7', 'distance', [30, 30])).toEqual([37, 6.5]) // past the end, 20 to the left: left of its middle, by its length at most
  expect(place('e1', 'e7', 'distance', [51, -9])).toEqual([52.6, 6.5]) // 1 to the right: right, by a fifth of its length at least
  expect(place('e1', 'e7', 'distance', [50, 40])).toEqual([52.6, 6.5]) // straight past the end: the side the line runs to
})

// FS-78: two circles (or a circle and an arc) about one centre take the gap between them. In the cases' sketch e5 is the
// circle of radius 10 about c1 (30, 24), e12 the one of radius 4 and e10 an arc of radius 10 about the same centre.
it('two circles about one centre open the pad on the gap between them, drawn along a radius, and Enter sends the picks', () => {
  for (const picks of [['e5', 'e12'], ['e12', 'e5'], ['e12', 'e10']] as const) {
    const r = rig()
    picks.forEach((id) => r.pick(id))
    expect(r.tool.getState().picks.map((p) => p.id), picks.join()).toEqual([...picks])
    r.place([50, 24])
    expect(r.tool.getState().pad?.mode, picks.join()).toBe('new')
    expect(r.chooser()).toBeNull()
    expect([r.label(), r.field()]).toEqual(['Offset', '6 mm'])
    const larger = picks.find((id) => id !== 'e12')!
    expect(r.preview()).toMatchObject({ id: '__preview', type: 'offset', refs: [larger, 'e12'], value: 6, pos: [50, 24] })
    expect(r.drawn()).toMatchObject({ kind: 'gap', a: [30, 24], r: 4, r2: 10, text: '6 mm', at: [50, 24] })
    r.tap('Enter')
    expect(r.sent).toEqual([{ type: 'sketch.dimension', picks: [...picks], pos: [50, 24] }])
    cleanup()
  }
})

it('circles of one size about one centre, and circles apart, still measure centre to centre', () => {
  const sk = CASES.sketch
  expect(dimensionKinds(sk, 'e5', 'e10')).toEqual(['distance', 'hdistance', 'vdistance'])
  const apart: SketchData = { ...sk, points: { ...sk.points, c2: [50, 24] }, entities: { ...sk.entities, e13: { type: 'circle', c: 'c2', r: 3 } } }
  expect(dimensionSpec(apart, 'e5', 'e13', null)).toMatchObject({ type: 'distance', refs: ['c1', 'c2'], value: 20 })
})

it('a placed gap is a line along the radius towards its label from one circle to the other, and its label opens the pad', () => {
  const proj = (uv: Uv) => ({ x: 100 + uv[0] * 4, y: 400 - uv[1] * 4 })
  const gap = (pos?: Uv): SketchConstraint => ({ id: 'k9', type: 'offset', refs: ['e5', 'e12'], value: 6, ...(pos ? { pos } : {}) })
  const laid = (pos?: Uv) => {
    const sk = { ...CASES.sketch, constraints: [gap(pos)] }
    return layoutSketch(drawSketch(sk, statusOf(sk)), proj)
  }
  // the label between the circles: the line is just the gap, an arrow at each circle pointing out of it
  let dim = laid([37, 24]).dims[0]!
  expect(dim.segs).toEqual([[{ x: 236, y: 304 }, { x: 260, y: 304 }]])
  expect(dim.arrows).toEqual([{ tip: { x: 236, y: 304 }, dir: { x: -1, y: -0 } }, { tip: { x: 260, y: 304 }, dir: { x: 1, y: 0 } }])
  expect(dim.label.text).toBe('6 mm')
  // the label outside the larger circle, straight up: the line turns to it and reaches it
  const out = laid([30, 44])
  dim = out.dims[0]!
  expect(dim.segs).toHaveLength(1)
  expect(dim.segs[0]![0]).toEqual({ x: 220, y: 288 })
  expect(dim.segs[0]![1].x).toBeCloseTo(220)
  expect(dim.segs[0]![1].y).toBeCloseTo(224)
  expect(dim.arrows.map((a) => a.tip.y)).toEqual([288, 264])
  expect(pickSketch(out, dim.label.x + dim.label.w / 2, dim.label.y + dim.label.h / 2)).toEqual({ kind: 'dimension', id: 'k9' })
  // never placed (a sketch from the desktop): it is still drawn, the label beyond the larger circle
  dim = laid().dims[0]!
  expect(dim.segs).toHaveLength(1)
  expect(dim.label.x + dim.label.w / 2).toBeGreaterThan(220 + 40 * Math.SQRT1_2)
  // an offset of lines is drawn as a length between them (card I3.14), and no offset has a glyph
  const lines = { ...CASES.sketch, constraints: [{ id: 'k8', type: 'offset', refs: ['e3', 'e1'], value: 48 }] }
  const d = drawSketch(lines, statusOf(lines))
  expect(d.dims.map((x) => [x.id, x.kind, x.text])).toEqual([['k8', 'length', '48 mm']])
  expect(d.glyphs).toEqual([])

  // a double tap on the label opens the pad on the value, and Enter sets it
  const r = rig({ ...CASES.sketch, constraints: [gap([37, 24])] })
  act(() => void r.tool.doubleTap({ kind: 'dimension', id: 'k9' }))
  expect(r.tool.getState().pad?.mode).toBe('set')
  expect([r.label(), r.field()]).toEqual(['Offset', '6 mm'])
})
