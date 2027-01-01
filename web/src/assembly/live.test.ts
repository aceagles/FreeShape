import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { describe, expect, it } from 'vitest'
import { SelectionStore } from '../selection/store'
import { STANDARD_VIEWS, ViewCamera } from '../viewport/camera'
import { decodeOutputs, isAssembly } from '../wire'
import type { AssemblyOutputs } from '../wire'
import { GizmoController, livePose, rotationMotion, translationMotion } from './gizmo'
import type { DragSender, GizmoShape, LiveDrag } from './gizmo'
import { instanceItem } from './select'
import { DragPoses, heldByMates } from './live'
import { AssemblyLoader, makeDragSender } from './useAssembly'

// F17: an Assembly drag shows at once. The dragged instance follows the pointer before the server answers, move_to replies
// bring the solved placements, and the outputs fetched while revisions keep rising are shown, not dropped.

function hinge(): AssemblyOutputs {
  const b = readFileSync(resolve(process.cwd(), 'fixtures', 'hinge.assembly.fsw'))
  const out = decodeOutputs(b.buffer.slice(b.byteOffset, b.byteOffset + b.byteLength) as ArrayBuffer)
  if (!isAssembly(out)) throw new Error('the fixture is not an Assembly')
  return out
}

const close = (A: number[][], B: readonly (readonly number[])[]) => A.forEach((r, i) => r.forEach((v, j) => expect(v).toBeCloseTo(B[i]![j]!, 9)))
const mul = (A: readonly (readonly number[])[], B: readonly (readonly number[])[]) =>
  [0, 1, 2, 3].map((i) => [0, 1, 2, 3].map((j) => [0, 1, 2, 3].reduce((s, k) => s + A[i]![k]! * B[k]![j]!, 0)))
const I = [
  [1, 0, 0, 0],
  [0, 1, 0, 0],
  [0, 0, 1, 0],
  [0, 0, 0, 1],
]

function deferred<T>() {
  let res!: (v: T) => void
  let rej!: (e: unknown) => void
  const promise = new Promise<T>((a, b) => {
    res = a
    rej = b
  })
  return { promise, resolve: res, reject: rej }
}
const flush = async () => {
  for (let i = 0; i < 10; i++) await Promise.resolve()
}

describe('livePose', () => {
  const T0 = mul(translationMotion([0, 0, 1], 7), rotationMotion([0, 1, 0], 0.4, [1, 2, 3]))
  const turn = (deg: number) => rotationMotion([0, 0, 1], (deg * Math.PI) / 180, [5, 0, 0])

  it('before any answer is the rigid motion applied to where the drag began', () => {
    close(livePose(turn(20), I, T0), mul(turn(20), T0))
  })

  it('after an answer the mates allowed, the instance still sits at the motion now applied to where it began', () => {
    close(livePose(turn(35), turn(20), mul(turn(20), T0)), mul(turn(35), T0))
  })

  it('after an answer the mates refused, only the motion not yet answered shows', () => {
    const slide = translationMotion([1, 0, 0], 10)
    close(livePose(slide, slide, T0), T0)
    close(livePose(translationMotion([1, 0, 0], 12), slide, T0), mul(translationMotion([1, 0, 0], 2), T0))
  })
})

describe('the gizmo with a live view', () => {
  function rig() {
    const outputs = hinge()
    const view = new ViewCamera()
    view.resize(800, 600)
    view.setBack(STANDARD_VIEWS.front)
    view.scale = 0.5
    view.target.set(0, 0, 0)
    const selection = new SelectionStore()
    const inst = outputs.instances.find((i) => i.id === 'I2')!
    selection.set([instanceItem(inst.id, inst.part)])
    const calls: string[] = []
    const motions: number[][][] = []
    let drawn: number[][] | null = null
    const live: LiveDrag = {
      pose: (id) => (id === 'I2' ? drawn : null),
      begin: (id) => void calls.push(`begin ${id}`),
      motion: (id, T) => {
        calls.push(`motion ${id}`)
        motions.push(T)
        drawn = mul(T, inst.T)
      },
      done: () => void calls.push('done'),
    }
    const end = deferred<void>()
    const sender: DragSender = {
      disabled: false,
      begin: () => void calls.push('send begin'),
      move: () => void calls.push('send move'),
      end: () => (calls.push('send end'), end.promise),
      cancel: async () => {}, travel: () => null, listen: () => {},
    }
    let shape: GizmoShape | null = null
    const gizmo = new GizmoController(view, selection, (s) => (shape = s), live)
    gizmo.setSender(sender)
    gizmo.setOutputs(outputs)
    return { gizmo, calls, motions, end, shape: () => shape }
  }

  it('hands every pointer move to the view before the server has answered, and says done once it has', async () => {
    const r = rig()
    const x = r.shape()!.axes[0]!
    const from = x.move!
    const at = (k: number) => ({ x: from.x + x.dir!.x * 10 * k, y: from.y + x.dir!.y * 10 * k, pressure: 1, pointerId: 1 })
    // (pressed a tap's reach short of where the drag is counted from: a handle's drag is measured from where the pointer leaves that reach)
    expect(r.gizmo.press(at(-1), 'mouse')).toBe(true)
    r.gizmo.move(at(1.5))
    r.gizmo.move(at(2))
    expect(r.calls).toEqual(['begin I2', 'send begin', 'motion I2', 'send move', 'motion I2', 'send move'])
    // 20 px at 0.5 mm per px: the instance is drawn 10 mm along its X axis already
    expect(Math.hypot(r.motions[1]![0]![3]!, r.motions[1]![1]![3]!, r.motions[1]![2]![3]!)).toBeCloseTo(10, 6)
    r.gizmo.release(at(2))
    expect(r.calls.at(-1)).toBe('send end')
    r.end.resolve()
    await flush()
    expect(r.calls.at(-1)).toBe('done')
  })

  it('draws the gizmo where the instance is drawn, so it moves with the drag', () => {
    const r = rig()
    const before = r.shape()!.origin
    const x = r.shape()!.axes[0]!
    const from = x.move!
    r.gizmo.press({ x: from.x - x.dir!.x * 10, y: from.y - x.dir!.y * 10, pressure: 1, pointerId: 1 }, 'mouse')
    r.gizmo.move({ x: from.x + x.dir!.x * 40, y: from.y + x.dir!.y * 40, pressure: 1, pointerId: 1 })
    const after = r.shape()!.origin
    expect(Math.hypot(after.x - before.x, after.y - before.y)).toBeCloseTo(40, 3)
  })
})

// FS-78: an instance its mates hold is never drawn off them. The real gizmo, drag sender and DragPoses run against a
// stand-in server whose every answer lies on the mate (tests/test_assembly_drag_held_served.py shows the real one's do);
// answers are held back so that the poses drawn between a pointer move and its answer are seen too.
describe('a drag of an instance its mates hold (FS-78)', () => {
  type M = readonly (readonly number[])[]
  const inv = (A: M) => {
    const R = [0, 1, 2].map((i) => [0, 1, 2].map((j) => A[j]![i]!))
    const t = [0, 1, 2].map((i) => -(R[i]![0]! * A[0]![3]! + R[i]![1]! * A[1]![3]! + R[i]![2]! * A[2]![3]!))
    return [[...R[0]!, t[0]!], [...R[1]!, t[1]!], [...R[2]!, t[2]!], [0, 0, 0, 1]]
  }
  const apply = (A: M, p: readonly number[], w: 0 | 1) => [0, 1, 2].map((i) => A[i]![0]! * p[0]! + A[i]![1]! * p[1]! + A[i]![2]! * p[2]! + A[i]![3]! * w)
  const dotv = (a: readonly number[], b: readonly number[]) => a[0]! * b[0]! + a[1]! * b[1]! + a[2]! * b[2]!
  const farthest = (A: M, B: M) => Math.max(...A.flatMap((r, i) => r.map((v, j) => Math.abs(v - B[i]![j]!))))

  /** The hinge with its leaf (I2) joined to the fixed base by `type` (the fixture's revolute, or the same ends as a slider), or by nothing. */
  function rig(type: 'revolute' | 'slider' | null) {
    const base = hinge()
    const outputs: AssemblyOutputs = { ...base, mates: type === null ? [] : base.mates.map((m) => (m.id === 'M5' ? { ...m, type } : m)) }
    const m = base.mates.find((x) => x.id === 'M5')!
    expect([m.type, m.a, m.b]).toEqual(['revolute', 'I1', 'I2'])
    const pin = m.ends[0]!
    const mine = m.ends[1]!
    const inst = outputs.instances.find((i) => i.id === 'I2')!
    const start = inst.T.map((r) => [...r])
    const view = new ViewCamera()
    view.resize(800, 600)
    view.setBack(STANDARD_VIEWS.front)
    view.scale = 0.5
    view.target.set(0, 0, 0)
    const selection = new SelectionStore()
    selection.set([instanceItem(inst.id, inst.part)])

    // the mate's own measure of placement P: how far the leaf's connector is off the pin (mm; a slider's travel along
    // the axis is free) and how far the leaf has turned in a way the mate forbids (radians)
    const residual = (P: M) => {
      const D = mul(P, inv(start))
      const gap = apply(D, mine.o, 1).map((v, i) => v - pin.o[i]!)
      const along = dotv(gap, pin.z)
      const across = Math.hypot(...gap.map((v, i) => v - along * pin.z[i]!))
      const tilt = Math.acos(Math.min(1, dotv(apply(D, mine.z, 0), mine.z)))
      const twist = Math.acos(Math.min(1, dotv(apply(D, mine.x, 0), mine.x)))
      return type === 'slider' ? { mm: across, rad: Math.max(tilt, twist) } : { mm: Math.hypot(across, along), rad: tilt }
    }
    // the stand-in solve: a revolute turns the leaf about the pin by 0.02 rad for each mm asked across it, a slider keeps
    // the part of the motion along its axis, no mate keeps all of it
    const solve = (T: M): number[][] => {
      const d = [T[0]![3]!, T[1]![3]!, T[2]![3]!]
      const along = dotv(d, pin.z)
      if (type === null) return mul(T, start)
      if (type === 'slider') return mul(translationMotion(pin.z, along), start)
      const across = d.map((v, i) => v - along * pin.z[i]!)
      return mul(rotationMotion(pin.z, 0.02 * (across[0]! + across[1]! + across[2]!), pin.o), start)
    }

    const poses = new DragPoses()
    const drawn: number[][][] = []
    const record = () => void drawn.push(poses.pose('I2') ?? start)
    const live: LiveDrag = {
      pose: (id) => poses.pose(id),
      begin: (id) => poses.begin(id, poses.pose(id) ?? start, heldByMates(outputs, id)),
      motion: (id, T) => void (poses.motion(id, T) && record()),
      done: () => (poses.done(), record()),
    }
    const waiting: { T: number[][]; d: ReturnType<typeof deferred<unknown>> }[] = []
    const sender = makeDragSender(
      (edit) => {
        // a move is a move_to, or the move_begin that carries the drag's first position
        if (!edit['T']) return Promise.resolve({ rebuilt: ['T2'] })
        const d = deferred<unknown>()
        waiting.push({ T: edit['T'] as number[][], d })
        return d.promise
      },
      () => {},
      false,
    )
    sender.listen((placements, T) => (poses.answer(placements, T), record()))
    let served: M = start
    /** The server answers the move_to in flight, as serve.py does: only the placements its solve changed. */
    const answer = async (as: (T: M) => number[][] = solve) => {
      const w = waiting.shift()!
      const P = as(w.T)
      const changed = farthest(P, served) > 1e-12
      served = P
      w.d.resolve({ rebuilt: ['T2'], placements: changed ? { I2: P } : {} })
      await flush()
    }
    const gizmo = new GizmoController(view, selection, () => {}, live)
    gizmo.setSender(sender)
    gizmo.setOutputs(outputs)

    /** Drag the arrow of `axis` six steps of 5 mm, the server answering only every other move, then release. */
    const dragArrow = async (axis: 0 | 2) => {
      const a = gizmo.current()!.axes[axis]!
      const at = (k: number) => ({ x: a.move!.x + a.dir!.x * 10 * k, y: a.move!.y + a.dir!.y * 10 * k, pressure: 1, pointerId: 1 })
      // (pressed a tap's reach short of where the drag is counted from: a handle's drag is measured from where the pointer leaves that reach)
      expect(gizmo.press(at(-1), 'pen')).toBe(true)
      await flush()
      for (let k = 1; k <= 6; k++) {
        gizmo.move(at(k))
        await flush()
        if (k % 2 === 0) await answer()
      }
      gizmo.release(at(6))
      await flush()
      while (waiting.length) await answer()
      await flush()
      expect(poses.active).toBe(false)
    }
    return { outputs, start, drawn, poses, residual, solve, gizmo, answer, waiting, dragArrow, record }
  }

  // what a drawn pose may add to the solver's own residual: nothing but rounding
  const MM = 1e-9
  const RAD = 1e-7

  it('says which instances a mate holds', () => {
    const out = hinge()
    expect(heldByMates(out, 'I2')).toBe(true)
    expect(heldByMates(out, 'I3')).toBe(true)
    expect(heldByMates({ mates: out.mates.map((m) => ({ ...m, suppressed: true })) }, 'I2')).toBe(false)
    expect(heldByMates({ mates: out.mates.filter((m) => m.id !== 'M5') }, 'I2')).toBe(false)
    expect(heldByMates(null, 'I2')).toBe(false)
  })

  it('revolute: every pose drawn while an arrow is dragged across the pin lies on the mate, and the leaf still swings', async () => {
    const r = rig('revolute')
    expect(r.residual(r.start).mm).toBeLessThan(MM)
    await r.dragArrow(0)
    expect(r.drawn.length).toBeGreaterThan(8)
    for (const P of r.drawn) {
      expect(r.residual(P).mm).toBeLessThan(MM)
      expect(r.residual(P).rad).toBeLessThan(RAD)
    }
    // it ends where the last solve put it: 30 mm asked across the pin
    close(r.drawn.at(-1)!, r.solve(translationMotion([1, 0, 0], 30)))
    expect(farthest(r.drawn.at(-1)!, r.start)).toBeGreaterThan(1)
  })

  it('revolute: dragged along the pin, the way the mate forbids, the leaf is never drawn anywhere but where it began', async () => {
    const r = rig('revolute')
    await r.dragArrow(2)
    expect(r.drawn.length).toBeGreaterThan(8)
    for (const P of r.drawn) expect(farthest(P, r.start)).toBe(0)
  })

  it('slider: dragged across its axis the part does not move at all; along it, every pose drawn lies on the axis', async () => {
    const across = rig('slider')
    await across.dragArrow(0)
    expect(across.drawn.length).toBeGreaterThan(8)
    for (const P of across.drawn) expect(farthest(P, across.start)).toBe(0)

    const along = rig('slider')
    await along.dragArrow(2)
    for (const P of along.drawn) {
      expect(along.residual(P).mm).toBeLessThan(MM)
      expect(along.residual(P).rad).toBeLessThan(RAD)
    }
    close(along.drawn.at(-1)!, mul(translationMotion([0, 0, 1], 30), along.start))
  })

  it('an instance no mate holds still follows the pointer before the server answers (F17)', async () => {
    const r = rig(null)
    const a = r.gizmo.current()!.axes[0]!
    const at = (k: number) => ({ x: a.move!.x + a.dir!.x * 10 * k, y: a.move!.y + a.dir!.y * 10 * k, pressure: 1, pointerId: 1 })
    r.gizmo.press(at(-1), 'touch')
    await flush()
    r.gizmo.move(at(2))
    close(r.drawn.at(-1)!, mul(translationMotion([1, 0, 0], 10), r.start))
    await flush()
    r.gizmo.move(at(3))
    await r.answer()
    // answered at 10 mm, the pointer at 15 mm: drawn at the pointer
    close(r.drawn.at(-1)!, mul(translationMotion([1, 0, 0], 15), r.start))
  })

  it('an instance no mate is known to hold is drawn only as solved once an answer puts it somewhere else than its motion', async () => {
    const r = rig(null)
    const a = r.gizmo.current()!.axes[0]!
    const at = (k: number) => ({ x: a.move!.x + a.dir!.x * 10 * k, y: a.move!.y + a.dir!.y * 10 * k, pressure: 1, pointerId: 1 })
    r.gizmo.press(at(-1), 'touch')
    await flush()
    r.gizmo.move(at(2))
    await flush()
    // the server (a group, say) leaves it where it began
    await r.answer(() => r.start)
    expect(farthest(r.drawn.at(-1)!, r.start)).toBe(0)
    r.gizmo.move(at(4))
    expect(farthest(r.drawn.at(-1)!, r.start)).toBe(0)
    await flush()
    const half = mul(translationMotion([1, 0, 0], 3), r.start)
    await r.answer(() => half)
    r.gizmo.move(at(6))
    close(r.drawn.at(-1)!, half)
  })
})

describe('the drag sender', () => {
  it('sends the first position with move_begin, keeps one move in flight, sends the newest next, and hands each reply\'s placements over with the motion it answered', async () => {
    const posted: Record<string, unknown>[] = []
    const replies: ReturnType<typeof deferred<unknown>>[] = []
    const post = (edit: Record<string, unknown>) => {
      posted.push(edit)
      const d = deferred<unknown>()
      replies.push(d)
      return d.promise
    }
    const heard: [Record<string, number[][]> | null, number[][]][] = []
    const s = makeDragSender(post, () => {}, false)
    s.listen((p, T) => heard.push([p, T]))
    const T = (x: number) => translationMotion([1, 0, 0], x)
    s.begin('I2')
    await flush()
    expect(posted).toEqual([]) // a press alone sends nothing
    s.move(T(1))
    await flush()
    s.move(T(2))
    s.move(T(3))
    await flush()
    // the first position goes with move_begin
    expect(posted).toEqual([{ op: 'move_begin', instance: 'I2', T: T(1) }])
    replies[0]!.resolve({ rebuilt: ['T2'], placements: { I2: T(1) } })
    await flush()
    expect(heard).toEqual([[{ I2: T(1) }, T(1)]])
    // the waiting T(2) was replaced by T(3)
    expect(posted.map((e) => [e['op'], e['T']])).toEqual([['move_begin', T(1)], ['move_to', T(3)]])
    // a reply with no placements (an older server) says nothing
    replies[1]!.resolve({ rebuilt: ['T2'] })
    const ended = s.end()
    await flush()
    replies[2]!.resolve({ rebuilt: ['T2'] })
    await ended
    expect(heard.length).toBe(1)
    expect(posted.at(-1)).toEqual({ op: 'move_end' })
  })
})

describe('AssemblyLoader', () => {
  function rig() {
    const asked: ReturnType<typeof deferred<AssemblyOutputs | null>>[] = []
    const shown: number[] = []
    const failed: (string | null)[] = []
    const loader = new AssemblyLoader(
      () => {
        const d = deferred<AssemblyOutputs | null>()
        asked.push(d)
        return d.promise
      },
      (o) => shown.push(o.revision),
      (f) => failed.push(f === null ? null : (f.error as Error).message),
    )
    const at = (revision: number, tab = 'T2') => ({ ...hinge(), tab, revision })
    return { loader, asked, shown, failed, at }
  }

  it('hands a failed fetch to `failed`, and null once an answer arrives or another tab is asked for (FS-78)', async () => {
    const r = rig()
    r.loader.reset('D', 'T2')
    r.asked[0]!.reject(new Error('unknown tag share'))
    await flush()
    expect(r.failed.at(-1)).toBe('unknown tag share')
    expect(r.shown).toEqual([])
    // the next revision loads: the failure is over
    r.loader.load('D', 'T2')
    r.asked[1]!.resolve(r.at(2))
    await flush()
    expect(r.failed.at(-1)).toBeNull()
    expect(r.shown).toEqual([2])
    // a failure of what was asked before a reset is not this tab's
    r.loader.load('D', 'T2')
    r.loader.reset('D', 'T3')
    const before = r.failed.length
    r.asked[2]!.reject(new Error('late'))
    await flush()
    expect(r.failed.slice(before)).toEqual([])
    expect(r.failed.at(-1)).toBeNull()
  })

  it('keeps one fetch in flight while revisions rise, shows its answer, then fetches once more', async () => {
    const r = rig()
    r.loader.reset('D', 'T2')
    r.asked[0]!.resolve(r.at(1))
    await flush()
    r.loader.load('D', 'T2')
    r.loader.load('D', 'T2')
    r.loader.load('D', 'T2')
    expect(r.asked.length).toBe(2)
    r.asked[1]!.resolve(r.at(4))
    await flush()
    // the answer in flight is shown although newer revisions were heard meanwhile; one more fetch follows
    expect(r.shown).toEqual([1, 4])
    expect(r.asked.length).toBe(3)
    r.asked[2]!.resolve(r.at(6))
    await flush()
    expect(r.shown).toEqual([1, 4, 6])
    expect(r.asked.length).toBe(3)
  })

  it('never shows an answer older than the outputs on screen, nor one for a tab asked before a reset', async () => {
    const r = rig()
    r.loader.reset('D', 'T2')
    r.asked[0]!.resolve(r.at(5))
    await flush()
    r.loader.load('D', 'T2')
    r.asked[1]!.resolve(r.at(3))
    await flush()
    expect(r.shown).toEqual([5])
    r.loader.load('D', 'T2')
    r.loader.reset('D', 'T4')
    r.asked[2]!.resolve(r.at(9))
    r.asked[3]!.resolve(r.at(1, 'T4'))
    await flush()
    expect(r.shown).toEqual([5, 1])
  })
})

describe('outputs that overtake a drag while its end is being answered (FS-78)', () => {
  // The hinge's leaf is turned and let go; before move_end is answered, an undo (from another tab, or another person)
  // lands, and its outputs arrive while the drag is still open. move_end moved nothing, so no outputs follow it: the
  // outputs on screen are the newest there are, and the leaf must be drawn where they put it, not where the drag's
  // replies did. CI (run 53128480357) drew it 39.26 mm off for good.
  const start = I.map((r) => [...r])
  const turned = translationMotion([1, 0, 0], 39)

  it('drops the drag\'s poses when the outputs on screen are at least as new as its last reply', () => {
    const poses = new DragPoses()
    poses.outputs(5)
    poses.begin('I2', start, true)
    poses.answer({ I2: turned }, turned, true, 6)
    poses.answer({ I2: turned }, turned, true, 7)
    poses.outputs(8) // the undo's outputs, while move_end is on its way
    expect(poses.pose('I2')).toEqual(turned) // the drag is still open: its live pose stands
    poses.answer(null, turned, true, null) // move_end: it moved nothing, so the tab was not rebuilt
    expect(poses.done()).toBe(true)
    expect(poses.pose('I2')).toBeNull()
    expect(poses.overrides()).toEqual([])
  })

  it('keeps them when the outputs on screen are older than its last reply, until newer ones arrive', () => {
    const poses = new DragPoses()
    poses.outputs(5)
    poses.begin('I2', start, true)
    poses.answer({ I2: turned }, turned, true, 6)
    poses.outputs(6)
    poses.answer(null, turned, true, 7) // move_end finished the last move: revision 7, outputs not here yet
    expect(poses.done()).toBe(false)
    expect(poses.pose('I2')).toEqual(turned)
    poses.outputs(7)
    expect(poses.pose('I2')).toBeNull()
  })

  it('keeps them when the replies carry no revision (an older server), as before', () => {
    const poses = new DragPoses()
    poses.outputs(5)
    poses.begin('I2', start, true)
    poses.answer({ I2: turned }, turned)
    poses.outputs(9)
    expect(poses.done()).toBe(false)
    expect(poses.pose('I2')).toEqual(turned)
  })

  it('the sender hands over a reply\'s revision, and a revision alone from a move_end that moved nothing', async () => {
    const heard: [Record<string, number[][]> | null, number | null][] = []
    const s = makeDragSender(async (edit) => (edit['op'] === 'move_end' ? { rebuilt: [], revision: null } : { rebuilt: ['T2'], placements: { I2: turned }, revision: 6 }), () => {}, false)
    s.listen((p, _T, _current, revision) => heard.push([p, revision]))
    s.begin('I2')
    s.move(turned)
    await s.end()
    expect(heard).toEqual([[{ I2: turned }, 6]])
    const s2 = makeDragSender(async (edit) => (edit['op'] === 'move_end' ? { rebuilt: ['T2'], revision: 7 } : { rebuilt: ['T2'], placements: { I2: turned }, revision: 6 }), () => {}, false)
    const heard2: [Record<string, number[][]> | null, number | null][] = []
    s2.listen((p, _T, _current, revision) => heard2.push([p, revision]))
    s2.begin('I2')
    s2.move(turned)
    await s2.end()
    expect(heard2).toEqual([
      [{ I2: turned }, 6],
      [null, 7],
    ])
  })
})
