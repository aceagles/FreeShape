/** The side of the screen a phone's notch (or Dynamic Island) is on while the phone lies on its side. */
export type NotchSide = 'left' | 'right'

/** What the browser says about how the screen is turned: `screen.orientation` and the older `window.orientation`. */
export interface Turn {
  /** screen.orientation.type, where the browser has it (iOS Safari from 16.4, in a tab and installed). */
  type?: unknown
  /** screen.orientation.angle. */
  angle?: unknown
  /** window.orientation: 90, -90, 0 or 180 on iOS (every version) and older Android; missing on a desktop. */
  legacy?: unknown
}

/**
 * Which side the notch is on, or null when the client cannot tell (then every rule keeps the full inset on both sides).
 *
 * A phone's notch is at the top of the upright phone. Turned a quarter turn anticlockwise the top is on the left: the
 * browser reports landscape-primary at 90 degrees (window.orientation 90). Turned clockwise the top is on the right:
 * landscape-secondary at 270 degrees (window.orientation -90). A screen that is landscape at 0 or 180 degrees is one
 * whose natural way up is landscape (a desktop monitor, most tablets): its angle says nothing about a notch, so null.
 */
export function notchSide(turn: Turn): NotchSide | null {
  if (typeof turn.type === 'string') {
    if (turn.type === 'landscape-primary' && turn.angle === 90) return 'left'
    if (turn.type === 'landscape-secondary' && turn.angle === 270) return 'right'
    return null
  }
  if (turn.legacy === 90) return 'left'
  if (turn.legacy === -90) return 'right'
  return null
}

/** Reads the browser's answer now. Anything that throws or is missing reads as not known. */
export function readTurn(win: Window = window): Turn {
  try {
    const o = (win.screen as { orientation?: { type?: unknown; angle?: unknown } } | undefined)?.orientation
    return { type: o?.type, angle: o?.angle, legacy: (win as { orientation?: unknown }).orientation }
  } catch {
    return {}
  }
}

/**
 * Keeps `data-notch` on the root element ("left", "right", or absent when not known) for shell.css, which narrows the
 * inset of the side without the notch. Follows the screen turning: screen.orientation's `change`, the window's
 * `orientationchange` (iOS before 16.4) and `resize` (the last to fire, when the insets have their new values).
 * Returns the function that stops it.
 */
export function watchNotchSide(root: HTMLElement = document.documentElement, win: Window = window): () => void {
  const apply = () => {
    const side = notchSide(readTurn(win))
    if (side === null) delete root.dataset.notch
    else root.dataset.notch = side
  }
  let screenTurn: { addEventListener?: (type: string, on: () => void) => void; removeEventListener?: (type: string, on: () => void) => void } | undefined
  try {
    screenTurn = (win.screen as { orientation?: typeof screenTurn } | undefined)?.orientation
  } catch {
    screenTurn = undefined
  }
  apply()
  screenTurn?.addEventListener?.('change', apply)
  win.addEventListener('orientationchange', apply)
  win.addEventListener('resize', apply)
  return () => {
    screenTurn?.removeEventListener?.('change', apply)
    win.removeEventListener('orientationchange', apply)
    win.removeEventListener('resize', apply)
    delete root.dataset.notch
  }
}
