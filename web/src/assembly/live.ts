import type { AssemblyOutputs } from '../wire'
import { livePose } from './gizmo'

/**
 * Where a drag draws each instance ahead of the outputs (F17), and the rule that keeps a mated instance on its mates
 * (FS-78). Nothing here draws: `AssemblyController` places what `overrides` lists.
 *
 * `solved`: the placements move_to replies brought, newer than the outputs on screen, kept until outputs arrive after the
 * drag is done, or until the drag is done with outputs on screen at least as new as its last reply (by revision: an undo or
 * another person's edit can land while the drag's end is being answered, and nothing more may come after it). `live`: the
 * dragged instance.
 *
 * - One its mates hold (`held`) is drawn only where a solve put it: where it began, then each reply's placement. Its
 *   mate residual on screen is the solver's own, never the pointer's travel; a move shows one move_to round trip late.
 * - One no mate holds follows the pointer at once: `motion` applied to `base` (the newest solved placement of it) undoing
 *   `answered` (the motion that solve answered). The first reply that puts it anywhere else than its rigid motion (a
 *   group, or anything else the outputs do not say) makes it held for the rest of the drag.
 */

type M4 = readonly (readonly number[])[]

/** How far a reply's placement may lie from the rigid motion (mm, and the rotation's entries) and still be that motion. */
export const RIGID_TOL = 1e-6

const IDENTITY: number[][] = [
  [1, 0, 0, 0],
  [0, 1, 0, 0],
  [0, 0, 1, 0],
  [0, 0, 0, 1],
]
const copy = (T: M4): number[][] => T.map((r) => [...r])
const same = (A: M4, B: M4): boolean => A.every((r, i) => r.every((v, j) => Math.abs(v - B[i]![j]!) <= RIGID_TOL))

/** Whether a mate that is not suppressed joins instance `id` to another: such an instance cannot follow the pointer freely. */
export function heldByMates(outputs: Pick<AssemblyOutputs, 'mates'> | null, id: string): boolean {
  return !!outputs && outputs.mates.some((m) => !m.suppressed && (m.a === id || m.b === id))
}

export class DragPoses {
  private solved = new Map<string, number[][]>()
  private live: { instance: string; start: number[][]; base: number[][]; answered: number[][]; motion: number[][]; held: boolean } | null = null
  private dragging = false
  /** The revision of the newest reply taken (null: no reply said one); of the outputs on screen (null: not known). */
  private replied: number | null = null
  private shown: number | null = null

  /** A drag is on: from `begin` until `done`. */
  get active(): boolean {
    return this.dragging
  }

  /** Where instance `id` is drawn when that is not where the outputs on screen put it; null otherwise. */
  pose(id: string): number[][] | null {
    const l = this.live
    if (l && l.instance === id) return l.held ? l.base : livePose(l.motion, l.answered, l.base)
    return this.solved.get(id) ?? null
  }

  /** A drag of `id` begins at placement `at` (as drawn now); `held`: its mates hold it. */
  begin(id: string, at: M4, held: boolean): void {
    this.dragging = true
    this.replied = null
    this.live = { instance: id, start: copy(at), base: copy(at), answered: IDENTITY, motion: IDENTITY, held }
  }

  /** The pointer's motion now, against where the drag began. False when `id` is not being dragged. */
  motion(id: string, T: number[][]): boolean {
    if (!this.live || this.live.instance !== id) return false
    this.live.motion = T
    return true
  }

  /**
   * A move_to answered: the instances its solve moved go where it put them. `T`: the motion that move_to sent. `current`:
   * it was a move of the drag begun last; a late answer to the drag before it says where this drag begins instead (the
   * server remembers the placements at this drag's move_begin, which it gets after that drag's move_end). `revision`: the
   * tab's revision after the move, when the reply says it; `placements` null is a reply that says only that.
   */
  answer(placements: Record<string, number[][]> | null, T: number[][], current = true, revision: number | null = null): void {
    if (!this.dragging) return
    if (revision !== null) this.replied = Math.max(this.replied ?? revision, revision)
    if (placements === null) return
    for (const [id, P] of Object.entries(placements)) this.solved.set(id, P)
    const l = this.live
    if (!l) return
    // a reply lists only what its solve changed: an instance it leaves out is still where the reply before put it
    const mine = placements[l.instance]
    if (!current) {
      if (mine) l.start = l.base = copy(mine)
      return
    }
    if (mine) l.base = mine
    l.answered = T
    if (!l.held && !same(l.base, livePose(T, IDENTITY, l.start))) l.held = true
  }

  /**
   * The server has answered the whole drag: what it solved stays drawn until the next outputs arrive, unless the outputs on
   * screen are already as new as its last reply (they came while the end was being answered). True when that dropped it.
   */
  done(): boolean {
    this.live = null
    this.dragging = false
    if (this.shown === null || this.replied === null || this.shown < this.replied || this.solved.size === 0) return false
    this.solved.clear()
    return true
  }

  /** Outputs at `revision` arrived: once a drag is done they are newer than anything its replies said. */
  outputs(revision: number | null = null): void {
    this.shown = revision
    if (!this.dragging) this.solved.clear()
  }

  clear(): void {
    this.solved.clear()
    this.live = null
    this.dragging = false
    this.replied = null
    this.shown = null
  }

  /** Every placement to draw in place of the outputs' own, the dragged instance's last. */
  overrides(): [string, number[][]][] {
    const out = [...this.solved]
    if (this.live) out.push([this.live.instance, this.pose(this.live.instance)!])
    return out
  }
}
