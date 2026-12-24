/*
 * Whose key is it (FS-78). The page is not always the app's alone: a proxy or an extension can add its own elements, such as
 * a feedback widget whose comment box sits in a shadow root on a host <div> beside the app's root. A key typed there still
 * reaches the listeners on window and document, and seen from there `e.target` is the host, not the box. Every listener of
 * the app on window or document asks `isForeignKey` first and leaves such a key alone.
 */

/** Where the app is mounted (index.html); null on a page without it, as in a unit test that renders into the body. */
const appRoot = (): HTMLElement | null => document.getElementById('root')

/** The element a key event really came from: inside an open shadow root `e.target` is the root's host at window. */
export function keyOrigin(e: Event): EventTarget | null {
  return e.composedPath()[0] ?? e.target
}

/** Not part of the app: outside its root (the body and the page itself belong to nobody), in a shadow tree, or a custom element. */
function outsideApp(el: Element, root: HTMLElement | null): boolean {
  // an element taken off the page while its key travels (a field that closed itself on Enter) was the app's
  if (el === document.body || el === document.documentElement || !el.isConnected) return false
  // the app has no shadow roots and no custom elements: a closed root shows only its host, often a custom element
  if (el.getRootNode() instanceof ShadowRoot || el.localName.includes('-')) return true
  return root !== null && !root.contains(el)
}

/**
 * True for a key event that belongs to something else on the page, which the app must neither act on nor prevent:
 * it came from an element outside the app's root (a field in an open shadow root, the host of a closed one, a plain input
 * beside the root), or the focus is on such an element. Keys from the body, the window or anything the app rendered
 * (its portals are inside the root) are the app's.
 */
export function isForeignKey(e: Event): boolean {
  const root = appRoot()
  const origin = keyOrigin(e)
  if (origin instanceof Element && outsideApp(origin, root)) return true
  // a key goes to the element with the focus; this catches one sent on from there (the focus of a closed root is its host)
  const focus = document.activeElement
  return focus !== null && outsideApp(focus, root)
}
