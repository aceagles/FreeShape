import { useEffect, useState } from 'react'
import { readableError } from '../dialog/selectionFields'
import { ApiError } from '../net/api'
import { Modal, ModalButtons } from '../shell/Modal'
import { applyMerge, previewMerge } from './mergeApi'
import type { Failed, Holder, Preview, Report } from './mergeApi'
import { ClashList, RekeyedList, SkipList } from './MergeRows'
import { byTab, changeLine } from './mergeText'
import { fetchWorkspaces } from './workspacesApi'
import './versions.css'

interface Props {
  doc: string
  /** The open Workspace: the source to start with. */
  current: string
  onClose: () => void
  /** Go to a feature that failed in the target. */
  onShow: (target: string, failed: Failed) => void
}

const message = (e: unknown): string => (e instanceof Error ? e.message : 'The server did not answer.')

const names = (holders: readonly Holder[]): string => [...new Set(holders.map((h) => h.name ?? 'someone'))].join(' and ')

/** Why a preview or apply was refused. */
function refusal(e: unknown): string {
  if (e instanceof ApiError && e.status === 403) return 'You may not merge in this Document.'
  if (e instanceof ApiError && e.status === 400) return 'Pick two different Workspaces that still exist.'
  return message(e)
}

/** Merge one Workspace into another: the preview of what would happen, Apply, then the report of what did. */
export function MergeDialog({ doc, current, onClose, onShow }: Props) {
  const [workspaces, setWorkspaces] = useState<string[]>([current])
  const [source, setSource] = useState(current)
  const [target, setTarget] = useState('main')
  /** The preview and the two Workspaces it is of: another pair shows Loading until its own arrives. */
  const [looked, setLooked] = useState<{ pair: string; preview: Preview } | null>(null)
  const pair = `${source} ${target}`
  const preview = looked?.pair === pair ? looked.preview : null
  const [report, setReport] = useState<Report | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [stale, setStale] = useState(false)
  const [busy, setBusy] = useState(false)
  useEffect(() => {
    fetchWorkspaces(doc).then(
      (list) => setWorkspaces(list.map((w) => w.name)),
      (e) => setError(`Could not list the Workspaces. ${message(e)}`),
    )
  }, [doc])

  /** Preview the pair again: after a stale apply. */
  const [again, setAgain] = useState(0)

  useEffect(() => {
    if (source === target) return
    let live = true
    previewMerge(doc, source, target).then(
      (out) => live && setLooked({ pair: `${source} ${target}`, preview: out }),
      (e) => live && setError(refusal(e)),
    )
    return () => {
      live = false
    }
  }, [doc, source, target, again])

  const apply = async () => {
    if (preview === null) return
    setBusy(true)
    setError(null)
    setStale(false)
    try {
      setReport(await applyMerge(doc, source, target, preview.plan))
    } catch (e) {
      if (e instanceof ApiError && e.status === 409 && e.body.error === 'stale') {
        setStale(true)
        setLooked(null)
        setAgain((n) => n + 1)
      } else if (e instanceof ApiError && e.status === 409 && e.body.error === 'claimed') {
        setLooked({ pair, preview: { ...preview, claimed: (e.body.holders ?? []) as Holder[] } })
      } else setError(`Could not merge. ${refusal(e)}`)
    } finally {
      setBusy(false)
    }
  }

  const picker = (label: string, value: string, set: (v: string) => void) => (
    <label className="modal-field">
      <span className="modal-label">{label}</span>
      <select
        className="modal-input workspaces-from"
        value={value}
        disabled={busy}
        onChange={(e) => {
          setError(null)
          setStale(false)
          setLooked(null)
          set(e.target.value)
        }}
      >
        {[...new Set([value, ...workspaces])].map((name) => (
          <option key={name} value={name}>
            {name}
          </option>
        ))}
      </select>
    </label>
  )

  const blocked = preview !== null && preview.claimed.length > 0
  const ready = preview !== null && !preview.up_to_date && !blocked && !busy
  return (
    <Modal title={report ? `Merged ${source} into ${target}` : 'Merge into…'} className="merge-modal" onClose={busy ? () => {} : onClose}>
      {!report && (
        <div className="merge-ends">
          {picker('From', source, setSource)}
          {picker('Into', target, setTarget)}
        </div>
      )}
      <div className="merge-body">
        {stale && (
          <p className="merge-note" role="status">
            Something changed since the preview. This is the new one.
          </p>
        )}
        {error && (
          <p className="modal-error" role="alert">
            {error}
          </p>
        )}
        {report ? (
          <ReportView report={report} preview={preview} source={source} target={target} onShow={(f) => onShow(target, f)} />
        ) : source === target ? (
          <p className="merge-note">Pick two different Workspaces.</p>
        ) : preview === null ? (
          !error && <p className="merge-note">Loading</p>
        ) : preview.up_to_date ? (
          <p className="merge-note">
            {target} already has everything in {source}.
          </p>
        ) : (
          <>
            {blocked && (
              <p className="modal-error" role="alert">
                {names(preview.claimed)} {new Set(preview.claimed.map((h) => h.name)).size > 1 ? 'are' : 'is'} editing what this would change in {target}. Apply when they have finished.
              </p>
            )}
            <ClashList clashes={preview.clashes} source={source} target={target} />
            <SkipList skips={preview.skips} target={target} />
            <section aria-label="Changes">
              <h3>Changes ({preview.changes.length})</h3>
              {preview.changes.length === 0 && <p className="merge-note">Nothing in {target} changes.</p>}
              {byTab(preview.changes).map((group) => (
                <div key={group.tab}>
                  <h4>{group.name}</h4>
                  <ul>
                    {group.rows.map((c, i) => (
                      <li key={i}>{changeLine(c)}</li>
                    ))}
                  </ul>
                </div>
              ))}
            </section>
            <RekeyedList rekeyed={preview.rekeyed} changes={preview.changes} source={source} />
          </>
        )}
      </div>
      <ModalButtons
        buttons={
          report
            ? [{ label: 'Close', onClick: onClose, kind: 'primary' }]
            : [
                { label: 'Cancel', onClick: onClose, disabled: busy },
                { label: 'Apply', onClick: () => void apply(), kind: 'primary', disabled: !ready },
              ]
        }
      />
    </Modal>
  )
}

interface ReportProps {
  report: Report
  /** The preview that was applied: it names the tabs. */
  preview: Preview | null
  source: string
  target: string
  onShow: (failed: Failed) => void
}

function ReportView({ report, preview, source, target, onShow }: ReportProps) {
  const applied = Array.isArray(report.applied) ? report.applied.length : report.applied
  const tabName = (tab: string | null) => preview?.changes.find((c) => c.tab === tab)?.tab_name ?? null
  return (
    <>
      <p className="merge-note">
        {applied} {applied === 1 ? 'change' : 'changes'} applied.
      </p>
      {report.failed.length > 0 && (
        <section aria-label="Failed">
          <h3>Failed ({report.failed.length})</h3>
          <ul>
            {report.failed.map((f, i) => {
              const label = [tabName(f.tab), f.name ?? 'Whole tab'].filter(Boolean).join(' · ')
              return (
                <li key={i} className="merge-failed">
                  {f.tab === null ? (
                    <span>{label}</span>
                  ) : (
                    <button type="button" className="merge-link" onClick={() => onShow(f)}>
                      {label}
                    </button>
                  )}
                  {f.error && <span className="merge-why">{readableError(f.error)}</span>}
                </li>
              )
            })}
          </ul>
        </section>
      )}
      <ClashList clashes={report.clashes} source={source} target={target} />
      <SkipList skips={report.skipped} target={target} />
    </>
  )
}
