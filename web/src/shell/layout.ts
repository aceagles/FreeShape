import { screens, size } from '../theme/tokens'

/** Width of the feature panel's column: the panel (280, or 320 on the large iPad) or the 56 px rail. */
export function columnWidth(windowWidth: number, collapsed: boolean): number {
  if (collapsed) return size.rail
  return windowWidth >= screens['1366'].width ? screens['1366'].panelWidth : screens['1024'].panelWidth
}

/** The viewport takes what the column leaves. The dialog area overlays the column, so it is not part of the sum. */
export function viewportWidth(windowWidth: number, collapsed: boolean): number {
  return windowWidth - columnWidth(windowWidth, collapsed)
}

/** Below this window width the top bar is compact: a phone on its side, a small tablet upright (shell.css has the same 960 px). */
export const COMPACT_BELOW = 960

/** Below this window width an upright screen is a phone's (the widest phones are about 440 px upright; an iPad mini is 744). */
export const PHONE_BELOW = 600

/** A phone held upright: under 600 px wide and taller than wide. There the left column is a drawer over the view (Tablet mode). */
export function phoneUpright(windowWidth: number, windowHeight: number): boolean {
  return windowWidth < PHONE_BELOW && windowHeight > windowWidth
}

/** The open drawer's width: the panel's 280 px, or less on a very narrow screen so a rail's width of the view stays to tap. */
export function drawerWidth(windowWidth: number): number {
  return Math.max(0, Math.min(screens['1024'].panelWidth, windowWidth - size.rail))
}

/**
 * How the left column stands on a phone held upright: a drawer, shut ('closed': the view has the whole width) or over
 * the view ('open'). null: not a drawer. That is every other screen, and the phone too while something is open in the
 * column (`busy`: a feature dialog, Export, a mate, Insert, the file explorer): the column is then in the row at its
 * usual width, so the view beside it shows what its picks land on.
 */
export function drawerState(phone: boolean, open: boolean, busy: boolean): 'open' | 'closed' | null {
  if (!phone || busy) return null
  return open ? 'open' : 'closed'
}

/** localStorage key holding the width the left column was dragged to on this device (Desktop mode). */
export const LEFT_WIDTH_KEY = 'freeshape.leftWidth'
/** The desktop program's width for its left column. */
export const DEFAULT_LEFT_WIDTH = 270
export const MIN_LEFT_WIDTH = 200

/** The left column's width in Desktop mode: at least 200 px and at most half the window. */
export function clampLeftWidth(width: number, windowWidth: number): number {
  return Math.round(Math.max(MIN_LEFT_WIDTH, Math.min(width, Math.floor(windowWidth / 2))))
}

/** The width kept on this device, or the default; storage that is blocked or holds rubbish gives the default. */
export function readLeftWidth(): number {
  try {
    const n = Number(window.localStorage.getItem(LEFT_WIDTH_KEY))
    if (Number.isFinite(n) && n > 0) return n
  } catch {
    // storage blocked: use the default
  }
  return DEFAULT_LEFT_WIDTH
}

/** Keep the width for this device; a storage that throws is ignored (the width then lasts for the session). */
export function storeLeftWidth(width: number): void {
  try {
    window.localStorage.setItem(LEFT_WIDTH_KEY, String(width))
  } catch {
    // keep it in memory only
  }
}

/** The column's width in Desktop mode: the rail when collapsed, else the kept width inside its limits. */
export function desktopColumnWidth(windowWidth: number, collapsed: boolean, kept: number): number {
  return collapsed ? size.rail : clampLeftWidth(kept, windowWidth)
}
