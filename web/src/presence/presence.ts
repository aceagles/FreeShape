import type { OtherLook, LookItem } from '../viewport/looks'

/** What one person selected, as a client sends it and the server passes it on (card I3.6). The server only bounds its size. */
export interface Pick {
  kind: LookItem['kind']
  part: string | null
  index: number
  key: string | null
}

/** One person of the Workspace, as the server's `presence` message lists them (freeshape/hosted/presence.py). */
export interface Person {
  person: string
  name: string
  /** Their colour: a hex string from the server's palette of 12. */
  colour: string
  /** How many sockets they have open (two tabs of the browser are one person with two clients). */
  clients: number
  /** The tab they are looking at, or null. */
  tab: string | null
  selection: Pick[]
}

/** The most picks one message may carry: the server's own limit. */
export const MAX_PICKS = 500

const KINDS = new Set<string>(['face', 'edge', 'vertex', 'part', 'plane', 'axis', 'region', 'connector', 'canvas'])

function parsePick(raw: unknown): Pick | null {
  if (typeof raw !== 'object' || raw === null) return null
  const p = raw as Record<string, unknown>
  if (typeof p.kind !== 'string' || !KINDS.has(p.kind)) return null
  if (typeof p.index !== 'number' || !Number.isInteger(p.index)) return null
  return { kind: p.kind as Pick['kind'], part: typeof p.part === 'string' ? p.part : null, index: p.index, key: typeof p.key === 'string' ? p.key : null }
}

/** The people of a `presence` message; anything that is not a person is dropped. */
export function parsePeople(raw: unknown): Person[] {
  if (!Array.isArray(raw)) return []
  const out: Person[] = []
  for (const r of raw) {
    if (typeof r !== 'object' || r === null) continue
    const p = r as Record<string, unknown>
    if (typeof p.person !== 'string' || typeof p.colour !== 'string') continue
    const selection = Array.isArray(p.selection) ? p.selection.map(parsePick).filter((x): x is Pick => x !== null) : []
    out.push({ person: p.person, name: typeof p.name === 'string' ? p.name : '', colour: p.colour, clients: typeof p.clients === 'number' ? p.clients : 1, tab: typeof p.tab === 'string' ? p.tab : null, selection })
  }
  return out
}

/** The picks to send for a selection: the fields a viewer needs to draw it, at most the server's limit. */
export function picksOf(items: readonly LookItem[]): Pick[] {
  return items.slice(0, MAX_PICKS).map((i) => ({ kind: i.kind, part: i.part, index: i.index, key: i.key ?? null }))
}

/** Everyone but `meId`: one's own entry is shown as one's own, never as someone else. */
export const othersOf = (people: readonly Person[], meId: string | null): Person[] => people.filter((p) => p.person !== meId)

/** What the others on tab `tab` have selected, in their colours: what the viewport draws under one's own selection. */
export function othersOnTab(people: readonly Person[], meId: string | null, tab: string | null): OtherLook[] {
  if (tab === null) return []
  return othersOf(people, meId)
    .filter((p) => p.tab === tab && p.selection.length > 0)
    .map((p) => ({ colour: p.colour, items: p.selection }))
}

/** The others on each tab, by tab id (the tab bar marks them). */
export function tabMarks(people: readonly Person[], meId: string | null): Map<string, Person[]> {
  const marks = new Map<string, Person[]>()
  for (const p of othersOf(people, meId)) {
    if (p.tab === null) continue
    const on = marks.get(p.tab)
    if (on) on.push(p)
    else marks.set(p.tab, [p])
  }
  return marks
}

/** Up to two letters for a name or an email: the first letters of the first two words, or the first two letters of one. */
export function initials(name: string): string {
  const words = name.split(/[\s@._-]+/).filter((w) => w !== '')
  if (words.length === 0) return '?'
  const letters = words.length === 1 ? [...words[0]!].slice(0, 2) : [[...words[0]!][0]!, [...words[1]!][0]!]
  return letters.join('').toUpperCase()
}

/** Black or white text, whichever reads on `hex`. */
export function inkOn(hex: string): '#000' | '#fff' {
  const m = /^#([0-9a-f]{6})$/i.exec(hex)
  if (!m) return '#fff'
  const n = parseInt(m[1]!, 16)
  const lum = (0.299 * ((n >> 16) & 255) + 0.587 * ((n >> 8) & 255) + 0.114 * (n & 255)) / 255
  return lum > 0.6 ? '#000' : '#fff'
}
