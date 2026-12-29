import { docPath, json, seg } from './api'

/** An Import job as the server sends it (freeshape/importjob.py, I4.3): the list route's rows and the `import_job` event's `job`. */
export interface ImportJob {
  id: string
  document: string
  tab: string
  person: string
  name: string
  state: 'queued' | 'running' | 'done' | 'failed' | 'cancelled'
  /** reading, shapes, meshes or done while running; empty before it starts. */
  stage: string
  done: number
  total: number
  /** Why it failed or was cancelled; empty otherwise. */
  reason: string
  created: number
}

const STATES = new Set(['queued', 'running', 'done', 'failed', 'cancelled'])

/** The job in `raw`, or null when it is not one (a message from a server of another version). */
export function parseImportJob(raw: unknown): ImportJob | null {
  if (typeof raw !== 'object' || raw === null) return null
  const j = raw as Record<string, unknown>
  if (typeof j.id !== 'string' || typeof j.tab !== 'string' || typeof j.state !== 'string' || !STATES.has(j.state)) return null
  const num = (v: unknown) => (typeof v === 'number' && Number.isFinite(v) ? v : 0)
  const text = (v: unknown) => (typeof v === 'string' ? v : '')
  return {
    id: j.id,
    document: text(j.document),
    tab: j.tab,
    person: text(j.person),
    name: text(j.name),
    state: j.state as ImportJob['state'],
    stage: text(j.stage),
    done: num(j.done),
    total: num(j.total),
    reason: text(j.reason),
    created: num(j.created),
  }
}

const jobPath = (doc: string, tab: string, id: string, verb: 'cancel' | 'retry') => `${docPath(doc)}/tabs/${seg(tab)}/import-jobs/${seg(id)}/${verb}`

/** Every Import job of the Document the server still holds (GET /documents/<id>/import-jobs). */
export async function fetchImportJobs(doc: string, signal?: AbortSignal): Promise<ImportJob[]> {
  const r = await json<{ jobs?: unknown }>('GET', `${docPath(doc)}/import-jobs`, { signal })
  return Array.isArray(r.jobs) ? r.jobs.flatMap((j) => parseImportJob(j) ?? []) : []
}

export const cancelImportJob = (doc: string, tab: string, id: string) => json<unknown>('POST', jobPath(doc, tab, id, 'cancel'), { body: {} })
export const retryImportJob = (doc: string, tab: string, id: string) => json<unknown>('POST', jobPath(doc, tab, id, 'retry'), { body: {} })
