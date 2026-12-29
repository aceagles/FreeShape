import { useEffect, useState } from 'react'
import type { ConnectionStore } from '../net/connection'
import { cancelImportJob, fetchImportJobs, retryImportJob } from '../net/importJobs'
import type { ImportJob } from '../net/importJobs'
import { readableError } from '../dialog/selectionFields'

const count = (n: number): string => n.toLocaleString('en-GB')

/** The jobs of the Document by id, kept current by the list route (on mount and after every hello) and by `import_job` events. */
export function useImportJobs(store: ConnectionStore, doc: string): ReadonlyMap<string, ImportJob> {
  const [jobs, setJobs] = useState<ReadonlyMap<string, ImportJob>>(new Map())
  useEffect(() => {
    let live = true
    // The job carries no ordering field, so order by arrival: an event heard after a list request started is newer than that
    // request's reply, and the reply must neither drop nor overwrite it. `seq` counts events and requests together.
    let seq = 0
    let applied = 0
    const heard = new Map<string, { job: ImportJob; at: number }>()
    const finished = (job: ImportJob) => job.state === 'done' || job.state === 'cancelled'
    const put = (job: ImportJob) =>
      setJobs((m) => {
        const next = new Map(m)
        if (finished(job)) next.delete(job.id)
        else next.set(job.id, job)
        return next
      })
    const load = () => {
      const started = ++seq
      fetchImportJobs(doc)
        .then((list) => {
          // a reply older than one already applied is stale; so is anything once the hook has gone
          if (!live || started < applied) return
          applied = started
          const next = new Map<string, ImportJob>()
          for (const j of list) if (!finished(j)) next.set(j.id, j)
          for (const [id, e] of heard) {
            if (e.at < started) heard.delete(id) // this reply already reflects it
            else if (finished(e.job)) next.delete(id)
            else next.set(id, e.job)
          }
          setJobs(next)
        })
        .catch(() => {})
    }
    const off = store.onImportJob((job) => {
      if (job.document !== '' && job.document !== doc) return
      heard.set(job.id, { job, at: ++seq })
      put(job)
    })
    const offHello = store.onHello(load)
    load()
    // events that came before this hook subscribed (the rows mount once a tab is chosen) are as new as the first list request
    for (const job of store.recentImportJobs()) {
      if (job.document !== '' && job.document !== doc) continue
      heard.set(job.id, { job, at: seq })
      put(job)
    }
    return () => {
      live = false
      off()
      offHello()
    }
  }, [store, doc])
  return jobs
}

/** What a job's row says about its state. `ahead` is how many imports of the Document run or wait before it. */
export function jobStatus(job: ImportJob, ahead: number): string {
  if (job.state === 'queued') return ahead > 0 ? `Queued behind ${ahead} ${ahead === 1 ? 'import' : 'imports'}` : 'Queued'
  if (job.state === 'failed') return job.reason === '' ? 'The import failed' : (readableError(job.reason) ?? job.reason)
  const of = job.total > 0 ? ` ${count(job.done)} of ${count(job.total)}` : ''
  switch (job.stage) {
    case 'shapes':
      return `Building shapes${of}`
    case 'meshes':
      return `Making meshes${of}`
    case 'storing':
      return `Storing the results${of}`
    case 'done':
      return 'Finishing up'
    default:
      return 'Reading the file'
  }
}

/** The bar's fill, 0 to 1, or null while the job gives no count to fill it by. */
const fraction = (job: ImportJob): number | null =>
  job.state === 'running' && (job.stage === 'shapes' || job.stage === 'meshes' || job.stage === 'storing') && job.total > 0 ? Math.min(1, job.done / job.total) : null

/**
 * The rows for the Import jobs of tab `tab` that are queued, running or failed: file name, state in words, a progress bar and
 * Cancel; a failed row has its reason with Retry and Remove. Rendered as `<li>`s, to follow the last feature of the list.
 * The row for a finished job goes away; the Import feature of the tab's new revision replaces it.
 */
export function ImportJobRows({ store, doc, tab }: { store: ConnectionStore; doc: string; tab: string }) {
  const jobs = useImportJobs(store, doc)
  const [removed, setRemoved] = useState<ReadonlySet<string>>(new Set())
  const [problem, setProblem] = useState<{ id: string; text: string } | null>(null)
  const all = [...jobs.values()].sort((a, b) => a.created - b.created)
  const shown = all.filter((j) => j.tab === tab && !(j.state === 'failed' && removed.has(j.id)))
  const act = (job: ImportJob, call: typeof cancelImportJob) => {
    setProblem(null)
    call(doc, job.tab, job.id).catch((e: unknown) => setProblem({ id: job.id, text: e instanceof Error ? e.message : 'The server did not answer' }))
  }
  return (
    <>
      {shown.map((job) => {
        const ahead = all.filter((o) => o.id !== job.id && (o.state === 'running' || (o.state === 'queued' && o.created < job.created))).length
        const value = fraction(job)
        return (
          <li key={`import-job:${job.id}`} className="import-job" data-testid="import-job" data-state={job.state} aria-label={`Import ${job.name}`}>
            <div className="import-job-name">{job.name}</div>
            <div className="import-job-status" role="status">{jobStatus(job, ahead)}</div>
            {job.state !== 'failed' && <progress className="import-job-bar" aria-label={`Importing ${job.name}`} max={1} value={value ?? undefined} />}
            {problem?.id === job.id && <div className="import-job-problem">{problem.text}</div>}
            <div className="import-job-actions">
              {job.state === 'failed' ? (
                <>
                  <button type="button" onClick={() => {
                    setRemoved((s) => { const n = new Set(s); n.delete(job.id); return n })
                    act(job, retryImportJob)
                  }}>Retry</button>
                  <button type="button" onClick={() => {
                    setRemoved((s) => new Set(s).add(job.id))
                    act(job, cancelImportJob)
                  }}>Remove</button>
                </>
              ) : (
                <button type="button" onClick={() => act(job, cancelImportJob)}>Cancel</button>
              )}
            </div>
          </li>
        )
      })}
    </>
  )
}
