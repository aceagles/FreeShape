import type { PointerEvent } from 'react'

/**
 * A press on a pad key or a variable chip, taken from the pointer's lift and not from the browser's click.
 *
 * iPadOS makes a click only from what its tap recogniser accepts: a finger that slides a few pixels, rests a little long,
 * or lands while another finger is still down (two-handed typing) gives pointerdown and pointerup and no click, so a key
 * that waits for the click loses the press. The pointer events come either way, one stream per finger, so the key fires
 * on pointerup. The click the browser may send after it is swallowed (it would fire the key again, or, when the key
 * closed the pad, land on whatever is under the finger now). A click with no pointer behind it (Enter or Space on a
 * focused key, assistive technology) still fires the key.
 */

/** A lift this far (px) outside the key it went down on still counts; further out is a press taken back. */
const SLOP = 8
/** How long after a lift the browser's click for the same press may arrive, and how near to the lift it lands. */
const GHOST_MS = 500
const GHOST_PX = 30

/** The element each pointer went down on. */
const down = new Map<number, Element>()
/** Where and when a press fired, until its click can no longer come. */
let fired: { x: number; y: number; until: number }[] = []
let listening = false

function listen() {
  if (listening) return
  listening = true
  window.addEventListener(
    'click',
    (e) => {
      if (e.detail === 0) return // the keyboard's click, not a pointer's
      const now = performance.now()
      fired = fired.filter((f) => f.until > now)
      if (!fired.some((f) => Math.hypot(e.clientX - f.x, e.clientY - f.y) <= GHOST_PX)) return
      e.stopPropagation()
      e.preventDefault()
    },
    true,
  )
  // a mouse lifted off the key never reaches the key's own handler: forget the press here (after the key has had its turn)
  const forget = (e: globalThis.PointerEvent) => down.delete(e.pointerId)
  window.addEventListener('pointerup', forget)
  window.addEventListener('pointercancel', forget)
}

/** The handlers of one key: `run` is called once per press, whether or not the browser sends a click for it. */
export function pressProps(run: () => void) {
  return {
    onPointerDown(e: PointerEvent<HTMLElement>) {
      // keep focus where it is (no focus ring or scroll on a tap) and let nothing else take the touch
      e.preventDefault()
      if (e.pointerType === 'mouse' && e.button !== 0) return
      listen()
      down.set(e.pointerId, e.currentTarget)
    },
    onPointerUp(e: PointerEvent<HTMLElement>) {
      const el = down.get(e.pointerId)
      down.delete(e.pointerId)
      if (el !== e.currentTarget) return
      // a touch stays with the key it went down on, so its lift comes here wherever the finger is by then
      const r = el.getBoundingClientRect()
      if (e.clientX < r.left - SLOP || e.clientX > r.right + SLOP || e.clientY < r.top - SLOP || e.clientY > r.bottom + SLOP) return
      fired.push({ x: e.clientX, y: e.clientY, until: performance.now() + GHOST_MS })
      run()
    },
    onPointerCancel(e: PointerEvent<HTMLElement>) {
      down.delete(e.pointerId)
    },
    // only a click the guard above let through: one with no pointer press behind it
    onClick: run,
  }
}
