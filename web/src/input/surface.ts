/**
 * The app's surface: what the browser may not do with a press-and-hold anywhere in the app (F19).
 *
 * On a touch screen a long press is also the browser's gesture: it starts a text selection (and drags extend it, taking the
 * moves the app needs to slide to an item of the hold's ring), or opens a context menu. The CSS half is the block in
 * shell.css (`user-select`, `-webkit-touch-callout`, `touch-action`); this is the event half, installed once on the
 * document so it covers the shell and everything portalled outside it. The one exception is real text entry: an input, a
 * textarea or a contenteditable keeps its selection and its native menu, so paste works. Read-only text that is meant to be
 * copied opts in with `data-selectable-text` (the measure readout's values, card F38) and keeps both too.
 *
 * `contextmenu` is prevented here and nowhere else for mouse, pen and touch alike. The right mouse button reaches the app
 * through the pointer module (`secondary`, and right-drag orbits), so a later context-menu card draws its own menu from
 * that and needs no native one.
 */
const TEXT_ENTRY = 'input, textarea, [contenteditable]:not([contenteditable="false"])'

/** Whether an event target is inside a field the user types into. */
export function inTextEntry(target: EventTarget | null): boolean {
  const el = target instanceof Element ? target : target instanceof Node ? target.parentElement : null
  return el?.closest(TEXT_ENTRY) != null
}

/** Read-only text the user may select and copy: an element marked `data-selectable-text` (the measure readout, card F38) and what is inside it. */
const SELECTABLE_TEXT = '[data-selectable-text]'

/** Whether an event target is inside text marked as selectable. */
export function inSelectableText(target: EventTarget | null): boolean {
  const el = target instanceof Element ? target : target instanceof Node ? target.parentElement : null
  return el?.closest(SELECTABLE_TEXT) != null
}

/** Starts keeping the browser's selection and context menu off `doc`; returns the function that stops it. */
export function installSurfaceGuards(doc: Document = document): () => void {
  const guard = (e: Event): void => {
    if (!inTextEntry(e.target) && !inSelectableText(e.target)) e.preventDefault()
  }
  doc.addEventListener('contextmenu', guard)
  doc.addEventListener('selectstart', guard)
  return () => {
    doc.removeEventListener('contextmenu', guard)
    doc.removeEventListener('selectstart', guard)
  }
}

/** Safari's own pinch events (iOS, iPadOS and a Mac trackpad): not in the DOM typings, and no other engine fires them. */
const GESTURE_EVENTS = ['gesturestart', 'gesturechange', 'gestureend'] as const

/**
 * Starts keeping the browser's page zoom off `doc` (FS-78); returns the function that stops it.
 *
 * The page is an app shell laid out to the screen: zoomed, its bars and panels run off the edges. The CSS half is
 * `touch-action: pan-x pan-y` on html and body (shell.css), which takes pinch and double-tap zoom away and leaves one-finger
 * scrolling. This is the event half, for what CSS does not reach:
 *  - Safari's pinch, which arrives as gesture events: cancelling them stops the zoom where `touch-action` is not honoured
 *    (older iOS) and for a Mac trackpad, which `touch-action` does not cover;
 *  - Ctrl+wheel, which is also what a trackpad pinch is in Chromium and Firefox (Cmd+wheel counts the same here).
 *
 * Only the default is cancelled, nothing is stopped: the view's pinch and wheel zoom the model through the pointer module
 * (`src/input/pointer.ts`) exactly as before. The keyboard's Ctrl + and Ctrl - stay with the browser.
 */
export function installZoomGuards(doc: Document = document): () => void {
  const cancel = (e: Event): void => {
    if (e.cancelable) e.preventDefault()
  }
  const wheel = (e: WheelEvent): void => {
    if ((e.ctrlKey || e.metaKey) && e.cancelable) e.preventDefault()
  }
  // not passive: a passive listener may not cancel, and wheel listeners on the document are passive unless told otherwise
  const active = { passive: false }
  for (const type of GESTURE_EVENTS) doc.addEventListener(type, cancel, active)
  doc.addEventListener('wheel', wheel, active)
  return () => {
    for (const type of GESTURE_EVENTS) doc.removeEventListener(type, cancel)
    doc.removeEventListener('wheel', wheel)
  }
}
