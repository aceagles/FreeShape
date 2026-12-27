import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { describe, expect, it } from 'vitest'
import { SelectionStore } from '../selection/store'
import { STANDARD_VIEWS, ViewCamera } from '../viewport/camera'
import { decodeOutputs, isAssembly } from '../wire'
import type { AssemblyOutputs, InstanceFree } from '../wire'
import { GRIP_OFF_AXIS, GizmoController, SWEEP_PX, centreOf, frameOf, hitHandle, layoutFrame, layoutOf, rotationMotion, translationMotion, travelOf } from './gizmo'
import type { DragSender, GizmoShape, LiveDrag } from './gizmo'
import { instanceItem } from './select'

// FS-78: the handles of an instance its mates hold are laid out by what the mates leave it free to do, as the outputs say
// (InstanceEntry.free, from the solver): the ring is a circle on the axis the part really turns about.

type V3 = readonly [number, number, number]
const PIN: V3 = [15, 20, 10] // the hinge's pin on the base, along Z
const Z: V3 = [0, 0, 1]
const REVOLUTE: InstanceFree = { turn: [{ axis: Z, origin: [15, 20, 13] }], slide: [] }
const SLIDER: InstanceFree = { turn: [], slide: [{ axis: Z }] }
const CYLINDRICAL: InstanceFree = { turn: [{ axis: Z, origin: [15, 20, 13] }], slide: [{ axis: [0, 0, -1] }] }
const HELD: InstanceFree = { turn: [], slide: [] }

function hinge(free: InstanceFree | null | undefined): AssemblyOutputs {
  const b = readFileSync(resolve(process.cwd(), 'fixtures', 'hinge.assembly.fsw'))
  const out = decodeOutputs(b.buffer.slice(b.byteOffset, b.byteOffset + b.byteLength) as ArrayBuffer)
  if (!isAssembly(out)) throw new Error('the fixture is not an Assembly')
  return { ...out, instances: out.instances.map((i) => (i.id === 'I2' && free !== undefined ? { ...i, free } : i)) }
}

const mul = (A: readonly (readonly number[])[], B: readonly (readonly number[])[]) =>
  [0, 1, 2, 3].map((i) => [0, 1, 2, 3].map((j) => [0, 1, 2, 3].reduce((s, k) => s + A[i]![k]! * B[k]![j]!, 0)))
const carried = (T: number[][], p: V3): V3 => [0, 1, 2].map((i) => T[i]![0]! * p[0] + T[i]![1]! * p[1] + T[i]![2]! * p[2] + T[i]![3]!) as unknown as V3

function rig(free: InstanceFree | null | undefined, back: keyof typeof STANDARD_VIEWS = 'top', live = false) {
  const outputs = hinge(free)
  const view = new ViewCamera()
  view.resize(800, 600)
  view.setBack(STANDARD_VIEWS[back])
  view.scale = 0.5
  view.target.set(0, 0, 0)
  const selection = new SelectionStore()
  const inst = outputs.instances.find((i) => i.id === 'I2')!
  selection.set([instanceItem(inst.id, inst.part)])
  const sent: number[][][] = []
  const sender: DragSender = { disabled: false, begin: () => {}, move: (T) => void sent.push(T), end: async () => {}, cancel: async () => {}, travel: () => null, listen: () => {} }
  let drawn: number[][] | null = null
  const view3: LiveDrag = { pose: () => drawn, begin: () => {}, motion: () => {}, done: () => {} }
  let shape: GizmoShape | null = null
  const gizmo = new GizmoController(view, selection, (s) => (shape = s), live ? view3 : null)
  gizmo.setSender(sender)
  gizmo.setOutputs(outputs)
  const middle = centreOf(outputs.parts[inst.part!])
  /** The axes that have a handle. */
  const handles = () => shape!.axes.filter((a) => a.move || a.turn)
  return { outputs, inst, view, sent, gizmo, middle, handles, shape: () => shape!, draw: (T: number[][] | null) => ((drawn = T), gizmo.refresh()) }
}
const pt = (p: { x: number; y: number }) => ({ ...p, pressure: 1, pointerId: 1 })

describe('the handles of an instance, by what its mates leave it (FS-78)', () => {
  it('no mate: three arrows and three rings on its own axes at its middle, as before', () => {
    const r = rig(undefined, 'iso')
    const s = r.shape()
    expect(s.axes.length).toBe(3)
    expect(s.axes.every((a) => a.move && a.turn && !a.sweep && a.from === undefined)).toBe(true)
    expect(s.held).toBeUndefined()
    expect(s.axes.map((a) => ({ ...a, colour: undefined }))).toEqual(layoutOf(r.view, r.inst.T, r.middle).axes.map((a) => ({ ...a, colour: undefined })))
    expect(rig(null, 'iso').shape().axes).toEqual(s.axes)
  })

  it('revolute: one handle, on a circle drawn about the pin and square to it; no arrows', () => {
    const r = rig(REVOLUTE)
    const s = r.shape()
    expect(s.axes.length).toBe(3)
    expect(r.handles().length).toBe(1)
    const a = r.handles()[0]!
    // the pin stands along the arm's own Z: the ring takes that axis's name and colour
    expect(a.axis).toBe(2)
    expect(a.move).toBeNull()
    expect(a.tip).toBeNull()
    // the gizmo's origin is on the pin, not at the arm's middle
    const pin = r.view.project([15, 20, 13])
    expect(s.origin.x).toBeCloseTo(pin.x, 6)
    expect(s.origin.y).toBeCloseTo(pin.y, 6)
    // seen along the pin the circle is round, SWEEP_PX across, and the handle is a point of it on the arm's side
    for (const p of a.sweep!) expect(Math.hypot(p.x - pin.x, p.y - pin.y)).toBeCloseTo(SWEEP_PX, 6)
    expect(a.turn).toEqual(a.sweep![0])
    const mid = r.view.project(carried(r.inst.T as number[][], r.middle))
    const towards = Math.hypot(mid.x - pin.x, mid.y - pin.y)
    expect(((a.turn!.x - pin.x) * (mid.x - pin.x) + (a.turn!.y - pin.y) * (mid.y - pin.y)) / (SWEEP_PX * towards)).toBeCloseTo(1, 6)
    expect(hitHandle(s, a.turn!, 'touch')).toEqual({ kind: 'turn', axis: 2 })
    // where an arrow of the arm's own axes used to be there is nothing to take
    expect(hitHandle(s, { x: pin.x + 50, y: pin.y - 2 }, 'touch')).toBeNull()
  })

  it('revolute: dragging the handle round the circle turns the arm about the pin by the angle dragged', () => {
    const r = rig(REVOLUTE)
    const s = r.shape()
    const a = r.handles()[0]!
    const dx = a.turn!.x - s.origin.x
    const dy = a.turn!.y - s.origin.y
    const at = (deg: number) => {
      const t = (deg * Math.PI) / 180
      // counter-clockwise on screen (y runs down), seen from +Z: a positive turn about Z
      return pt({ x: s.origin.x + dx * Math.cos(t) + dy * Math.sin(t), y: s.origin.y - dx * Math.sin(t) + dy * Math.cos(t) })
    }
    expect(r.gizmo.press(at(0), 'touch')).toBe(true)
    // (a drag is measured from where the pointer leaves a tap's reach of the press: straight out from the pin, at the angle pressed)
    r.gizmo.move(pt({ x: s.origin.x + dx * 1.2, y: s.origin.y + dy * 1.2 }))
    for (const deg of [10, 25, 40]) r.gizmo.move(at(deg))
    r.gizmo.release(at(40))
    const T = r.sent.at(-1)!
    const want = rotationMotion(Z, (40 * Math.PI) / 180, PIN)
    T.forEach((row, i) => row.forEach((v, j) => expect(v).toBeCloseTo(want[i]![j]!, 6)))
    // the pin itself does not move
    carried(T, PIN).forEach((v, i) => expect(v).toBeCloseTo(PIN[i]!, 6))
    expect(r.gizmo.readout()!.value).toBeCloseTo(40, 6)
  })

  it('revolute seen from the side: the circle is edge on, and a drag across the pin rolls it', () => {
    const r = rig(REVOLUTE, 'front')
    const a = r.handles()[0]!
    const ys = a.sweep!.map((p) => p.y)
    expect(Math.max(...ys) - Math.min(...ys)).toBeLessThan(1e-6)
    // (pressed a tap's reach short of where the roll is counted from)
    expect(r.gizmo.press(pt({ x: a.turn!.x - 10, y: a.turn!.y }), 'pen')).toBe(true)
    r.gizmo.release(pt({ x: a.turn!.x + 39, y: a.turn!.y }))
    const T = r.sent.at(-1)!
    carried(T, PIN).forEach((v, i) => expect(v).toBeCloseTo(PIN[i]!, 6))
    // 39 px along a circle of 78 px is half a radian
    expect(Math.abs(Math.atan2(T[1]![0]!, T[0]![0]!))).toBeCloseTo(0.5, 6)
  })

  it('a pin through the middle of the part: the circle is about the middle, and still has a handle', () => {
    const r0 = rig(undefined)
    const mid = carried(r0.inst.T as number[][], r0.middle)
    const r = rig({ turn: [{ axis: Z, origin: mid }], slide: [] })
    const a = r.handles()[0]!
    const o = r.view.project(mid)
    expect(Math.hypot(a.turn!.x - o.x, a.turn!.y - o.y)).toBeCloseTo(SWEEP_PX, 6)
    expect(a.sweep!.every((p) => Number.isFinite(p.x) && Number.isFinite(p.y))).toBe(true)
  })

  it('slider: one arrow along the way it slides, and no ring', () => {
    const r = rig(SLIDER, 'front')
    const s = r.shape()
    expect(r.handles().length).toBe(1)
    const a = r.handles()[0]!
    expect([a.axis, a.turn, a.sweep]).toEqual([2, null, undefined])
    expect(hitHandle(s, a.move!, 'touch')).toEqual({ kind: 'move', axis: 2 })
    r.gizmo.press(pt({ x: a.move!.x - a.dir!.x * 10, y: a.move!.y - a.dir!.y * 10 }), 'touch')
    r.gizmo.release(pt({ x: a.move!.x + a.dir!.x * 30, y: a.move!.y + a.dir!.y * 30 }))
    const T = r.sent.at(-1)!
    const want = translationMotion(Z, 15)
    T.forEach((row, i) => row.forEach((v, j) => expect(Math.abs(v)).toBeCloseTo(Math.abs(want[i]![j]!), 6)))
  })

  it('cylindrical: the circle and an arrow share the one axis', () => {
    const r = rig(CYLINDRICAL, 'iso')
    const s = r.shape()
    expect(r.handles().length).toBe(1)
    const a = r.handles()[0]!
    expect(a.axis).toBe(2)
    expect(a.move && a.turn && a.sweep && a.tip).toBeTruthy()
    // the arrow starts on the axis
    expect(a.from).toEqual(s.origin)
  })

  it('held completely: no handles, and the shape says so', () => {
    const r = rig(HELD, 'iso')
    const s = r.shape()
    expect(r.handles()).toEqual([])
    expect(s.held).toBe(true)
    expect(r.gizmo.press(pt(s.origin), 'touch')).toBe(false)
  })

  it('the frame follows the part: the handle goes round with it, the axis stays where it is', () => {
    const r = rig(REVOLUTE)
    const before = frameOf(r.inst.T, r.middle, REVOLUTE)
    const turned = mul(rotationMotion(Z, 1, PIN), r.inst.T)
    const after = frameOf(turned, r.middle, REVOLUTE)
    expect(after.o).toEqual(before.o)
    const g0 = before.slots[0]!.grip!
    const g1 = after.slots[0]!.grip!
    expect(Math.atan2(g0[0] * g1[1] - g0[1] * g1[0], g0[0] * g1[0] + g0[1] * g1[1])).toBeCloseTo(1, 6)
    expect(layoutFrame(r.view, after).origin).toEqual(layoutFrame(r.view, before).origin)
  })
})

describe('review of the free-motion gizmo (FS-78)', () => {
  it('more than three free motions: the six handles on its own axes, none dropped', () => {
    const four: InstanceFree = { turn: [{ axis: Z, origin: [15, 20, 13] }], slide: [{ axis: [1, 0, 0] }, { axis: [0, 1, 0] }, { axis: Z }, { axis: [0.6, 0.8, 0] }] }
    const f = frameOf(hinge(null).instances[1]!.T, [25, 66, 3], four)
    expect(f.free).toBe(false)
    expect(f.slots.map((x) => [x.move, x.turn])).toEqual([[true, true], [true, true], [true, true]])
    // exactly three (a planar mate: two slides and a turn) are all shown
    const three: InstanceFree = { turn: [{ axis: Z, origin: [15, 20, 13] }], slide: [{ axis: [1, 0, 0] }, { axis: [0, 1, 0] }] }
    expect(frameOf(hinge(null).instances[1]!.T, [25, 66, 3], three).slots).toHaveLength(3)
  })

  it('a middle within mesh error of the axis counts as on it: the handle does not jump sides', () => {
    const T = [[1, 0, 0, 0], [0, 1, 0, 0], [0, 0, 1, 0], [0, 0, 0, 1]]
    const on = frameOf(T, [15, 20, 13], REVOLUTE).slots[0]!.grip!
    for (const off of [[0.01, -0.02, 0], [-0.03, 0.01, 0], [0, GRIP_OFF_AXIS * 0.9, 0]] as const) {
      const g = frameOf(T, [15 + off[0], 20 + off[1], 13], REVOLUTE).slots[0]!.grip!
      expect(g[0] * on[0] + g[1] * on[1] + g[2] * on[2]).toBeCloseTo(1, 9)
    }
    // well off the axis the handle is on the middle's side
    const far = frameOf(T, [15, 60, 13], REVOLUTE).slots[0]!.grip!
    expect(far[1]).toBeCloseTo(1, 9)
  })

  it('a value typed while a handle is still held ends that drag before starting its own', () => {
    const outputs = hinge(REVOLUTE)
    const view = new ViewCamera()
    view.resize(800, 600)
    view.setBack(STANDARD_VIEWS.top)
    view.scale = 0.5
    view.target.set(0, 0, 0)
    const selection = new SelectionStore()
    const inst = outputs.instances.find((i) => i.id === 'I2')!
    selection.set([instanceItem(inst.id, inst.part)])
    const calls: string[] = []
    const sender: DragSender = { disabled: false, begin: () => void calls.push('begin'), move: () => void calls.push('move'), end: async () => void calls.push('end'), cancel: async () => {}, travel: () => null, listen: () => {} }
    let shape: GizmoShape | null = null
    const gizmo = new GizmoController(view, selection, (s) => (shape = s), null)
    gizmo.setSender(sender)
    gizmo.setOutputs(outputs)
    const a = shape!.axes.find((x) => x.turn)!
    gizmo.press(pt(a.turn!), 'touch')
    gizmo.move(pt({ x: a.turn!.x + 9, y: a.turn!.y + 9 }))
    void gizmo.typed(30)
    expect(calls).toEqual(['begin', 'move', 'end', 'begin', 'move', 'end'])
  })
})

describe('the readout says what the instance did (FS-78)', () => {
  it('travelOf reads the travel along an axis and the turn about one', () => {
    const T0 = mul(translationMotion([1, 0, 0], 7), rotationMotion([0, 1, 0], 0.4, [1, 2, 3]))
    expect(travelOf(T0, mul(translationMotion([0, 0, 1], 12), T0), 'move', Z, PIN)).toBeCloseTo(12, 9)
    expect(travelOf(T0, mul(rotationMotion(Z, -0.7, PIN), T0), 'turn', Z, PIN)).toBeCloseTo(-0.7, 9)
    expect(travelOf(T0, mul(rotationMotion(Z, 0.7, PIN), T0), 'move', Z, PIN)).toBeCloseTo(0, 9)
  })

  it('shows 0 while a held part has not moved, then the angle it was solved to, not the pointer\'s', () => {
    const r = rig(REVOLUTE, 'top', true)
    const s = r.shape()
    const a = r.handles()[0]!
    const dx = a.turn!.x - s.origin.x
    const dy = a.turn!.y - s.origin.y
    r.gizmo.press(pt(a.turn!), 'touch')
    // the pointer goes a quarter turn round; nothing has been solved yet
    r.gizmo.move(pt({ x: s.origin.x + dy, y: s.origin.y - dx }))
    expect(Math.abs(r.gizmo.readout()!.value)).toBeLessThan(1e-9)
    // the server's answer turns the arm 20 degrees (a limit, say)
    r.draw(mul(rotationMotion(Z, (20 * Math.PI) / 180, PIN), r.inst.T))
    expect(r.gizmo.readout()!.value).toBeCloseTo(20, 6)
    expect(r.shape().readout!.value).toBeCloseTo(20, 6)
  })
})
