import { json, tabPath } from '../net/api'
import type { SelectionItem } from '../selection/store'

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

/** A hole the plan found: the instance, its edge (1-based, as the edit takes it), the diameter (mm) and the centre (world, mm). */
export interface PlanTarget {
  instance: string
  edge: number
  diameter: number
  centre: readonly number[]
}

/** The holes of one size: the lengths the type comes in at that size and the one the plan starts on. */
export interface PlanGroup {
  size: string
  targets: PlanTarget[]
  lengths: readonly number[]
  defaultLength: number | null
}

/** What `insert_standard` would do with the picks (POST .../assembly/standard-plan). No groups and no unmatched: no pick found a hole. */
export interface StandardPlan {
  groups: PlanGroup[]
  unmatched: PlanTarget[]
}

/** A hole pick as the edit and the plan take it (the instance, the kind and the element's 1-based index). */
export interface HolePick {
  instance: string
  kind: 'face' | 'edge'
  index: number
  point?: readonly number[]
}

/** The picks of a selection that can name a hole: faces and edges on instances. A round face carries where it was picked, which chooses its end. */
export function holePicks(items: readonly SelectionItem[]): HolePick[] {
  const out: HolePick[] = []
  for (const i of items) {
    if (i.instance === undefined || i.index < 0 || (i.kind !== 'face' && i.kind !== 'edge')) continue
    out.push({ instance: i.instance, kind: i.kind, index: i.index + 1, ...(i.kind === 'face' && i.point !== undefined ? { point: i.point } : {}) })
  }
  return out
}

const num = (v: unknown): number => (typeof v === 'number' && Number.isFinite(v) ? v : 0)

function decodeTarget(t: unknown): PlanTarget | null {
  if (!isRecord(t) || typeof t.instance !== 'string') return null
  return { instance: t.instance, edge: num(t.edge), diameter: num(t.diameter), centre: Array.isArray(t.centre) ? t.centre.map(num) : [] }
}

/** Reads the plan route's answer; a reply with no `groups` list is an error. */
export function decodeStandardPlan(body: unknown): StandardPlan {
  if (!isRecord(body) || !Array.isArray(body.groups) || !Array.isArray(body.unmatched)) throw new Error('The server sent a Standard part plan this page cannot read.')
  const targets = (list: unknown[]): PlanTarget[] => list.flatMap((t) => decodeTarget(t) ?? [])
  const groups: PlanGroup[] = []
  for (const g of body.groups) {
    if (!isRecord(g) || typeof g.size !== 'string' || !Array.isArray(g.targets)) continue
    groups.push({
      size: g.size,
      targets: targets(g.targets),
      lengths: Array.isArray(g.lengths) ? g.lengths.filter((n): n is number => typeof n === 'number') : [],
      defaultLength: typeof g.default_length === 'number' ? g.default_length : null,
    })
  }
  return { groups, unmatched: targets(body.unmatched) }
}

/** Asks what inserting `type` onto these picks would do. A query: nothing changes. */
export async function planStandard(doc: string, tab: string, type: string, picks: readonly HolePick[], signal?: AbortSignal): Promise<StandardPlan> {
  return decodeStandardPlan(await json<unknown>('POST', `${tabPath(doc, tab)}/assembly/standard-plan`, { body: { type, picks }, signal }))
}

const plural = (n: number, one: string, many: string): string => `${n} ${n === 1 ? one : many}`

/** The pane's summary of a plan: "2 holes, M5", "3 holes, M5 and M6", plus any pick that is not a hole the type fits; none before a pick. */
export function planSummary(plan: StandardPlan | null, picks: number): string {
  if (picks === 0) return 'Pick hole edges or round faces in the view.'
  if (plan === null) return 'Looking for holes…'
  const found = plan.groups.reduce((n, g) => n + g.targets.length, 0)
  const miss = plan.unmatched.length
  const missing = miss === 0 ? '' : `, ${plural(miss, 'hole', 'holes')} not matched to a size`
  if (found === 0) return miss === 0 ? 'No hole found in the picks.' : `No hole matches a size: ${plural(miss, 'hole', 'holes')} picked.`
  const sizes = plan.groups.map((g) => g.size)
  return `${plural(found, 'hole', 'holes')}, ${sizes.length > 1 ? `${sizes.slice(0, -1).join(', ')} and ${sizes[sizes.length - 1]}` : sizes[0]}${missing}`
}

/** `insert_standard` with hole picks: one instance and one Mate per hole found. `lengths` ({size: mm}) overrides the plan's default length of a size. */
export function insertOntoHolesEdit(type: string, picks: readonly HolePick[], lengths: Readonly<Record<string, number>>): Record<string, unknown> {
  return { op: 'insert_standard', type, picks, ...(Object.keys(lengths).length === 0 ? {} : { lengths }) }
}

/** The `set_standard_params` edit of the Edit dialog: the new size and length of one Standard part instance. */
export function setStandardParamsEdit(instance: string, size: string, length: number | null): Record<string, unknown> {
  return { op: 'set_standard_params', ids: [instance], params: { size, ...(length === null ? {} : { length }) } }
}

/** A length as the pane's lists show it: "16 mm", "12.5 mm". */
export const mm = (n: number): string => `${Number.isInteger(n) ? n : n.toFixed(1)} mm`
