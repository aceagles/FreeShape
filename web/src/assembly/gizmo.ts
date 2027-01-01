import { TAP_SLOP, type HandleHandler, type PenPoint } from '../input/pointer'
import type { SelectionStore } from '../selection/store'
import type { AssemblyOutputs, InstanceEntry, InstanceFree, Part } from '../wire'
import type { ViewCamera } from '../viewport/camera'
import { selectedInstance } from './select'

/**
 * The move gizmo of an Assembly instance (card I8.2): three axis arrows and three rotation rings, each a Drag handle, at
 * the middle of the instance's part (its origin can lie outside the part) and lined up with its own axes, as the desktop's triad is (freeshape/ui/gizmo.py). Dragging a
 * handle sends move_begin, then move_to for the latest position, then move_end. A dragged instance no mate holds follows
 * the pointer at once (`LiveDrag`, F17); each move_to's reply brings the poses the mates solved, and an instance its mates
 * hold is drawn only at those (FS-78, live.ts). A fixed or hidden instance shows no gizmo.
 *
 * An instance its mates hold is given handles for the motions they leave it, as the solver names them (`InstanceEntry.free`,
 * FS-78): a circle about each axis it can turn on, drawn on that axis with its handle on the circle, and an arrow along
 * each way it can slide. Motions the mates forbid get no handle, and an instance held completely gets none.
 *
 * This file holds the layout on screen, the hit test and the drag arithmetic, and the controller that the pointer module
 * hands the press to. Nothing here draws: `AssemblyViewport` draws the shape this reports.
 */

type V3 = readonly [number, number, number]
export interface Pt {
  x: number
  y: number
}

/** Length of an arrow on screen, CSS pixels. */
export const ARROW_PX = 96
/** Where the translate Drag handle sits on its arrow (fraction of the arrow). */
export const HANDLE_AT = 0.56
/** Radius of the translate Drag handle (44 px across, as the mock's) and of the rotation ring handle. */
export const HANDLE_R = 20
export const RING_R = 15
/** How far past the arrow's tip the rotation ring sits, px. */
export const RING_GAP = 30
/** Radius on screen of the circle drawn about an axis the mates leave an instance free to turn on, px. */
export const SWEEP_PX = 78
/** A swept circle seen flatter than this (the axis this near the view plane) is dragged along its tangent, not round it. */
export const SWEEP_FLAT = 0.3
/** How close a press must be to a handle (px from its middle, or from the arrow's shaft) to take it. */
export const HIT_TOUCH = 24
export const HIT_MOUSE = 16
/** An axis that points this much along the view (foreshortened below this fraction of its length) has no handle. */
export const MIN_FORESHORTEN = 0.18

export const AXIS_COLOURS = ['#d63c34', '#40a048', '#3466d6'] as const
export const AXIS_NAMES = ['X', 'Y', 'Z'] as const

export type HandleKind = 'move' | 'turn'
export interface HandleRef {
  kind: HandleKind
  axis: 0 | 1 | 2
}

/** One axis of the gizmo as drawn. Positions are CSS pixels from the view's top left. */
export interface AxisShape {
  axis: 0 | 1 | 2
  colour: string
  /** The arrow runs from the gizmo's origin to `tip`; null when the axis points along the view (no handles then). */
  tip: Pt | null
  /** Middle of the translate Drag handle, and of the rotation ring handle. */
  move: Pt | null
  turn: Pt | null
  /** Unit screen direction of the arrow. */
  dir: Pt | null
  /** Where the arrow starts when that is not the gizmo's origin (a slide's arrow starts on its own axis). */
  from?: Pt
  /** The circle the instance sweeps about an axis its mates leave it free to turn on, as drawn; `turn` is a point of it. */
  sweep?: Pt[]
}

export interface Readout {
  handle: HandleRef
  /** Signed total of the last drag: mm along the axis or degrees about it. */
  value: number
  /** Where the label sits. */
  at: Pt
}

export interface GizmoShape {
  instance: string
  name: string
  origin: Pt
  axes: AxisShape[]
  /** The last drag's value, tappable to type a number; null before a drag. */
  readout: Readout | null
  /** A drag is in progress on this handle. */
  active: HandleRef | null
  /** The mates hold the instance completely: it has no handles (FS-78). */
  held?: boolean
}

/** One direction of a gizmo in the world: `axis` names and colours it, `at` is where its arrow starts and what it turns about. */
export interface GizmoSlot {
  axis: 0 | 1 | 2
  dir: V3
  at: V3
  move: boolean
  turn: boolean
  /** A turn the mates leave free: drawn as the circle swept about `dir`, its handle on the circle towards `grip` (a unit vector square to `dir`). */
  grip: V3 | null
}

/** The handles of an instance in the world, before they are laid out in a view. */
export interface GizmoFrame {
  o: V3
  slots: GizmoSlot[]
  /** Laid out by what the mates leave free, not by the instance's own axes. */
  free: boolean
  /** The mates leave nothing: no handles. */
  held: boolean
}

/**
 * The placements a move_to changed, as its reply carries them (F17), and the motion `T` that move_to sent. `current`: the
 * move_to belongs to the drag begun last; false for a late answer to the drag before it (FS-78). `revision`: the tab's
 * revision after the move, as the reply says it (null when it does not); a reply with a revision and no placements (a
 * move_end that moved nothing) comes with `placements` null.
 */
export type SolvedListener = (placements: Record<string, number[][]> | null, T: number[][], current: boolean, revision: number | null) => void

/** What sends a drag to the server: `AssemblyEdits.drag`. `move` keeps only the newest transform while one is in flight. */
/** A typed value of a handle: `value` degrees about `axis` through `origin` (a turn), or mm along `axis` (a slide). */
export interface TypedAmount {
  kind: HandleKind
  axis: V3
  origin: V3
  value: number
}

/**
 * A grabbed point's goal, as move_to takes it: `local` is the point in the instance's own coordinates, `target` where in
 * the world it should be, `plane` the two world directions the miss is measured along (the view's right and up).
 */
export interface PointGoal {
  local: V3
  target: V3
  plane: [V3, V3]
}

/** What a body drag needs to know of a press on the view: the instance under it and the world point pressed. */
export type BodyPicker = (x: number, y: number, pointer: 'pen' | 'mouse') => { instance: string; point: V3 } | null

export interface DragSender {
  /** Edits are not allowed here (a read-only Document). */
  readonly disabled: boolean
  begin(instance: string): void
  /**
   * `T`: the 4 x 4 world motion applied to the placements `begin` remembered. With `amount` (a typed value) the server
   * is sent that instead, as the signed amount it is: a matrix cannot say which way round a turn goes or how many turns
   * it makes, and the Mate values count them. With `point` (a body drag, FS-78) the server is sent that goal instead, and
   * `T` is only what an instance no mate holds does meanwhile.
   */
  move(T: number[][], how?: { amount?: TypedAmount; point?: PointGoal }): void
  end(): Promise<void>
  /** How much of the last move's `amount` the server says the mates allowed; null when it carried none or was not answered. */
  travel(): number | null
  /** Give the drag up: the server puts every instance back where `begin` found it and keeps no undo step. */
  cancel(): Promise<void>
  /** Hear the placements each answered move_to solved (null stops). */
  listen(onSolved: SolvedListener | null): void
}

/**
 * How the view shows a drag at once (F17), without waiting for the server: the gizmo reads each instance's placement as
 * drawn, says when a drag begins, hands over the motion of every pointer move, and says when the server has answered the
 * whole drag.
 */
export interface LiveDrag {
  /** The placement drawn now, or null to use the outputs' own. */
  pose(instance: string): number[][] | null
  begin(instance: string): void
  motion(instance: string, T: number[][]): void
  done(): void
}

// ---------------------------------------------------------------------------------------------------- arithmetic

const dot = (a: V3, b: V3): number => a[0] * b[0] + a[1] * b[1] + a[2] * b[2]
const norm = (a: V3): V3 => {
  const n = Math.hypot(a[0], a[1], a[2]) || 1
  return [a[0] / n, a[1] / n, a[2] / n]
}

type M4 = readonly (readonly number[])[]
const mul = (A: M4, B: M4): number[][] =>
  [0, 1, 2, 3].map((i) => [0, 1, 2, 3].map((j) => A[i]![0]! * B[0]![j]! + A[i]![1]! * B[1]![j]! + A[i]![2]! * B[2]![j]! + A[i]![3]! * B[3]![j]!))
/** The inverse of a rigid motion (rotation and translation): R transposed, and -R^T t. */
const invRigid = (A: M4): number[][] => {
  const R = [0, 1, 2].map((i) => [0, 1, 2].map((j) => A[j]![i]!))
  const t = [0, 1, 2].map((i) => -(R[i]![0]! * A[0]![3]! + R[i]![1]! * A[1]![3]! + R[i]![2]! * A[2]![3]!))
  return [[...R[0]!, t[0]!], [...R[1]!, t[1]!], [...R[2]!, t[2]!], [0, 0, 0, 1]]
}

/**
 * Where a dragged instance is drawn before the server has solved the pointer's latest position (F17): the motion of the
 * pointer now (`motion`, against where the drag began), less the motion the newest solve answered (`answered`), applied to
 * the placement that solve gave it (`base`). Before any answer (`answered` the identity, `base` where it began) it is the
 * rigid move the gizmo shows; where the mates let it go, it equals that move; where they hold it, it shows only the
 * part of the motion the server has not yet answered.
 */
export function livePose(motion: M4, answered: M4, base: M4): number[][] {
  return mul(mul(motion, invRigid(answered)), base)
}

/**
 * The anchor and the three axes (columns of the rotation part) of a placement. The anchor is `local` (a point in the
 * part's own coordinates; the part's origin by default) carried by the placement.
 */
export function poseOf(T: readonly (readonly number[])[], local: V3 = [0, 0, 0]): { o: V3; axes: [V3, V3, V3] } {
  const c = (k: number): V3 => [T[0]![k]!, T[1]![k]!, T[2]![k]!]
  const [x, y, z] = axes3(T)
  return { o: [c(3)[0] + x[0] * local[0] + y[0] * local[1] + z[0] * local[2], c(3)[1] + x[1] * local[0] + y[1] * local[1] + z[1] * local[2], c(3)[2] + x[2] * local[0] + y[2] * local[1] + z[2] * local[2]], axes: [x, y, z] }
}
const axes3 = (T: readonly (readonly number[])[]): [V3, V3, V3] => {
  const c = (k: number): V3 => [T[0]![k]!, T[1]![k]!, T[2]![k]!]
  return [c(0), c(1), c(2)]
}

/** The middle of a part's bounding box in its own coordinates: where its gizmo sits (the part's origin can lie far outside the part). */
export function centreOf(part: Part | undefined): V3 {
  const p = part?.mesh?.positions
  if (!p || p.length < 3) return [0, 0, 0]
  const lo = [Infinity, Infinity, Infinity]
  const hi = [-Infinity, -Infinity, -Infinity]
  for (let i = 0; i + 2 < p.length; i += 3) {
    for (let k = 0; k < 3; k++) {
      const v = p[i + k]!
      if (v < lo[k]!) lo[k] = v
      if (v > hi[k]!) hi[k] = v
    }
  }
  return [(lo[0]! + hi[0]!) / 2, (lo[1]! + hi[1]!) / 2, (lo[2]! + hi[2]!) / 2]
}

/** The 4 x 4 motion that slides by `distance` mm along the unit vector `d`. */
export function translationMotion(d: V3, distance: number): number[][] {
  return [
    [1, 0, 0, d[0] * distance],
    [0, 1, 0, d[1] * distance],
    [0, 0, 1, d[2] * distance],
    [0, 0, 0, 1],
  ]
}

/** The 4 x 4 motion that turns by `radians` about the unit vector `a` through the point `about` (Rodrigues). */
export function rotationMotion(a: V3, radians: number, about: V3): number[][] {
  const [x, y, z] = a
  const c = Math.cos(radians)
  const s = Math.sin(radians)
  const t = 1 - c
  const R = [
    [t * x * x + c, t * x * y - s * z, t * x * z + s * y],
    [t * x * y + s * z, t * y * y + c, t * y * z - s * x],
    [t * x * z - s * y, t * y * z + s * x, t * z * z + c],
  ]
  const p = (i: number): number => about[i]! - (R[i]![0]! * about[0] + R[i]![1]! * about[1] + R[i]![2]! * about[2])
  return [
    [R[0]![0]!, R[0]![1]!, R[0]![2]!, p(0)],
    [R[1]![0]!, R[1]![1]!, R[1]![2]!, p(1)],
    [R[2]![0]!, R[2]![1]!, R[2]![2]!, p(2)],
    [0, 0, 0, 1],
  ]
}

const cross = (a: V3, b: V3): V3 => [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]]
const add = (a: V3, b: V3, k = 1): V3 => [a[0] + b[0] * k, a[1] + b[1] * k, a[2] + b[2] * k]
/** `v` less its part along the unit vector `d`. */
const across = (v: V3, d: V3): V3 => add(v, d, -dot(v, d))

/** How far (mm) a part's middle must lie from a turn's axis for the handle to go on that side of the circle. */
export const GRIP_OFF_AXIS = 0.25

/**
 * The handles of an instance placed at `T` whose middle is `local` (its own coordinates). With no `free`: three arrows and
 * three rings on its own axes, at its middle. With `free` (what its mates leave it, FS-78): one direction for each motion
 * left, a turn on its own axis in the world, a slide along its own way; a slide along an axis it also turns on shares that
 * direction. Each takes the name and colour of the instance's axis it lies nearest. More than three: its own axes, as with no `free`.
 */
export function frameOf(T: readonly (readonly number[])[], local: V3 = [0, 0, 0], free?: InstanceFree | null): GizmoFrame {
  const pose = poseOf(T, local)
  const own = (): GizmoFrame => ({ o: pose.o, free: false, held: false, slots: ([0, 1, 2] as const).map((k) => ({ axis: k, dir: pose.axes[k], at: pose.o, move: true, turn: true, grip: null })) })
  if (!free) return own()
  const found: { dir: V3; at: V3 | null; move: boolean; turn: boolean }[] = free.turn.map((t) => ({ dir: norm(t.axis), at: t.origin, move: false, turn: true }))
  for (const s of free.slide) {
    const d = norm(s.axis)
    const shared = found.find((e) => e.turn && Math.abs(dot(e.dir, d)) > 0.999)
    if (shared) shared.move = true
    else found.push({ dir: d, at: null, move: true, turn: false })
  }
  // more motions than there are axis names to show them under (a parallel mate leaves four): nearly nothing is held,
  // so the six handles on its own axes say more than any three of these would
  if (found.length > 3) return own()
  const o = found.find((e) => e.at !== null)?.at ?? pose.o
  const taken = new Set<number>()
  const slots: GizmoSlot[] = found.map((e) => {
    const k = ([0, 1, 2] as const).filter((i) => !taken.has(i)).sort((i, j) => Math.abs(dot(e.dir, pose.axes[j])) - Math.abs(dot(e.dir, pose.axes[i])))[0]!
    taken.add(k)
    const at = e.at ?? o
    let grip: V3 | null = null
    if (e.turn) {
      // the handle sits on the circle on the side of the part's middle; a part whose middle is on the axis has none, so
      // the handle goes along the axis of the part that lies most across the turn's. "On the axis" is to GRIP_OFF_AXIS:
      // the axis point comes from the server's exact box and the middle from the mesh's, which differ a little
      const out = across(add(pose.o, at, -1), e.dir)
      const flat = ([0, 1, 2] as const).map((i) => across(pose.axes[i], e.dir)).sort((a, b) => Math.hypot(...b) - Math.hypot(...a))[0]!
      grip = norm(Math.hypot(...out) > GRIP_OFF_AXIS ? out : flat)
    }
    return { axis: k, dir: e.dir, at, move: e.move, turn: e.turn, grip }
  })
  slots.sort((a, b) => a.axis - b.axis)
  return { o, slots, free: true, held: found.length === 0 }
}

/** Where a gizmo's handles sit in the view: one entry for each of the three axis names, empty where there is no handle. */
export function layoutFrame(view: ViewCamera, frame: GizmoFrame): { origin: Pt; axes: Omit<AxisShape, 'colour'>[] } {
  const origin = view.project(frame.o)
  const axes = ([0, 1, 2] as const).map((k): Omit<AxisShape, 'colour'> => {
    const slot = frame.slots.find((x) => x.axis === k)
    if (!slot) return { axis: k, tip: null, move: null, turn: null, dir: null }
    const from = view.project(slot.at)
    const s = view.project(add(slot.at, slot.dir))
    const dx = s.x - from.x
    const dy = s.y - from.y
    const len = Math.hypot(dx, dy)
    // px per mm of an axis lying across the view is 1 / scale; an axis that points along the view has no arrow
    const dir = len * view.scale < MIN_FORESHORTEN ? null : { x: dx / len, y: dy / len }
    const at = (d: number): Pt | null => (dir ? { x: from.x + dir.x * d, y: from.y + dir.y * d } : null)
    const out: Omit<AxisShape, 'colour'> = { axis: slot.axis, tip: null, move: null, turn: null, dir }
    if (frame.free) out.from = from
    if (slot.move) {
      out.tip = at(ARROW_PX)
      out.move = at(ARROW_PX * HANDLE_AT)
    }
    if (slot.turn && slot.grip) {
      // the circle the part sweeps: on the axis, square to it, the same size on screen whatever the zoom
      const r = SWEEP_PX * view.scale
      const e2 = cross(slot.dir, slot.grip)
      const on = (a: number): Pt => view.project(add(add(slot.at, slot.grip!, r * Math.cos(a)), e2, r * Math.sin(a)))
      out.sweep = Array.from({ length: 49 }, (_, i) => on((i / 48) * 2 * Math.PI))
      out.turn = on(0)
    } else if (slot.turn) out.turn = at(ARROW_PX + RING_GAP)
    return out
  })
  return { origin, axes }
}

/** Where the gizmo of an instance with no mates sits in the view, and what it is made of. */
export function layoutOf(view: ViewCamera, T: readonly (readonly number[])[], local: V3 = [0, 0, 0]): { origin: Pt; axes: Omit<AxisShape, 'colour'>[] } {
  return layoutFrame(view, frameOf(T, local))
}

const near = (p: Pt, q: Pt): number => Math.hypot(p.x - q.x, p.y - q.y)
function segmentDistance(p: Pt, a: Pt, b: Pt): number {
  const abx = b.x - a.x
  const aby = b.y - a.y
  const l2 = abx * abx + aby * aby
  const t = l2 < 1e-9 ? 0 : Math.max(0, Math.min(1, ((p.x - a.x) * abx + (p.y - a.y) * aby) / l2))
  return Math.hypot(p.x - (a.x + abx * t), p.y - (a.y + aby * t))
}

/** The handle under a view position, or null. Each handle scores how far inside its reach the press is; the best score wins. */
export function hitHandle(shape: Pick<GizmoShape, 'origin' | 'axes'>, p: Pt, pointer: 'pen' | 'mouse' | 'touch'): HandleRef | null {
  const reach = pointer === 'mouse' ? HIT_MOUSE : HIT_TOUCH
  let best: { ref: HandleRef; score: number } | null = null
  const offer = (ref: HandleRef, score: number): void => {
    if (score <= 0 && (!best || score < best.score)) best = { ref, score }
  }
  for (const a of shape.axes) {
    if (a.turn) offer({ kind: 'turn', axis: a.axis }, near(p, a.turn) - Math.max(a.sweep ? HANDLE_R : RING_R, reach))
    if (a.move) offer({ kind: 'move', axis: a.axis }, near(p, a.move) - Math.max(HANDLE_R, reach - 4))
    if (a.move && a.tip) offer({ kind: 'move', axis: a.axis }, segmentDistance(p, a.from ?? shape.origin, a.tip) - (reach - 8))
  }
  return best ? (best as { ref: HandleRef; score: number }).ref : null
}

/**
 * A drag of one handle, worked out against the placement it began with (so a dropped sample loses nothing; a ring only
 * needs two samples in a row to be less than half a turn apart).
 */
export class HandleDrag {
  private readonly axis: V3
  private readonly origin: V3
  private readonly start: Pt
  private readonly screenAxis: Pt
  private readonly screenOrigin: Pt
  private readonly flip: number
  private readonly startAngle: number
  /** A swept circle (FS-78) and how its plane is read. `round`: by the angle of the pointer about the axis, in the circle's plane; else (seen edge on) by the pointer's travel along `tangent`, the way the rim moves on screen where it faces the viewer. */
  private readonly sweep: { round: boolean; e1: V3; e2: V3; tangent: Pt; radius: number } | null = null
  /** How far round the ring the pointer has gone since the press, radians; more than half a turn counts on. */
  private turned = 0

  constructor(
    private readonly view: ViewCamera,
    slot: Pick<GizmoSlot, 'dir' | 'at' | 'grip'>,
    readonly handle: HandleRef,
    from: Pt,
  ) {
    this.axis = slot.dir
    this.origin = slot.at
    this.start = from
    this.screenOrigin = view.project(slot.at)
    const tip = view.project(add(slot.at, slot.dir))
    this.screenAxis = { x: tip.x - this.screenOrigin.x, y: tip.y - this.screenOrigin.y }
    const back = norm(((b) => [b.x, b.y, b.z] as V3)(view.axes().back))
    // turning counter-clockwise on screen is a positive turn about an axis that points at the viewer; screen y runs down
    this.flip = dot(this.axis, back) >= 0 ? -1 : 1
    if (handle.kind === 'turn' && slot.grip) {
      const e2 = cross(slot.dir, slot.grip)
      const radius = SWEEP_PX * view.scale
      // edge on, the circle is a wheel rolled by the pointer: its rim moves across the screen where it faces the viewer
      const facing = norm(across(back, slot.dir))
      const a = view.project(slot.at)
      const b = view.project(add(slot.at, cross(slot.dir, facing)))
      this.sweep = { round: Math.abs(dot(this.axis, back)) >= SWEEP_FLAT, e1: slot.grip, e2, tangent: { x: b.x - a.x, y: b.y - a.y }, radius }
    }
    this.startAngle = this.angleAt(from)
  }

  /** The pointer's angle about the axis: in a swept circle's plane, where the pointer's line of sight meets it; else on screen. */
  private angleAt(p: Pt): number {
    const s = this.sweep
    if (!s || !s.round) return Math.atan2(p.y - this.screenOrigin.y, p.x - this.screenOrigin.x)
    const { back } = this.view.axes()
    const b: V3 = [back.x, back.y, back.z]
    const q = this.view.unproject(p.x, p.y)
    const r0: V3 = [q.x, q.y, q.z]
    const hit = add(r0, b, dot(add(this.origin, r0, -1), this.axis) / dot(b, this.axis))
    const d = add(hit, this.origin, -1)
    return Math.atan2(dot(d, s.e2), dot(d, s.e1))
  }

  /** The motion for a pointer at `p`, and the value (mm or degrees) it stands for. */
  at(p: Pt): { T: number[][]; value: number } {
    if (this.handle.kind === 'move') {
      const l2 = this.screenAxis.x ** 2 + this.screenAxis.y ** 2
      const mm = l2 < 1e-9 ? 0 : ((p.x - this.start.x) * this.screenAxis.x + (p.y - this.start.y) * this.screenAxis.y) / l2
      return { T: translationMotion(this.axis, mm), value: mm }
    }
    const s = this.sweep
    let rad: number
    if (s && !s.round) {
      // the circle is seen nearly edge on: the pointer rolls it, and the arc its rim has gone is the turn
      const l2 = s.tangent.x ** 2 + s.tangent.y ** 2
      rad = l2 < 1e-9 ? 0 : ((p.x - this.start.x) * s.tangent.x + (p.y - this.start.y) * s.tangent.y) / l2 / s.radius
    } else {
      // each sample goes the short way round from the one before, so a turn past 180 degrees keeps counting (as the desktop's)
      const step = this.angleAt(p) - this.startAngle - this.turned
      this.turned += Math.atan2(Math.sin(step), Math.cos(step))
      rad = s ? this.turned : this.turned * this.flip
    }
    return { T: rotationMotion(this.axis, rad, this.origin), value: (rad * 180) / Math.PI }
  }
}

/**
 * How far a placement has gone from `start` in the way of one handle (FS-78: the readout says what the part did, not what
 * the pointer did): mm of its point `at` along the unit `dir`, or radians turned about `dir` (between -pi and pi).
 */
export function travelOf(start: M4, now: M4, kind: HandleKind, dir: V3, at: V3): number {
  const D = mul(now, invRigid(start))
  const row = (i: number): number => D[i]![0]! * at[0] + D[i]![1]! * at[1] + D[i]![2]! * at[2] + D[i]![3]! - at[i]!
  if (kind === 'move') return dot([row(0), row(1), row(2)], dir)
  const vee: V3 = [(D[2]![1]! - D[1]![2]!) / 2, (D[0]![2]! - D[2]![0]!) / 2, (D[1]![0]! - D[0]![1]!) / 2]
  return Math.atan2(dot(vee, dir), (D[0]![0]! + D[1]![1]! + D[2]![2]! - 1) / 2)
}

// ----------------------------------------------------------------------------------------------- the controller

/**
 * The most a typed angle may differ from the angle shown, degrees (ten turns): the server takes a typed turn in steps, so
 * its cost grows with the angle, and it refuses more in one move (MAX_TYPED_TURN in freeshape/engine/executor.py).
 */
export const MAX_TYPED_TURN = 3600

/** A typed distance (mm, cm, m, in) or angle (deg, rad); the number and unit are read here, the server gets the motion. */
export function parseTyped(text: string, kind: HandleKind): number | null {
  const m = /^\s*([+-]?(?:\d+\.?\d*|\.\d+)(?:e[+-]?\d+)?)\s*([a-z°]*)\s*$/i.exec(text)
  if (!m) return null
  const n = Number(m[1])
  const unit = (m[2] ?? '').toLowerCase()
  if (!Number.isFinite(n)) return null
  if (kind === 'move') {
    const f: Record<string, number> = { '': 1, mm: 1, cm: 10, m: 1000, in: 25.4, '"': 25.4 }
    return unit in f ? n * f[unit]! : null
  }
  const f: Record<string, number> = { '': 1, deg: 1, '°': 1, rad: 180 / Math.PI }
  return unit in f ? n * f[unit]! : null
}

/** A value as the label and the pad show it: at most two decimals, no trailing zeros. */
export const trimmed = (v: number): string => String(Math.round(v * 100) / 100 || 0)
export const readoutText = (kind: HandleKind, v: number): string => (kind === 'move' ? `${trimmed(v)} mm` : `${trimmed(v)}°`)
export const padText = (kind: HandleKind, v: number): string => (kind === 'move' ? `${trimmed(v)} mm` : `${trimmed(v)} deg`)

/** Whether an instance offers the gizmo: free (not fixed), drawn, and holding a part. */
export const movable = (inst: InstanceEntry | undefined): inst is InstanceEntry => !!inst && !inst.fixed && !inst.hidden && inst.part !== null

/**
 * The gizmo of the selected instance: reports its shape for drawing, takes presses from the pointer module and turns a drag into
 * move_begin, move_to and move_end on the sender.
 */
export class GizmoController implements HandleHandler {
  private outputs: AssemblyOutputs | null = null
  private sender: DragSender | null = null
  private drag: { handle: HandleDrag; slot: GizmoSlot; instance: string; from: PenPoint; moved: boolean } | null = null
  /**
   * What the readout follows (FS-78): the placement the last drag began at and its handle's direction, so the value shown
   * is what the instance has done, not how far the pointer went. Kept until the server has answered the whole drag.
   */
  private track: { instance: string; handle: HandleRef; start: number[][]; dir: V3; at: V3; turned: number; base: number } | null = null
  /** Counts the drags begun: the end of one says `done` only when no drag began after it (FS-78). */
  private begun = 0
  /** A part dragged by its body: the point grabbed, in its own coordinates and where it was in the world. */
  private body: { instance: string; local: V3; at: V3; from: PenPoint } | null = null
  private bodyPicker: BodyPicker | null = null
  /** Whether a dialog is open: no part is dragged by its body then, so a press stays a pick for the dialog's field. */
  private readonly picking = (): boolean => this.selection.dialogOpen
  private last: { instance: string; handle: HandleRef; value: number } | null = null
  private shown: GizmoShape | null = null
  private key = ''

  constructor(
    private readonly view: ViewCamera,
    private readonly selection: SelectionStore,
    private readonly onChange: (shape: GizmoShape | null) => void,
    private readonly live: LiveDrag | null = null,
  ) {}

  /** Where an instance is drawn now: during and just after a drag that is ahead of the outputs. */
  private poseT(inst: InstanceEntry): readonly (readonly number[])[] {
    return this.live?.pose(inst.id) ?? inst.T
  }

  setOutputs(outputs: AssemblyOutputs | null): void {
    this.outputs = outputs
    this.refresh()
  }

  setSender(sender: DragSender | null): void {
    this.sender = sender
    this.refresh()
  }

  /** The selected instance's entry when the gizmo shows for it. */
  private target(): InstanceEntry | null {
    if (!this.outputs || !this.sender || this.sender.disabled) return null
    const id = selectedInstance(this.selection.getState().items)
    const inst = id === null ? undefined : this.outputs.instances.find((i) => i.id === id)
    return movable(inst) ? inst : null
  }

  private anchor(inst: InstanceEntry): V3 {
    return centreOf(inst.part === null ? undefined : this.outputs?.parts[inst.part])
  }

  /** The shape now, or null: none when nothing movable is selected (a fixed instance has no gizmo). */
  shape(): GizmoShape | null {
    const inst = this.target()
    if (!inst) return null
    const frame = this.frame(inst)
    const { origin, axes } = layoutFrame(this.view, frame)
    this.follow(inst)
    const last = this.last && this.last.instance === inst.id ? this.last : null
    const a = last ? axes[last.handle.axis]! : null
    const spot = a ? (last!.handle.kind === 'move' ? a.move : a.turn) : null
    return {
      instance: inst.id,
      name: inst.name,
      origin,
      axes: axes.map((x) => ({ ...x, colour: AXIS_COLOURS[x.axis] })),
      readout: last && spot ? { handle: last.handle, value: last.value, at: spot } : null,
      active: this.drag ? this.drag.handle.handle : null,
      ...(frame.held ? { held: true } : {}),
    }
  }

  /** The instance's handles in the world: by what its mates leave it free to do when the outputs say, else on its own axes. */
  private frame(inst: InstanceEntry): GizmoFrame {
    return frameOf(this.poseT(inst), this.anchor(inst), inst.free)
  }

  /** The readout's value from where the instance is drawn now. With no live view (nothing draws a drag) it stays the pointer's. */
  private follow(inst: InstanceEntry): void {
    const t = this.track
    if (!t || !this.live || t.instance !== inst.id || !this.last) return
    const v = travelOf(t.start, this.poseT(inst), t.handle.kind, t.dir, t.at)
    if (t.handle.kind === 'move') this.last = { ...this.last, value: t.base + v }
    else {
      // the short way round from the last reading, so a turn past half a turn keeps counting
      const step = v - t.turned
      t.turned += Math.atan2(Math.sin(step), Math.cos(step))
      this.last = { ...this.last, value: t.base + (t.turned * 180) / Math.PI }
    }
  }

  /** Recompute the shape (after outputs, selection or camera moved) and tell the drawing when it changed. */
  refresh(): void {
    if (this.last && this.last.instance !== selectedInstance(this.selection.getState().items)) this.last = null
    const s = this.shape()
    const key = s ? JSON.stringify(s, (_k, v: unknown) => (typeof v === 'number' ? Math.round(v * 10) / 10 : v)) : ''
    this.shown = s
    if (key === this.key) return
    this.key = key
    this.onChange(s)
  }

  current(): GizmoShape | null {
    return this.shown
  }

  press(p: PenPoint, pointer: 'pen' | 'mouse' | 'touch' = 'touch'): boolean {
    this.refresh()
    const s = this.shown
    const inst = this.target()
    if (!s || !inst || !this.sender) return false
    const ref = hitHandle(s, p, pointer)
    if (!ref) return false
    const slot = this.frame(inst).slots.find((x) => x.axis === ref.axis)
    if (!slot) return false
    this.drag = { handle: new HandleDrag(this.view, slot, ref, p), slot, instance: inst.id, from: p, moved: false }
    this.track = { instance: inst.id, handle: ref, start: this.poseT(inst).map((r) => [...r]), dir: slot.dir, at: slot.at, turned: 0, base: 0 }
    this.begun++
    this.live?.begin(inst.id)
    this.sender.begin(inst.id)
    this.refresh()
    return true
  }

  setBodyPicker(picker: BodyPicker | null): void {
    this.bodyPicker = picker
  }

  /** The part being dragged by its body, for tests and the hook. */
  bodyDrag(): string | null {
    return this.body?.instance ?? null
  }

  /**
   * A pen or mouse press on the view has become a drag (PointerModule): when it began on a part that can move, that part
   * is dragged by the point pressed (FS-78, as Onshape does). The point follows the pointer in the plane of the view
   * through it, as near as the mates allow; a part no mate holds goes with it freely. Not while a dialog is open, in a
   * read-only Document, or on a fixed or hidden instance: the press is then what it was before.
   */
  takeDrag(from: PenPoint, now: PenPoint, pointer: 'pen' | 'mouse'): boolean {
    if (!this.sender || this.sender.disabled || !this.bodyPicker || this.drag || this.body || this.picking()) return false
    const hit = this.bodyPicker(from.x, from.y, pointer)
    const inst = hit ? this.outputs?.instances.find((i) => i.id === hit.instance) : undefined
    if (!hit || !movable(inst)) return false
    const T = this.poseT(inst)
    const d = [hit.point[0] - T[0]![3]!, hit.point[1] - T[1]![3]!, hit.point[2] - T[2]![3]!]
    // the placement is rigid: its inverse turns by the transpose
    const local = ([0, 1, 2] as const).map((j) => T[0]![j]! * d[0]! + T[1]![j]! * d[1]! + T[2]![j]! * d[2]!) as unknown as V3
    this.body = { instance: inst.id, local, at: hit.point, from }
    this.track = null
    this.last = null
    this.begun++
    this.live?.begin(inst.id)
    this.sender.begin(inst.id)
    this.move(now)
    return true
  }

  private bodyMove(p: PenPoint): void {
    const b = this.body
    if (!b || !this.sender) return
    const { right, up } = this.view.axes()
    const dx = (p.x - b.from.x) * this.view.scale
    const dy = -(p.y - b.from.y) * this.view.scale
    const by: V3 = [right.x * dx + up.x * dy, right.y * dx + up.y * dy, right.z * dx + up.z * dy]
    const target = add(b.at, by)
    // an instance no mate holds goes with the pointer now (the server moves it the same way); a held one waits for the solve
    const T = translationMotion(by, 1)
    this.live?.motion(b.instance, T)
    this.sender.move(T, { point: { local: b.local, target, plane: [[right.x, right.y, right.z], [up.x, up.y, up.z]] } })
    this.refresh()
  }

  move(p: PenPoint): void {
    if (this.body) return this.bodyMove(p)
    const d = this.drag
    if (!d || !this.sender) return
    if (!d.moved) {
      // a press that stays within a tap's reach of where it landed is not a drag yet: nothing is sent for it (FS-78)
      const gone = Math.hypot(p.x - d.from.x, p.y - d.from.y)
      if (gone <= TAP_SLOP) return
      // the drag is measured from where the pointer left that reach (on the line it took from the press), not from the
      // press: the part does not jump by the slop when the drag starts, and a small nudge is as small as the pointer's
      // travel from there
      const k = TAP_SLOP / gone
      d.handle = new HandleDrag(this.view, d.slot, d.handle.handle, { x: d.from.x + (p.x - d.from.x) * k, y: d.from.y + (p.y - d.from.y) * k })
      d.moved = true
    }
    const r = d.handle.at(p)
    // the pointer's value; with a live view `follow` puts what the instance has done in its place (in `refresh`)
    this.last = { instance: d.instance, handle: d.handle.handle, value: r.value }
    // an instance no mate holds follows the pointer now; the server's solve, when it answers, says where the mates put everything
    this.live?.motion(d.instance, r.T)
    this.sender.move(r.T)
    this.refresh()
  }

  release(p: PenPoint): void {
    // a handle tapped (pressed and let go within a tap's reach) never moved: `move` sends nothing for where it lifted
    this.move(p)
    this.finish()
  }

  /**
   * The pointer was taken away (palm rejection, the app left the screen) or Escape was pressed. A part dragged by its
   * body goes back where the drag began, with no undo step (FS-78); a handle's drag ends where it is, as before.
   */
  cancel(): void {
    const b = this.body
    if (!b || !this.sender) return this.finish()
    this.body = null
    const mine = this.begun
    this.live?.motion(b.instance, translationMotion([0, 0, 0], 1))
    void this.sender.cancel().finally(() => {
      if (mine !== this.begun) return
      this.refresh()
      this.live?.done()
    })
    this.refresh()
  }

  private finish(): void {
    if ((!this.drag && !this.body) || !this.sender) return
    this.drag = null
    this.body = null
    const mine = this.begun
    // a handle pressed again before this drag is answered: that drag is the view's now, and its own end says done
    void this.sender.end().finally(() => {
      if (mine !== this.begun) return
      // the last answer is drawn: read the value once more, then it stands
      this.refresh()
      this.track = null
      this.live?.done()
    })
    this.refresh()
  }

  /** A typed total for the last drag's handle: moves by the difference from what the drag showed, in one more undo step. */
  async typed(total: number): Promise<void> {
    const inst = this.target()
    const last = this.last
    if (!inst || !last || last.instance !== inst.id || !this.sender) return
    // a handle still held: that drag ends first, so its edits and this one's go to the server one drag after the other
    if (this.drag || this.body) this.finish()
    const slot = this.frame(inst).slots.find((x) => x.axis === last.handle.axis)
    if (!slot) return
    const diff = total - last.value
    if (last.handle.kind !== 'move' && Math.abs(diff) > MAX_TYPED_TURN) return // (the pad says why; the server would refuse it)
    const T = last.handle.kind === 'move' ? translationMotion(slot.dir, diff) : rotationMotion(slot.dir, (diff * Math.PI) / 180, slot.at)
    this.track = null
    const mine = ++this.begun
    this.live?.begin(inst.id)
    this.live?.motion(inst.id, T)
    this.sender.begin(inst.id)
    // a typed value goes as the amount it is, in one move the server takes to the end the way round it was typed
    const sender = this.sender
    sender.move(T, { amount: { kind: last.handle.kind, axis: slot.dir, origin: slot.at, value: diff } })
    await sender.end().finally(() => {
      if (mine !== this.begun) return
      // the value shown afterwards is what the server says the instance did: the typed total, or less where a mate
      // stopped it; unanswered (refused, or the link lost), the value stays what it was
      const went = sender.travel()
      if (went !== null) this.last = { ...last, value: last.value + went }
      this.refresh()
      this.live?.done()
    })
    this.refresh()
  }

  /** The last drag, for the pad to open on its label. */
  readout(): { kind: HandleKind; value: number } | null {
    const l = this.last
    return l && this.shown?.instance === l.instance ? { kind: l.handle.kind, value: l.value } : null
  }
}
