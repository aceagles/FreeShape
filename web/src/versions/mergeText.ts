/**
 * A merge's rows in the words a person knows: feature and parameter names, values with their units. Nothing here shows a
 * content hash or JSON. The labels follow freeshape/history.py, which words a Compare.
 */
import type { Change, Place } from './mergeApi'

const LENGTHS = new Set(
  'depth depth2 radius distance thickness offset spacing diameter counterbore_dia counterbore_depth countersink_dia dx dy dz major pitch length clearance thread_clearance'.split(' '),
)
const ANGLES = new Set('angle rotate draft twist'.split(' '))
const LABELS: Record<string, string> = {
  depth2: 'Second depth',
  op: 'Result',
  second: 'Second direction',
  regions: 'Sketch regions',
  tools: 'Tool parts',
  targets: 'Target parts',
  dx: 'Move X',
  dy: 'Move Y',
  dz: 'Move Z',
  k: 'K-factor',
  major: 'Major diameter',
  expr: 'Value',
  up_to: 'Up to',
}
const VALUES: Record<string, string> = {
  new: 'New',
  add: 'Add',
  remove: 'Remove',
  intersect: 'Intersect',
  union: 'Union',
  subtract: 'Subtract',
  blind: 'Blind',
  through: 'Through all',
  full: 'Full turn',
  up_to_face: 'Up to face',
  up_to_part: 'Up to part',
  up_to_vertex: 'Up to vertex',
  symmetric: 'Symmetric',
}

type Obj = Record<string, unknown>
const isObj = (v: unknown): v is Obj => typeof v === 'object' && v !== null && !Array.isArray(v)
const word = (key: string): string => LABELS[key] ?? key.charAt(0).toUpperCase() + key.slice(1).replace(/_/g, ' ')

/** The setting a key path names, or null for a whole feature or tab. */
export function settingName(key: string[] | null): string | null {
  if (key === null || key.length === 0) return null
  const [head, ...rest] = key
  if (head === 'params') return rest.length === 0 ? 'Settings' : rest.map((k, i) => (i === 0 ? word(k) : word(k).toLowerCase())).join(' ')
  if (head === 'overrides') return rest[0] === 'color' ? 'Colour' : 'Part name'
  if (head === 'position') return 'Place in the list'
  if (head === 'configs') return 'Configurations'
  return word(head!)
}

const decimal = (v: number): string => String(Number(v.toFixed(4)))

function scalar(v: unknown, key: string): string | null {
  if (typeof v === 'boolean') return v ? 'on' : 'off'
  if (typeof v === 'number') return decimal(v) + (LENGTHS.has(key) ? ' mm' : ANGLES.has(key) ? '°' : '')
  if (typeof v !== 'string' || /^(sha\d+:)?[0-9a-f]{32,}$/i.test(v)) return null
  return VALUES[v] ?? (v.length > 40 ? `${v.slice(0, 39)}…` : v)
}

/** A short readable form of the value at `key`, or null when there is none to give (a content hash, a plain structure). */
export function showValue(v: unknown, key: string[] | null): string | null {
  const last = key?.at(-1) ?? ''
  if (key?.[0] === 'position' && typeof v === 'number') return `position ${v + 1}`
  if (last === 'suppressed') return v ? 'Suppressed' : 'Not suppressed'
  if (Array.isArray(v)) {
    if (last === 'color') return `colour ${v.map((c) => (typeof c === 'number' ? decimal(c) : '?')).join(', ')}`
    return `${v.length} selected`
  }
  if (!isObj(v)) return scalar(v, last)
  if (v['kind'] === 'std' && typeof v['name'] === 'string') return v['name']
  if (Array.isArray(v['rows'])) return v['rows'].length === 1 ? '1 configuration' : `${v['rows'].length} configurations`
  // a whole feature, or its settings
  const params = isObj(v['params']) ? v['params'] : v
  const sketch = params['sketch']
  if (isObj(sketch) && isObj(sketch['entities'])) {
    const n = Object.keys(sketch['entities']).length
    return `a sketch of ${n} ${n === 1 ? 'curve' : 'curves'}`
  }
  const settings = Object.entries(params).flatMap(([k, x]) => {
    const shown = k.startsWith('_') || isObj(x) || Array.isArray(x) ? null : scalar(x, k)
    return shown === null || shown === '' ? [] : [`${word(k)} ${shown}`]
  })
  return settings.length > 0 ? settings.slice(0, 3).join(', ') : null
}

/** What a row is about: "Extrude 1 · Depth", "Whole tab". */
export function subject(p: Place): string {
  const feature = p.feature_name ?? (p.feature === null ? null : p.key?.[0] === 'overrides' ? 'A part' : 'A feature')
  const parts = [feature, settingName(p.key)].filter((s): s is string => s !== null)
  if (parts.length > 0) return parts.join(' · ')
  return p.tab === null ? 'Document' : 'Whole tab'
}

/** One change as an instruction: "Add Fillet 1", "Extrude 1 · Depth: 20 mm". */
export function changeLine(c: Change): string {
  if (c.action === 'write') return 'Replace the whole tab'
  if (c.feature === null && c.action === 'add') return 'Add the tab'
  if (c.feature === null && c.action === 'delete') return 'Delete the tab'
  if (c.action === 'add') return `Add ${subject({ ...c, key: null })}`
  if (c.action === 'delete') return `Delete ${subject({ ...c, key: null })}`
  if (c.action === 'move') return `Move ${subject({ ...c, key: null })} in the list`
  if (c.key === null) return `Change ${subject(c)}`
  const value = showValue(c.value, c.key)
  return value === null ? `Change ${subject(c)}` : `${subject(c)}: ${value}`
}

/** `rows` under the tab each is in, in the order the tabs first appear. */
export function byTab<T extends Place>(rows: readonly T[]): Array<{ tab: string; name: string; rows: T[] }> {
  const groups = new Map<string, { tab: string; name: string; rows: T[] }>()
  for (const row of rows) {
    const tab = row.tab ?? ''
    const group = groups.get(tab) ?? { tab, name: row.tab_name ?? 'Document', rows: [] }
    group.rows.push(row)
    groups.set(tab, group)
  }
  return [...groups.values()]
}
