/** One value an undo or redo left alone (an entry of `skipped` in the hosted `undone` reply, freeshape/hosted/undo.py). */
export interface Skipped {
  tab: string | null
  feature: string | null
  key: string | null
  reason: string
  by: string | null
}

const REASONS: Record<string, string> = {
  changed: 'was changed since',
  clash: 'clashes with a later change',
  gone: 'no longer exists',
  exists: 'exists again',
  no_inverse: 'cannot be taken back',
}

/** The `skipped` list of a reply, or [] when it is missing or malformed. */
export function parseSkipped(raw: unknown): Skipped[] {
  if (!Array.isArray(raw)) return []
  return raw.flatMap((r): Skipped[] => {
    if (typeof r !== 'object' || r === null) return []
    const o = r as Record<string, unknown>
    const s = (v: unknown) => (typeof v === 'string' ? v : null)
    return [{ tab: s(o.tab), feature: s(o.feature), key: s(o.key), reason: s(o.reason) ?? 'changed', by: s(o.by) }]
  })
}

/**
 * The words for an `undone` reply that left values alone: one line per skipped value, naming the feature, the value
 * and, when the server knows, the person who changed it. null when nothing was skipped (no notice).
 */
export function undoNotice(verb: 'Undo' | 'Redo', raw: unknown, featureName: (id: string) => string): { title: string; text: string } | null {
  const skipped = parseSkipped(raw)
  if (skipped.length === 0) return null
  const lines = skipped.map((s) => {
    const what = [s.feature !== null ? featureName(s.feature) : null, s.key].filter((x) => x !== null).join(' ')
    const why = REASONS[s.reason] ?? s.reason
    return `${what === '' ? 'A change' : what} ${why}${s.by !== null ? ` (${s.by})` : ''}.`
  })
  return { title: `${verb} skipped ${skipped.length === 1 ? 'a value' : `${skipped.length} values`}`, text: `The rest was done. ${lines.join(' ')}` }
}
