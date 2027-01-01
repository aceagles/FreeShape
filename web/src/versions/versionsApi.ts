/**
 * The hosted Versions and history routes. They are about the whole Document, so each says which Workspace it means itself
 * (`bare`, or a query of its own): a past state on screen never leaks into them.
 */
import { docPath, json, openDocument, request, seg } from '../net/api'

/** One row of GET /documents/<id>/versions. `created` is ms since the epoch, or NaN when the server did not say. */
export interface Version {
  id: string
  name: string
  note: string
  person: string
  created: number
  microversion: string
  workspace: string
}

/** One Microversion of GET /documents/<id>/history. */
export interface HistoryItem {
  id: string
  person: string
  created: number
  kind: string
  summary: string[]
}

export interface HistoryPage {
  items: HistoryItem[]
  /** What to send as `before` for the page after this one; null at the end. */
  next: string | null
}

type Raw = Record<string, unknown>
const text = (v: unknown): string => (typeof v === 'string' ? v : '')

/** A person as a reply gives one: a name, or an object that has one. */
export function personName(v: unknown): string {
  if (typeof v === 'string') return v
  const p = (v ?? {}) as Raw
  return text(p.name) || text(p.email)
}

/** A time as a reply gives one: seconds since the epoch, or an ISO string. */
export const time = (v: unknown): number => (typeof v === 'number' ? v * 1000 : Date.parse(text(v)))

const lines = (v: unknown): string[] => (Array.isArray(v) ? v.map(text) : text(v).split('\n')).filter((l) => l !== '')

export async function fetchVersions(doc: string): Promise<Version[]> {
  const out = await json<Raw[] | { versions?: Raw[] }>('GET', `${docPath(doc)}/versions`, { bare: true })
  const rows = Array.isArray(out) ? out : (out.versions ?? [])
  return rows.map((r) => ({
    id: text(r.id),
    name: text(r.name),
    note: text(r.note),
    person: personName(r.person),
    created: time(r.created),
    microversion: text(r.microversion),
    workspace: text(r.workspace),
  }))
}

export const createVersion = (doc: string, body: { name: string; note: string; workspace: string }) =>
  request('POST', `${docPath(doc)}/versions`, { body, bare: true })

export async function fetchHistory(doc: string, workspace: string, before: string | null = null, limit?: number): Promise<HistoryPage> {
  const query = `workspace=${seg(workspace)}${before === null ? '' : `&before=${seg(before)}`}${limit === undefined ? '' : `&limit=${limit}`}`
  const out = await json<{ items?: Raw[]; next?: unknown }>('GET', `${docPath(doc)}/history?${query}`)
  return {
    items: (out.items ?? []).map((r) => ({ id: text(r.id), person: personName(r.person), created: time(r.created), kind: text(r.kind), summary: lines(r.summary) })),
    next: typeof out.next === 'string' ? out.next : null,
  }
}

export const restoreTo = (doc: string, workspace: string, microversion: string) =>
  json<{ unchanged?: boolean }>('POST', `${docPath(doc)}/restore`, { body: { workspace, microversion }, bare: true })

/** Open the read-only session of a past state: `at` is a Microversion id or `v:<version id>`. */
export const openPast = (doc: string, at: string) => openDocument(doc, `@${at}`)

/** Close a session this client has finished with. Nothing to report when it fails: the server closes an idle one itself. */
export const closeSession = (doc: string, workspace: string, client: string): Promise<void> =>
  request('POST', `${docPath(doc)}/close${workspace === 'main' ? '' : `?workspace=${seg(workspace)}`}`, {
    body: {},
    headers: { 'X-Client-Id': client },
    bare: true,
  }).then(
    () => {},
    () => {},
  )

/** The names of the people in a 409 `claimed` reply of restore. */
export function holderNames(body: Record<string, unknown>): string[] {
  const list = Array.isArray(body.holders) ? body.holders : [body.holder]
  const names = list.map((h) => personName((h as Raw | undefined)?.holder ?? h)).filter((n) => n !== '')
  return [...new Set(names)]
}
