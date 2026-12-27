import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { PointerModule, TAP_SLOP } from '../input/pointer'
import { SelectionStore } from '../selection/store'
import { STANDARD_VIEWS, ViewCamera } from '../viewport/camera'
import { decodeOutputs, isAssembly } from '../wire'
import type { AssemblyOutputs } from '../wire'
import { GizmoController, MAX_TYPED_TURN, centreOf, hitHandle, layoutOf, parseTyped, readoutText } from './gizmo'
import type { DragSender, GizmoShape } from './gizmo'
import { instanceItem } from './select'
import { makeDragSender } from './useAssembly'

function hinge(): AssemblyOutputs {
  const b = readFileSync(resolve(process.cwd(), 'fixtures', 'hinge.assembly.fsw'))
  const out = decodeOutputs(b.buffer.slice(b.byteOffset, b.byteOffset + b.byteLength) as ArrayBuffer)
  if (!isAssembly(out)) throw new Error('the fixture is not an Assembly')
  return out
}

interface Sent {
  op: string
  instance?: string
  T?: number[][]
}

/**
 * A ring's drag is measured from where the pointer leaves a tap's reach of the press (FS-78). Leaving it straight out
 * from the ring's centre keeps the angle the press had, so the turn that follows is counted from the press's angle.
 */
function leave(gizmo: GizmoController, p: { x: number; y: number; pressure: number; pointerId: number }, centre: { x: number; y: number }): void {
  const d = Math.hypot(p.x - centre.x, p.y - centre.y)
  gizmo.move({ ...p, x: p.x + ((p.x - centre.x) / d) * (TAP_SLOP + 1), y: p.y + ((p.y - centre.y) / d) * (TAP_SLOP + 1) })
}

function rig(select: string) {
  const outputs = hinge()
  const view = new ViewCamera()
  view.resize(800, 600)
  view.setBack(STANDARD_VIEWS.front)
  view.scale = 0.5
  view.target.set(0, 0, 0)
  const selection = new SelectionStore()
  const inst = outputs.instances.find((i) => i.id === select)!
  selection.set([instanceItem(inst.id, inst.part)])
  const sent: Sent[] = []
  let typed: number | null = null
  const sender: DragSender = {
    disabled: false,
    begin: (instance) => void sent.push({ op: 'move_begin', instance }),
    move: (T, how) => {
      typed = how?.amount?.value ?? null
      sent.push({ op: 'move_to', T, ...(how?.amount ? { amount: how.amount } : {}) })
    },
    end: async () => void sent.push({ op: 'move_end' }),
    // (this stand-in for the server lets every typed amount through whole)
    travel: () => typed,
    cancel: async () => {},
    listen: () => {},
  }
  let shape: GizmoShape | null = null
  const gizmo = new GizmoController(view, selection, (s) => (shape = s))
  gizmo.setSender(sender)
  gizmo.setOutputs(outputs)
  return { outputs, view, selection, sent, gizmo, shape: () => shape }
}

describe('the gizmo of an Assembly instance', () => {
  it('shows three arrows and three rings on a free instance, and nothing on a fixed one', () => {
    const free = rig('I2')
    const s = free.shape()!
    expect(s.instance).toBe('I2')
    expect(s.axes.filter((a) => a.move && a.turn).length).toBeGreaterThanOrEqual(2)
    const fixed = rig('I1')
    expect(fixed.outputs.instances.find((i) => i.id === 'I1')!.fixed).toBe(true)
    expect(fixed.shape()).toBeNull()
    // a press where its handles would be takes nothing
    expect(fixed.gizmo.press({ x: 400, y: 300, pressure: 1, pointerId: 1 }, 'touch')).toBe(false)
  })

  it('shows none when no sender is allowed (a read-only Document)', () => {
    const r = rig('I2')
    r.gizmo.setSender({ disabled: true, begin() {}, move() {}, async end() {}, async cancel() {}, travel: () => null, listen() {} })
    expect(r.shape()).toBeNull()
  })
})

describe('dragging the X arrow handle', () => {
  let canvas: HTMLCanvasElement
  let module: PointerModule
  beforeEach(() => {
    canvas = document.createElement('canvas')
    canvas.setPointerCapture = (() => {}) as typeof canvas.setPointerCapture
    document.body.append(canvas)
  })
  afterEach(() => {
    module.dispose()
    canvas.remove()
  })

  it.each(['touch', 'pen', 'mouse'] as const)('with a %s sends move_begin, move_to along X only, then move_end, and does not turn the view', async (type) => {
    const r = rig('I2')
    const orbit = vi.spyOn(r.view, 'orbit')
    const host = { view: r.view, pickPoint: () => null, modelCentre: () => r.view.target, fit: vi.fn(), requestRender: vi.fn() }
    module = new PointerModule(canvas, host as never)
    module.setHandleHandler(r.gizmo)
    const x = r.shape()!.axes[0]!
    expect(x.move && x.dir).toBeTruthy()
    const from = x.move!
    const fire = (t: string, p: { x: number; y: number }) =>
      canvas.dispatchEvent(new PointerEvent(t, { bubbles: true, cancelable: true, pointerId: 7, pointerType: type, button: 0, clientX: p.x, clientY: p.y }))
    // (pressed a tap's reach short of where the drag is counted from: a handle's drag is measured from where the pointer leaves that reach)
    fire('pointerdown', { x: from.x - x.dir!.x * 10, y: from.y - x.dir!.y * 10 })
    for (let k = 1; k <= 4; k++) fire('pointermove', { x: from.x + x.dir!.x * 10 * k, y: from.y + x.dir!.y * 10 * k })
    fire('pointerup', { x: from.x + x.dir!.x * 40, y: from.y + x.dir!.y * 40 })
    expect(r.sent[0]).toEqual({ op: 'move_begin', instance: 'I2' })
    expect(r.sent.at(-1)).toEqual({ op: 'move_end' })
    const moves = r.sent.filter((s) => s.op === 'move_to')
    expect(moves.length).toBeGreaterThanOrEqual(2)
    for (const m of moves) {
      const T = m.T!
      expect(Math.abs(T[1]![3]!)).toBeLessThan(1e-9)
      expect(Math.abs(T[2]![3]!)).toBeLessThan(1e-9)
      for (let i = 0; i < 3; i++) for (let j = 0; j < 3; j++) expect(T[i]![j]).toBeCloseTo(i === j ? 1 : 0, 9)
    }
    // 40 px at 0.5 mm per px is 20 mm along the instance's X axis, and it grows with the drag
    const xs = moves.map((m) => m.T![0]![3]!)
    expect(Math.abs(xs.at(-1)!)).toBeGreaterThan(0)
    expect(Math.abs(Math.hypot(...[0, 1, 2].map((i) => moves.at(-1)!.T![i]![3]!)))).toBeCloseTo(20, 1)
    for (let i = 1; i < xs.length; i++) expect(Math.abs(xs[i]!)).toBeGreaterThanOrEqual(Math.abs(xs[i - 1]!) - 1e-9)
    expect(orbit).not.toHaveBeenCalled()
    expect(r.gizmo.readout()?.kind).toBe('move')
  })

  it('a press away from every handle still orbits and sends nothing', () => {
    const r = rig('I2')
    const orbit = vi.spyOn(r.view, 'orbit')
    const host = { view: r.view, pickPoint: () => null, modelCentre: () => r.view.target, fit: vi.fn(), requestRender: vi.fn() }
    module = new PointerModule(canvas, host as never)
    module.setHandleHandler(r.gizmo)
    const fire = (t: string, x: number, y: number) =>
      canvas.dispatchEvent(new PointerEvent(t, { bubbles: true, cancelable: true, pointerId: 3, pointerType: 'touch', clientX: x, clientY: y }))
    fire('pointerdown', 20, 20)
    fire('pointermove', 60, 40)
    fire('pointerup', 60, 40)
    expect(orbit).toHaveBeenCalled()
    expect(r.sent).toEqual([])
  })
})

describe('turning by a ring', () => {
  it('sends a rotation about the instance axis through its origin, with the angle as the value', () => {
    const r = rig('I2')
    const s = r.shape()!
    const ring = s.axes.find((a) => a.turn && a.axis === 2) ?? s.axes.find((a) => a.turn)!
    const p = { x: ring.turn!.x, y: ring.turn!.y, pressure: 1, pointerId: 1 }
    expect(hitHandle(s, p, 'touch')).toEqual({ kind: 'turn', axis: ring.axis })
    expect(r.gizmo.press(p, 'touch')).toBe(true)
    // swing the finger a quarter turn about the origin
    const dx = p.x - s.origin.x
    const dy = p.y - s.origin.y
    leave(r.gizmo, p, s.origin)
    r.gizmo.release({ ...p, x: s.origin.x - dy, y: s.origin.y + dx })
    const moves = r.sent.filter((m) => m.op === 'move_to')
    const T = moves.at(-1)!.T!
    // a rigid turn: orthonormal, with the origin of the instance where it was
    const o = layoutOf(r.view, r.outputs.instances.find((i) => i.id === 'I2')!.T, centreOf(r.outputs.parts[r.outputs.instances.find((i) => i.id === 'I2')!.part!])).origin
    expect(o.x).toBeCloseTo(s.origin.x, 6)
    expect(T[0]![0]! ** 2 + T[1]![0]! ** 2 + T[2]![0]! ** 2).toBeCloseTo(1, 9)
    expect(Math.abs(r.gizmo.readout()!.value)).toBeCloseTo(90, 1)
    expect(readoutText('turn', 90)).toBe('90°')
  })
})

describe('turning a ring past half a turn', () => {
  it('keeps counting through 180 degrees, both ways, with no jump back', () => {
    for (const way of [1, -1]) {
      const r = rig('I2')
      const s = r.shape()!
      const ring = s.axes.find((a) => a.turn && a.axis === 2) ?? s.axes.find((a) => a.turn)!
      const p = { x: ring.turn!.x, y: ring.turn!.y, pressure: 1, pointerId: 1 }
      expect(r.gizmo.press(p, 'touch')).toBe(true)
      const dx = p.x - s.origin.x
      const dy = p.y - s.origin.y
      leave(r.gizmo, p, s.origin)
      const values: number[] = []
      // a turn and a half about the gizmo's origin, in 30 degree steps
      for (let k = 1; k <= 18; k++) {
        const a = (way * k * Math.PI) / 6
        r.gizmo.move({ ...p, x: s.origin.x + dx * Math.cos(a) - dy * Math.sin(a), y: s.origin.y + dx * Math.sin(a) + dy * Math.cos(a) })
        values.push(r.gizmo.readout()!.value)
      }
      const sign = Math.sign(values[0]!)
      values.forEach((v, i) => expect(v * sign).toBeCloseTo(30 * (i + 1), 6))
      // the part is where a turn and a half puts it: half a turn from the start
      const T = r.sent.filter((m) => m.op === 'move_to').at(-1)!.T!
      expect(T[0]![0]! + T[1]![1]! + T[2]![2]!).toBeCloseTo(-1, 6)
    }
  })

  it('a typed angle after a turn past 180 moves by the difference from the counted angle', async () => {
    const r = rig('I2')
    const s = r.shape()!
    const ring = s.axes.find((a) => a.turn && a.axis === 2) ?? s.axes.find((a) => a.turn)!
    const p = { x: ring.turn!.x, y: ring.turn!.y, pressure: 1, pointerId: 1 }
    r.gizmo.press(p, 'touch')
    const dx = p.x - s.origin.x
    const dy = p.y - s.origin.y
    leave(r.gizmo, p, s.origin)
    for (let k = 1; k <= 9; k++) {
      const a = (k * Math.PI) / 6
      r.gizmo.move({ ...p, x: s.origin.x + dx * Math.cos(a) - dy * Math.sin(a), y: s.origin.y + dx * Math.sin(a) + dy * Math.cos(a) })
    }
    r.gizmo.release({ ...p, x: s.origin.x + dy, y: s.origin.y - dx })
    const shown = r.gizmo.readout()!.value
    expect(Math.abs(shown)).toBeCloseTo(270, 6)
    r.sent.length = 0
    await r.gizmo.typed(shown + Math.sign(shown) * 10)
    // ten degrees more, not 370 the other way: the trace of a 10 degree turn is 1 + 2 cos 10
    const T = r.sent[1]!.T!
    expect(T[0]![0]! + T[1]![1]! + T[2]![2]!).toBeCloseTo(1 + 2 * Math.cos((10 * Math.PI) / 180), 6)
  })
})

describe('a typed value', () => {
  it('reads a distance with its unit and an angle in degrees or radians', () => {
    expect(parseTyped('12.5 mm', 'move')).toBe(12.5)
    expect(parseTyped('1 in', 'move')).toBeCloseTo(25.4, 9)
    expect(parseTyped('-2cm', 'move')).toBe(-20)
    expect(parseTyped('30 deg', 'turn')).toBe(30)
    expect(parseTyped('45°', 'turn')).toBe(45)
    expect(parseTyped(`${Math.PI} rad`, 'turn')).toBeCloseTo(180, 9)
    expect(parseTyped('abc', 'move')).toBeNull()
    expect(parseTyped('3 deg', 'move')).toBeNull()
    expect(parseTyped('2 +', 'move')).toBeNull()
  })

  it('moves by the difference from what the drag showed', async () => {
    const r = rig('I2')
    const s = r.shape()!
    const x = s.axes[0]!
    r.gizmo.press({ x: x.move!.x, y: x.move!.y, pressure: 1, pointerId: 1 }, 'touch')
    r.gizmo.release({ x: x.move!.x + x.dir!.x * 20, y: x.move!.y + x.dir!.y * 20, pressure: 1, pointerId: 1 })
    const shown = r.gizmo.readout()!.value
    r.sent.length = 0
    await r.gizmo.typed(50)
    expect(r.sent.map((m) => m.op)).toEqual(['move_begin', 'move_to', 'move_end'])
    const T = r.sent[1]!.T!
    expect(Math.hypot(T[0]![3]!, T[1]![3]!, T[2]![3]!)).toBeCloseTo(Math.abs(50 - shown), 6)
    expect(r.gizmo.readout()!.value).toBe(50)
  })
})

describe('a tap on a handle (FS-78)', () => {
  it('sends nothing: a press that never moved is no drag', async () => {
    const r = rig('I2')
    const posted: Record<string, unknown>[] = []
    r.gizmo.setSender(makeDragSender(async (edit) => void posted.push(edit), () => {}, false))
    const a = r.gizmo.current()!.axes[0]!
    const at = { x: a.move!.x, y: a.move!.y, pressure: 1, pointerId: 1 }
    expect(r.gizmo.press(at, 'touch')).toBe(true)
    r.gizmo.release(at)
    await new Promise((res) => setTimeout(res, 0))
    expect(posted).toEqual([])
    // a finger that drifts while it taps (within the pointer's tap slop) is still a tap: the part does not move by the drift
    for (const [dx, dy] of [[1, 0], [0, -4], [6, 6], [TAP_SLOP, 0]] as const) {
      expect(r.gizmo.press(at, 'touch')).toBe(true)
      r.gizmo.move({ ...at, x: at.x + dx / 2, y: at.y + dy / 2 })
      r.gizmo.release({ ...at, x: at.x + dx, y: at.y + dy })
      await new Promise((res) => setTimeout(res, 0))
      expect(posted).toEqual([])
    }
    // past the slop it is a drag, sent whole, measured from where it was pressed
    expect(r.gizmo.press(at, 'touch')).toBe(true)
    r.gizmo.release({ ...at, x: at.x + TAP_SLOP + 2 })
    await new Promise((res) => setTimeout(res, 0))
    expect(posted.map((e) => e['op'])).toEqual(['move_begin', 'move_end'])
    // and once it is a drag, coming back near the press point is a move like any other
    posted.length = 0
    expect(r.gizmo.press(at, 'touch')).toBe(true)
    r.gizmo.move({ ...at, x: at.x + 40 })
    r.gizmo.release({ ...at, x: at.x + 2 })
    await new Promise((res) => setTimeout(res, 0))
    expect(posted.map((e) => e['op'])).toEqual(['move_begin', 'move_to', 'move_end'])
  })

  it('a typed value goes to the server as the amount it is, and the readout is what the server says was done', async () => {
    const r = rig('I2')
    const posted: Record<string, unknown>[] = []
    // the server as a hinge with a limit 200 degrees on: it reports how much of each typed turn it let through
    let room = 200
    const post = async (edit: Record<string, unknown>) => {
      posted.push(edit)
      const turn = edit['turn'] as { angle: number } | undefined
      if (!turn) return {}
      const went = Math.max(Math.min(turn.angle, room), room - 200)
      room -= went
      return { travel: went }
    }
    r.gizmo.setSender(makeDragSender(post, () => {}, false))
    const s = r.gizmo.current()!
    const ring = s.axes.find((a) => a.turn)!
    const at = { x: ring.turn!.x, y: ring.turn!.y, pressure: 1, pointerId: 1 }
    r.gizmo.press(at, 'touch')
    leave(r.gizmo, at, s.origin)
    r.gizmo.release({ ...at, x: at.x + (at.x - s.origin.x) * 0.2, y: at.y + (at.y - s.origin.y) * 0.2 })
    await new Promise((res) => setTimeout(res, 0))
    expect(r.gizmo.readout()!.value).toBeCloseTo(0, 9)
    posted.length = 0
    // 190 of the 200 there is room for: no matrix (it would read as 170 the other way), the signed angle about the axis
    await r.gizmo.typed(190)
    expect(posted.map((e) => e['op'])).toEqual(['move_begin', 'move_end'])
    expect(posted[0]!['T']).toBeUndefined()
    const turn = posted[0]!['turn'] as { axis: number[]; origin: number[]; angle: number }
    expect(turn.angle).toBeCloseTo(190, 9)
    expect(Math.hypot(...turn.axis)).toBeCloseTo(1, 9)
    expect(turn.origin.length).toBe(3)
    expect(r.gizmo.readout()!.value).toBeCloseTo(190, 9)
    // 270 typed next asks for 80 more; the limit lets 10 through, and the readout says where the part is: 200
    await r.gizmo.typed(270)
    expect((posted.at(-2)!['turn'] as { angle: number }).angle).toBeCloseTo(80, 9)
    expect(r.gizmo.readout()!.value).toBeCloseTo(200, 9)
    // back past a full turn the other way: -530 asked from 200, 200 of it done, and the readout is 0, not a multiple of 360 off
    await r.gizmo.typed(-330)
    expect((posted.at(-2)!['turn'] as { angle: number }).angle).toBeCloseTo(-530, 9)
    expect(r.gizmo.readout()!.value).toBeCloseTo(0, 9)
  })

  it('a typed angle more than ten turns from the one shown sends nothing', async () => {
    const r = rig('I2')
    const posted: Record<string, unknown>[] = []
    r.gizmo.setSender(makeDragSender(async (edit) => (posted.push(edit), 'turn' in edit ? { travel: (edit['turn'] as { angle: number }).angle } : {}), () => {}, false))
    const s = r.gizmo.current()!
    const ring = s.axes.find((a) => a.turn)!
    const at = { x: ring.turn!.x, y: ring.turn!.y, pressure: 1, pointerId: 1 }
    r.gizmo.press(at, 'touch')
    leave(r.gizmo, at, s.origin)
    r.gizmo.release({ ...at, x: at.x + (at.x - s.origin.x) * 0.2, y: at.y + (at.y - s.origin.y) * 0.2 })
    await new Promise((res) => setTimeout(res, 0))
    posted.length = 0
    await r.gizmo.typed(1e9)
    await r.gizmo.typed(-MAX_TYPED_TURN - 0.5)
    expect(posted).toEqual([])
    expect(r.gizmo.readout()!.value).toBeCloseTo(0, 9)
    // ten turns exactly is sent, and shown
    await r.gizmo.typed(MAX_TYPED_TURN)
    expect((posted[0]!['turn'] as { angle: number }).angle).toBe(MAX_TYPED_TURN)
    expect(r.gizmo.readout()!.value).toBeCloseTo(MAX_TYPED_TURN, 9)
  })

  it('a typed distance goes as a slide along the handle\'s axis', async () => {
    const r = rig('I2')
    const posted: Record<string, unknown>[] = []
    r.gizmo.setSender(makeDragSender(async (edit) => (posted.push(edit), 'slide' in edit ? { travel: 12 } : {}), () => {}, false))
    const a = r.gizmo.current()!.axes[0]!
    const at = { x: a.move!.x, y: a.move!.y, pressure: 1, pointerId: 1 }
    r.gizmo.press(at, 'touch')
    r.gizmo.release({ ...at, x: at.x + a.dir!.x * 30, y: at.y + a.dir!.y * 30 })
    await new Promise((res) => setTimeout(res, 0))
    const shown = r.gizmo.readout()!.value
    posted.length = 0
    await r.gizmo.typed(shown + 40)
    const slide = posted[0]!['slide'] as { axis: number[]; distance: number }
    expect(slide.distance).toBeCloseTo(40, 9)
    expect(posted[0]!['T']).toBeUndefined()
    // a limit stopped it 12 mm on: that is what is shown
    expect(r.gizmo.readout()!.value).toBeCloseTo(shown + 12, 9)
  })

  it('a handle\'s drag is measured from where the pointer left the tap slop, not from the press', async () => {
    const r = rig('I2')
    const a = r.shape()!.axes[0]!
    const at = (px: number) => ({ x: a.move!.x + a.dir!.x * px, y: a.move!.y + a.dir!.y * px, pressure: 1, pointerId: 1 })
    r.gizmo.press(at(0), 'pen')
    r.gizmo.move(at(TAP_SLOP + 2))
    // 2 px past the slop at 0.5 mm per px: the part goes 1 mm, not the 6 mm the pointer is from the press
    const mm = (T: number[][]) => Math.hypot(T[0]![3]!, T[1]![3]!, T[2]![3]!)
    expect(mm(r.sent.at(-1)!.T!)).toBeCloseTo(1, 6)
    expect(r.gizmo.readout()!.value).toBeCloseTo(1, 6)
    r.gizmo.move(at(TAP_SLOP + 20))
    expect(mm(r.sent.at(-1)!.T!)).toBeCloseTo(10, 6)
    // back at the press point it is 5 mm the other way: the slop is not a dead zone once the drag is on
    r.gizmo.release(at(0))
    expect(mm(r.sent.at(-2)!.T!)).toBeCloseTo(5, 6)
    expect(r.gizmo.readout()!.value).toBeCloseTo(-5, 6)
  })
})

describe('the drag sender', () => {
  it("hands the listener move_end's reply: where the drag ended, with the motion of its last move", async () => {
    const replies: Record<string, unknown> = {
      move_begin: { placements: { I2: [[1]] } },
      move_to: { placements: { I2: [[2]] } },
      move_end: { placements: { I2: [[3]] } },
    }
    const s = makeDragSender(async (edit) => replies[edit['op'] as string], () => {}, false)
    const heard: unknown[] = []
    s.listen((placements, T, current) => heard.push([placements, T, current]))
    s.begin('I2')
    s.move([[10]])
    await new Promise((r) => setTimeout(r, 0))
    s.move([[20]])
    await s.end()
    expect(heard).toEqual([
      [{ I2: [[1]] }, [[10]], true],
      [{ I2: [[2]] }, [[20]], true],
      [{ I2: [[3]] }, [[20]], true],
    ])
  })

  it('sends only the latest move_to while one is in flight, then move_end after the last answer', async () => {
    const posted: Record<string, unknown>[] = []
    const gates: (() => void)[] = []
    const post = (edit: Record<string, unknown>) => {
      posted.push(edit)
      return new Promise<void>((res) => gates.push(res))
    }
    const s = makeDragSender(post, () => {}, false)
    const tick = () => new Promise((r) => setTimeout(r, 0))
    s.begin('I2')
    s.move([[1]])
    s.move([[2]])
    await tick()
    // the first position goes with move_begin, and nothing more before it is answered
    expect(posted).toEqual([{ op: 'move_begin', instance: 'I2', T: [[1]] }])
    gates.shift()!() // move_begin answered
    await tick()
    expect(posted.at(-1)).toEqual({ op: 'move_to', T: [[2]] })
    s.move([[3]])
    s.move([[4]])
    const ended = s.end()
    gates.shift()!() // [[2]] answered
    await tick()
    expect(posted.at(-1)).toEqual({ op: 'move_to', T: [[4]] }) // [[3]] was dropped
    gates.shift()!()
    await tick()
    expect(posted.at(-1)).toEqual({ op: 'move_end' })
    gates.shift()!()
    await ended
  })

  it('reports a refusal once and sends no more moves', async () => {
    const onError = vi.fn()
    let n = 0
    const post = (edit: Record<string, unknown>) => (edit['op'] === 'move_to' && ++n === 1 ? Promise.reject(new Error('no')) : Promise.resolve())
    const s = makeDragSender(post, onError, false)
    s.begin('I2')
    s.move([[1]])
    await new Promise((r) => setTimeout(r, 0))
    s.move([[2]])
    s.move([[3]])
    await s.end()
    expect(onError).toHaveBeenCalledTimes(1)
    expect(n).toBe(1)
  })
})
