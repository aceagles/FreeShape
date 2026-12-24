import { json, tabPath } from '../net/api'

/** One size of a Standard part type: its name ("M5"), the lengths it comes in (mm; none for a nut or washer) and the length the desktop starts on. */
export interface StandardSize {
  size: string
  lengths: readonly number[]
  defaultLength: number | null
}

/** One Standard part type of the installed Plugins, as GET .../assembly/standard-parts lists it. */
export interface StandardType {
  type: string
  label: string
  category: string
  sizes: readonly StandardSize[]
}

const isRecord = (v: unknown): v is Record<string, unknown> => typeof v === 'object' && v !== null && !Array.isArray(v)

/** Reads the route's answer; a row that is not what the route documents is left out, and an answer with no `types` list is an error. */
export function decodeStandardParts(body: unknown): StandardType[] {
  if (!isRecord(body) || !Array.isArray(body.types)) throw new Error('The server sent a Standard parts list this page cannot read.')
  const out: StandardType[] = []
  for (const t of body.types) {
    if (!isRecord(t) || typeof t.type !== 'string' || typeof t.label !== 'string' || !Array.isArray(t.sizes)) continue
    const sizes: StandardSize[] = []
    for (const s of t.sizes) {
      if (!isRecord(s) || typeof s.size !== 'string') continue
      const lengths = Array.isArray(s.lengths) ? s.lengths.filter((n): n is number => typeof n === 'number') : []
      sizes.push({
        size: s.size,
        lengths,
        defaultLength: typeof s.default_length === 'number' ? s.default_length : null,
      })
    }
    out.push({
      type: t.type,
      label: t.label,
      category: typeof t.category === 'string' ? t.category : 'Other',
      sizes,
    })
  }
  return out
}

export async function fetchStandardParts(doc: string, tab: string, signal?: AbortSignal): Promise<StandardType[]> {
  return decodeStandardParts(
    await json<unknown>('GET', `${tabPath(doc, tab)}/assembly/standard-parts`, {
      signal,
    }),
  )
}

/** The `insert_standard` edit with no picks: `quantity` free instances of the type at this size (and length, for a type that has one). */
export function insertStandardEdit(type: string, size: string, length: number | null, quantity: number): Record<string, unknown> {
  return {
    op: 'insert_standard',
    type,
    params: { size, ...(length === null ? {} : { length }) },
    quantity,
  }
}

/** The length the pane shows after a size change: the one it had when the new size has it, else the new size's default. */
export function lengthFor(size: StandardSize, keep: number | null): number | null {
  if (size.lengths.length === 0) return null
  if (keep !== null && size.lengths.includes(keep)) return keep
  return size.defaultLength ?? size.lengths[0] ?? null
}

/** A quantity the engine takes: a whole number of at least 1 (and at most 999, so a slip on the pad cannot ask for thousands of instances). */
export function parseQuantity(text: string): number | null {
  const t = text.trim()
  if (!/^\d{1,3}$/.test(t)) return null
  const n = Number(t)
  return n >= 1 ? n : null
}
