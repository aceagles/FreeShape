import type { SelectionItem } from '../selection/store'
import { fetchRefs } from '../dialog/selectionFields'
import { DEFAULT_PLANE_NAMES, startPlane } from './plane'
import type { SketchStore } from './store'

export { DEFAULT_PLANE_NAMES }

/**
 * Where the selection says a new sketch goes: a plane (a default plane or one of the studio's) as a sketch's `plane` param
 * stores it, or a planar face (the refs route turns it into the plane reference). Null when the selection is not exactly one
 * plane or face.
 */
export function sketchSite(items: readonly SelectionItem[]): { plane: Record<string, unknown> } | { face: Record<string, unknown> } | null {
  const only = items.length === 1 ? items[0]! : null
  if (only === null) return null
  if (only.kind === 'plane' && only.key !== null) {
    return (DEFAULT_PLANE_NAMES as readonly string[]).includes(only.key) ? { plane: { kind: 'std', name: only.key } } : { plane: { kind: 'plane', fid: only.key } }
  }
  if (only.kind === 'face' && only.part !== null) return { face: { part: only.part, kind: 'face', index: only.index + 1, want: ['plane'] } }
  return null
}

/**
 * The Sketch tool (card I7.13). With a plane or a planar face selected it opens a new sketch there; with nothing usable
 * selected it opens one on `startPlane()` without asking (FS-78: the sketch's plane selector changes the plane afterwards).
 * Returns null when the open was sent; a face that is not flat, or a refused request, returns the sentence to show.
 */
export async function startSketch(o: { store: SketchStore; document: string; tab: string; items: readonly SelectionItem[] }): Promise<string | null> {
  const site = sketchSite(o.items) ?? { plane: { kind: 'std', name: startPlane() } }
  if ('plane' in site) {
    o.store.open({ document: o.document, tab: o.tab, plane: site.plane })
    return null
  }
  const reply = await fetchRefs(o.document, o.tab, [site.face])
  const got = reply.items[0]
  if (got === undefined) return 'The server gave no answer for that face.'
  if (!got.ok) return got.reason
  // the refs route's "plane" item for a face is already the whole plane reference ({kind: 'face', face, origin, xdir});
  // wrapping it again made the server read a plane reference as a face reference and refuse the open (F12)
  o.store.open({ document: o.document, tab: o.tab, plane: got.ref as Record<string, unknown> })
  return null
}
