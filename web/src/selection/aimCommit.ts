import { isSmallBox } from '../input/pointer'
import type { BoxDrag, PenHandler, PenPoint, PointerModule } from '../input/pointer'
import type { PickFilter, PickHit, PickKind, PickPointer } from '../viewport/pick'
import { itemOf } from './store'
import type { SelectionItem, SelectionStore } from './store'

/** What is under a view position (CSS pixels from the canvas's top left) for this kind of pointer, or null: `ViewportController.pickAt` without the filter. */
export type PickFn = (x: number, y: number, pointer: PickPointer, filter: SelectionStore['pickFilter']) => PickHit | null

/** The kinds a right click picks (the desktop's `Viewport.mouseReleaseEvent`: face, edge, region, plane, axis, sketch_line), whatever the Select menu says. */
export const CONTEXT_KINDS: readonly PickKind[] = ['face', 'edge', 'plane', 'axis', 'region']

/** What a view tells the shell about a right click (Desktop mode, card I9.10): what is under it, or null, and where (view coordinates). */
export type ContextSink = (hit: PickHit | null, p: PenPoint) => void

/** A right click on a view as the shell gets it: where (the window's coordinates), what is under it, and whether the view is in sketch mode (then `hit` is null). */
export interface ViewContextEvent {
  x: number
  y: number
  hit: PickHit | null
  sketch: boolean
}

/** What a view gives the selection for its box (I9.9): the items a released box takes, and where to draw the box (null: none). */
export interface BoxSource {
  hits(box: BoxDrag, filter: PickFilter | undefined): SelectionItem[]
  draw(box: BoxDrag | null): void
}

/**
 * Connects the pointer module to the selection: Aim, Commit on release, and the finger tap.
 *
 * Pen: down starts an Aim; every move picks and sets the Aim; up Commits on what is Aimed at that moment (so a pen
 * that lifts over empty space commits `null`: single mode clears, Multi mode cancels that pick). A pen held above the
 * view (I1.3) Aims at what it is over and never Commits; its hover's end takes the Aim away. A pointercancel
 * (palm rejection, the app going to the background) only ends the Aim: it never Commits and never clears.
 * Mouse: moving highlights, and a click (left button down and up) Commits on what is under it.
 * Finger: a tap (the pointer module decides: under 250 ms, no more than 10 px) Commits on the item under it, at once.
 * The second tap of a double tap takes the first one back (the double tap fits the view and selects nothing).
 * Desktop mode (I9.9, `pointer.desktop`): a mouse click toggles the item under it and keeps the rest, a click on empty
 * space clears unless Shift or Ctrl is held, and with `box` a left drag draws a selection box (none while a dialog has the
 * view, as on the desktop). Pen and finger are the same in both modes. With `box`, a pen drag that began on empty space
 * draws the same box in both modes (FS-78): left to right takes what is wholly inside, right to left what it touches; it
 * replaces the selection, or adds to it in Multi mode, and goes to the active field while a dialog has the view. A small box
 * (`isSmallBox`) that lifts over an item is an Aim: it Commits on that item, as if the press had begun on it. With `context`, a right click in Desktop mode reports what is
 * under it (picked with CONTEXT_KINDS, not the Select menu's filter, as the desktop does).
 * Returns the function that undoes the wiring.
 */
export function wireSelection(pointer: PointerModule, selection: SelectionStore, pick: PickFn, box?: BoxSource, context?: ContextSink): () => void {
  const itemAt = (x: number, y: number, kind: PickPointer): SelectionItem | null => {
    const hit = pick(x, y, kind, selection.pickFilter)
    return hit ? itemOf(hit) : null
  }
  const picking = (kind: 'pen' | 'mouse'): PenHandler => ({
    aim: (p: PenPoint) => selection.aim(itemAt(p.x, p.y, kind)),
    commit: (p: PenPoint) => {
      // the mouse is where it is: pick again under it; the pen lifted where its last Aim was
      if (kind === 'mouse') selection.aim(itemAt(p.x, p.y, kind))
      const item = selection.getAimed()
      if (kind === 'mouse' && pointer.desktop) selection.click(item, p.shift === true || p.ctrl === true)
      else selection.commit(item)
      // the mouse stays over the item; the pen is up and has nothing under it
      if (kind === 'mouse') selection.aim(item)
    },
    cancel: () => selection.aim(null),
  })
  const mouse: PenHandler = picking('mouse')
  const pen: PenHandler = picking('pen')
  // a pen held above the view (I1.3) shows what it is over as the mouse's hover does: the pen's pick radius and the filter, so
  // a dialog with no active field (filter []) shows nothing. It only Aims; the pointer module ends it before a press.
  pen.hover = (p) => selection.aim(itemAt(p.x, p.y, 'pen'))
  pen.hoverEnd = () => selection.aim(null)
  if (box) {
    // the pen (FS-78), in both modes: a drag that began on empty space draws the box; one that began on an item stays an Aim.
    // A dialog's active field takes the box (SelectionStore.commitBox); a dialog with no active field takes nothing, so none is drawn.
    pen.boxStart = (_p, origin) => {
      if (selection.dialogOpen && !selection.getState().field) return false
      if (itemAt(origin.x, origin.y, 'pen') !== null) return false
      selection.aim(null)
      return true
    }
    // a small box is still an Aim (hold and steer): the item under the pen is highlighted while the box is small, and a lift
    // on it Commits on it as a plain Aim does; past that size only the box shows, and the lift selects by the box
    pen.boxMove = (b) => {
      selection.aim(isSmallBox(b) ? itemAt(b.x1, b.y1, 'pen') : null)
      box.draw(b)
    }
    pen.boxEnd = (b) => {
      box.draw(null)
      // the highlighted item, as the pen's plain Commit takes it: set by the last move while the box was small, and not
      // picked again where the lift landed, which can be a pixel or two off
      const steered = selection.getAimed()
      selection.aim(null)
      if (steered !== null) return selection.commit(steered)
      // a dialog may have lost its active field while the box was open: then there is nowhere for it to go
      if (selection.dialogOpen && !selection.getState().field) return
      selection.commitBox(box.hits(b, selection.pickFilter))
    }
    pen.boxCancel = () => {
      box.draw(null)
      selection.aim(null)
    }

    mouse.boxStart = () => {
      if (selection.dialogOpen) return false
      selection.aim(null)
      return true
    }
    mouse.boxMove = (b) => box.draw(b)
    mouse.boxEnd = (b, additive) => {
      box.draw(null)
      selection.addBox(box.hits(b, selection.pickFilter), additive)
    }
    mouse.boxCancel = () => box.draw(null)
  }
  // Desktop mode: a double click on something (the desktop's `mouseDoubleClickEvent` picks with its filter and tells the window)
  mouse.doubleClick = (p) => {
    const item = itemAt(p.x, p.y, 'mouse')
    if (item) selection.doubleClick(item)
  }
  // a right click without movement (the pointer module's `secondary`; a right drag orbits): Desktop mode asks the shell for a menu
  if (context) mouse.secondary = (p) => void (pointer.desktop && context(pick(p.x, p.y, 'mouse', CONTEXT_KINDS), p))
  let before: readonly SelectionItem[] | null = null
  pointer.setPenHandler(pen)
  pointer.setMouseHandler(mouse)
  pointer.setTapHandler({
    tap: (x, y) => {
      before = selection.snapshot()
      selection.commit(itemAt(x, y, 'touch'))
    },
    undoTap: () => {
      if (before) selection.restore(before)
      before = null
    },
  })
  return () => {
    pointer.setPenHandler(null)
    pointer.setMouseHandler(null)
    pointer.setTapHandler(null)
  }
}
