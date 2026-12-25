/** The three default planes, by the names a sketch's plane param uses. A new sketch starts on one of them when nothing is selected, and the open sketch's plane selector offers them. */
export const DEFAULT_PLANE_NAMES = ['Top', 'Front', 'Right'] as const
export type PlaneName = (typeof DEFAULT_PLANE_NAMES)[number]

/** localStorage key holding the default plane a new sketch was last put on, on this device. */
export const SKETCH_PLANE_KEY = 'freeshape.sketch.plane'

const isPlaneName = (v: unknown): v is PlaneName => (DEFAULT_PLANE_NAMES as readonly unknown[]).includes(v)

/** The default plane a plane reference names ({kind: 'std', name}), or null for a plane feature, a face or nothing. */
export function stdPlaneOf(plane: unknown): PlaneName | null {
  if (typeof plane !== 'object' || plane === null) return null
  const p = plane as Record<string, unknown>
  return p['kind'] === 'std' && isPlaneName(p['name']) ? p['name'] : null
}

/** Whether two plane references are the same reference, whatever order their keys came in. */
export function samePlane(a: unknown, b: unknown): boolean {
  if (a === b) return true
  if (typeof a !== 'object' || typeof b !== 'object' || a === null || b === null) return false
  if (Array.isArray(a) !== Array.isArray(b)) return false
  const x = a as Record<string, unknown>
  const y = b as Record<string, unknown>
  const keys = Object.keys(x)
  return keys.length === Object.keys(y).length && keys.every((k) => k in y && samePlane(x[k], y[k]))
}

/**
 * The plane a new sketch starts on when nothing is selected (FS-78): the default plane the last new sketch on this device
 * was on (however it got there: started with nothing selected, started on that plane selected, or moved with the selector),
 * else Top (the first of the three, and the ground plane of the view the app opens in). The sketch's plane
 * selector changes it afterwards, so a wrong guess costs one tap.
 */
export function startPlane(): PlaneName {
  try {
    const kept = window.localStorage.getItem(SKETCH_PLANE_KEY)
    return isPlaneName(kept) ? kept : 'Top'
  } catch {
    // storage blocked: Top every time
    return 'Top'
  }
}

/** Keep `name` as the plane the next new sketch starts on. A storage that throws is ignored. */
export function rememberPlane(name: PlaneName): void {
  try {
    window.localStorage.setItem(SKETCH_PLANE_KEY, name)
  } catch {
    // nothing kept: the next sketch starts on Top
  }
}
