/**
 * The hosted merge and compare routes. Both are about the whole Document, so they are `bare`. A merge's source and target
 * are Workspace names; the shapes of a preview's rows are in the docstring of freeshape/hosted/merge_plan.py.
 */
import { docPath, json, seg } from '../net/api'

/** Where a change, clash or skip is. `tab` null is the Document itself; `feature` and `key` null are the whole tab or feature. */
export interface Place {
  tab: string | null
  tab_name: string | null
  feature: string | null
  feature_name: string | null
  key: string[] | null
}

export interface Change extends Place {
  /** set, add, delete, move or write. */
  action: string
  value: unknown
}

/** A value changed on both sides; null is "not there". The source's goes in. */
export interface Clash extends Place {
  base: unknown
  target: unknown
  source: unknown
}

export interface Skip extends Place {
  reason: string
  message: string
}

export interface Rekeyed {
  kind: string
  tab: string | null
  old: string
  new: string
}

export interface Holder {
  person: string | null
  name: string | null
}

export interface Preview {
  base: string
  up_to_date: boolean
  changes: Change[]
  clashes: Clash[]
  skips: Skip[]
  rekeyed: Rekeyed[]
  claimed: Holder[]
  /** The plan's hash: what Apply posts back. */
  plan: string
}

export interface Failed {
  tab: string | null
  feature: string | null
  name: string | null
  error: string | null
}

export interface Report {
  microversion: string
  applied: number | unknown[]
  clashes: Clash[]
  skipped: Skip[]
  failed: Failed[]
}

export const previewMerge = (doc: string, source: string, target: string) =>
  json<Preview>('POST', `${docPath(doc)}/merge/preview`, { body: { source, target }, bare: true })

export const applyMerge = (doc: string, source: string, target: string, plan: string) =>
  json<Report>('POST', `${docPath(doc)}/merge`, { body: { source, target, plan }, bare: true })

export interface FeatureRow {
  kind: 'added' | 'removed' | 'changed'
  id: string
  name: string
  lines: string[]
}

export interface TabRow {
  id: string
  name: string
  /** added, removed, changed, same, not compared or unreadable. */
  status: string
  lines: string[]
  features: FeatureRow[]
  other: string[]
}

/** `old` and `new` are refs: v:<Version id>, m:<Microversion id> or w:<Workspace name>. */
export const compareStates = (doc: string, old: string, next: string) =>
  json<{ tabs: TabRow[] }>('GET', `${docPath(doc)}/compare?old=${seg(old)}&new=${seg(next)}`, { bare: true })
