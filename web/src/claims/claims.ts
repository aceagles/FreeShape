import { parseSketchData } from '../sketch/wire'
import type { SketchData } from '../sketch/wire'

/** Who holds (or asked for) a feature, as the server names a person. */
export interface Who {
  person: string
  name: string
}

/** A claim as the server's `claimed`, `watching` and `claim.granted` messages carry it. */
export interface Claim {
  tab: string
  feature: string
  holder: Who
  /** ISO 8601, when the holder took it. */
  since: string
}

/** The seconds after a request with no answer when Take over opens (the server's TAKE_AFTER; each `claim.asked` repeats it). */
export const TAKE_AFTER_S = 20

const isObj = (v: unknown): v is Record<string, unknown> => typeof v === 'object' && v !== null && !Array.isArray(v)

export const claimKey = (tab: string, feature: string): string => `${tab}/${feature}`

export function parseWho(raw: unknown): Who | null {
  if (!isObj(raw) || typeof raw.person !== 'string') return null
  return { person: raw.person, name: typeof raw.name === 'string' && raw.name !== '' ? raw.name : 'Someone' }
}

/** The tab, feature, holder and time of a claim message; null when one is missing. */
export function parseClaim(m: unknown): Claim | null {
  if (!isObj(m) || typeof m.tab !== 'string' || typeof m.feature !== 'string') return null
  const holder = parseWho(m.holder)
  if (holder === null) return null
  return { tab: m.tab, feature: m.feature, holder, since: typeof m.since === 'string' ? m.since : '' }
}

/** The holder's sketch as a watcher draws it: the solved geometry and whether it solved. */
export interface WatchSketch {
  data: SketchData
  ok: boolean
}

/** The holder's newest dialog preview, as `watch.preview` reports it. */
export interface WatchPreview {
  ok: boolean
  error: string | null
}

/** What `watch.sketch` brings, laid over what is drawn: `sketch.changed` replaces it, a drag move moves points and radii. */
export function applyWatchSketch(now: WatchSketch | null, m: Record<string, unknown>): WatchSketch | null {
  if (m.of === 'sketch.changed') {
    const data = parseSketchData(m.sketch)
    if (data === null) return now
    const status = m.status
    return { data, ok: !(isObj(status) && status.ok === false) }
  }
  if (m.of === 'sketch.drag.moved' && now !== null) {
    const points = { ...now.data.points }
    if (isObj(m.points)) {
      for (const [id, p] of Object.entries(m.points)) {
        if (Array.isArray(p) && p.length === 2 && typeof p[0] === 'number' && typeof p[1] === 'number') points[id] = [p[0], p[1]]
      }
    }
    const entities = { ...now.data.entities }
    if (isObj(m.radii)) {
      for (const [id, r] of Object.entries(m.radii)) {
        const e = entities[id]
        if (e !== undefined && typeof r === 'number') entities[id] = { ...e, r }
      }
    }
    return { ...now, data: { ...now.data, points, entities } }
  }
  return now
}

export function parseWatchPreview(m: Record<string, unknown>): WatchPreview {
  return { ok: m.ok !== false, error: typeof m.error === 'string' ? m.error : null }
}

/** A time from the server (ISO 8601 Z) as a person reads it: the clock time today, else the day too. '' when it is not a time. */
export function whenText(iso: string, now: Date = new Date()): string {
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return ''
  const time = d.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })
  if (d.toDateString() === now.toDateString()) return time
  return `${d.toLocaleDateString([], { day: 'numeric', month: 'short' })}, ${time}`
}

/** Take over opens after a refusal, or `takeAfterMs` after the request was made (asked is when, in ms; null before a request). */
export function takeEnabled(w: { refused: boolean; asked: number | null; takeAfterMs: number }, now: number): boolean {
  return w.refused || (w.asked !== null && now - w.asked >= w.takeAfterMs)
}

/** What a former holder is told: who took the feature, and what became of what they had open. */
export function lostText(feature: string, by: Who | null, reason: 'granted' | 'taken', discarded: boolean, committed: boolean | undefined): string {
  const who = by?.name ?? 'Someone'
  const head = reason === 'granted' ? `You gave ${feature} to ${who}.` : `${who} took over ${feature}.`
  if (committed === true) return `${head} Your sketch was saved.`
  if (discarded) return `${head} Your changes were discarded.`
  return `${head} No changes were lost.`
}

/** The note a sketch opened from someone's draft carries. */
export function restoredText(by: Who, updated: string): string {
  const when = whenText(updated)
  return `Restored from ${by.name}'s draft${when === '' ? '' : `, ${when}`}.`
}
