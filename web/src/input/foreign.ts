/*
 * Whose key is it (FS-78). The page is not always the app's alone: a proxy or an extension can add its own elements, such as
 * a feedback widget whose comment box sits in a shadow root on a host <div> beside the app's root. A key typed there still
 * reaches the listeners on window and document, and seen from there `e.target` is the host, not the box. Every listener of
 * the app on window or document asks `isForeignKey` first and leaves such a key alone.
 *
 * Only typing is someone else's. The focus left on a button of the widget (its launcher, after a click on a desktop browser)
 * must not take the keyboard from the app: the pad, the shortcuts and Escape go on working, and only the keys that press
 * that button (Enter, Space) stay with it.
 */

/** Where the app is mounted (index.html); null on a page without it, as in a unit test that renders into the body. */
const appRoot = (): HTMLElement | null => document.getElementById('root')

/** The element a key event really came from: inside an open shadow root `e.target` is the root's host at window. */
export function keyOrigin(e: Event): EventTarget | null {
  return e.composedPath()[0] ?? e.target
}

/** The element with the focus inside `el`, through every open shadow root; `el` itself when it has none or nothing in it has the focus. */
function focusedWithin(el: Element): Element {
  let at = el
  while (at.shadowRoot?.activeElement) at = at.shadowRoot.activeElement
  return at
}

/** Input types that are pressed, not typed into. */
const PRESSED: ReadonlySet<string> = new Set(['button', 'submit', 'reset', 'checkbox', 'radio', 'file', 'image', 'color'])

/** Something typed into: a text-like input, a textarea, a select, an editable element. */
function isTextEntry(el: Element): boolean {
  if (el.localName === 'input') return !PRESSED.has((el as HTMLInputElement).type)
  if (el.localName === 'textarea' || el.localName === 'select') return true
  return (el instanceof HTMLElement && el.isContentEditable) || el.closest('[contenteditable]:not([contenteditable="false"])') !== null
}

/** Something Enter and Space press: a button, a link, a summary, a pressed kind of input. */
const isPressable = (el: Element): boolean =>
  el.localName === 'input' || el.localName === 'button' || el.localName === 'summary' || (el.localName === 'a' && el.hasAttribute('href')) || el.getAttribute('role') === 'button'

/** Not part of the app: outside its root (the body and the page itself belong to nobody), in a shadow tree, or a custom element. */
function outsideApp(el: Element, root: HTMLElement | null): boolean {
  // an element taken off the page while its key travels (a field that closed itself on Enter) was the app's
  if (el === document.body || el === document.documentElement || !el.isConnected) return false
  // the app has no shadow roots and no custom elements
  if (el.getRootNode() instanceof ShadowRoot || el.localName.includes('-')) return true
  return root !== null && !root.contains(el)
}

/** Whether `key`, with `from` as its origin or as the element with the focus, is for `from` and not for the app. */
function keeps(from: Element, key: string, root: HTMLElement | null): boolean {
  const el = focusedWithin(from)
  if (!outsideApp(el, root)) return false
  if (isTextEntry(el)) return true
  if (isPressable(el)) return key === 'Enter' || key === ' '
  // an open shadow root with no focus inside, or an element made focusable itself (a panel): nothing is typed into it
  if (el.shadowRoot !== null || el.hasAttribute('tabindex')) return false
  // what is left has the focus without being focusable: the host of a closed shadow root, whose field cannot be seen
  return true
}

/**
 * True for a key event that belongs to something else on the page, which the app must neither act on nor prevent. Its
 * origin, or the element with the focus, is outside the app (not in its root, or in a shadow tree, or a custom element) and
 * is a text entry (seen through open shadow roots), the host of a closed shadow root, or a button or link when the key is
 * Enter or Space. Keys from the body, the window or anything the app rendered (its portals are inside the root) are the app's.
 */
export function isForeignKey(e: Event): boolean {
  const root = appRoot()
  const key = (e as Partial<KeyboardEvent>).key ?? ''
  const origin = keyOrigin(e)
  if (origin instanceof Element && keeps(origin, key, root)) return true
  // a key goes to the element with the focus; this catches one sent on from there (the focus of a closed root is its host)
  const focus = document.activeElement
  return focus !== null && keeps(focus, key, root)
}
