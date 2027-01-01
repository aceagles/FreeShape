import { useEffect, useLayoutEffect, useRef, useState } from 'react'
import { Icon, paths } from '../shell/icons'
import { ConfirmDialog } from '../shell/Modal'
import { ComparePanel } from './ComparePanel'
import { CreateVersion } from './CreateVersion'
import { HistoryList } from './HistoryList'
import { StateRow } from './StateRow'
import { formatTime } from './time'
import { versionTarget } from './useVersions'
import type { Target, VersionsApi } from './useVersions'
import './versions.css'

/** How near the end of the panel the next page of history is asked for, in px. */
const NEAR_END = 120

interface Props {
  api: VersionsApi
  /** True for a person who only views: no Create Version and no Restore. */
  viewOnly: boolean
  /** Why no other state can be opened or restored now (a dialog or sketch is open), or null. */
  blocked: string | null
  /** Make a new Workspace from a Version. */
  onBranch: (versionId: string) => void
}

/** The Versions of the Document, and under them the Workspace's history, in a column beside the view (hosted only). */
export function VersionsPanel({ api, viewOnly, blocked, onBranch }: Props) {
  const [creating, setCreating] = useState(false)
  const [comparing, setComparing] = useState(false)
  const body = useRef<HTMLDivElement>(null)
  const { versions, items, next, past, busy, error, confirming, scrollRef, more } = api
  const disabled = busy || blocked !== null
  const restore = viewOnly ? undefined : (t: Target) => api.setConfirming(t)
  const nearEnd = (el: HTMLElement) => el.scrollHeight - el.scrollTop - el.clientHeight < NEAR_END
  useLayoutEffect(() => {
    if (body.current) body.current.scrollTop = scrollRef.current
  }, [scrollRef])
  // a first page too short to scroll: ask for the next at once
  useEffect(() => {
    const el = body.current
    if (el && el.clientHeight > 0 && nearEnd(el)) void more()
  })
  const shown = past === null ? null : past.at
  return (
    <aside className="versions-panel" aria-label="Versions and history">
      <header className="versions-head">
        <h2>Versions</h2>
        {!viewOnly && (
          <button type="button" className="versions-create" disabled={past !== null} onClick={() => setCreating(true)}>
            Create Version
          </button>
        )}
        <button type="button" className="icon-button" aria-label="Close Versions" onClick={() => api.setOpen(false)}>
          <Icon d={paths.close} />
        </button>
      </header>
      <button type="button" className="versions-more" onClick={() => setComparing(true)}>
        Compare…
      </button>
      {blocked && <p className="versions-note">{blocked}</p>}
      {error && (
        <p className="versions-error" role="alert">
          {error}
        </p>
      )}
      <div
        className="versions-body"
        data-testid="versions-body"
        ref={body}
        onScroll={(e) => {
          scrollRef.current = e.currentTarget.scrollTop
          if (nearEnd(e.currentTarget)) void more()
        }}
      >
        {versions === null || items === null ? (
          !error && <p className="versions-note">Loading</p>
        ) : (
          <>
            {versions.length === 0 ? (
              <p className="versions-note">No Versions yet.</p>
            ) : (
              <ul className="versions-list" aria-label="Versions">
                {versions.map((v) => (
                  <StateRow key={v.id} testId="version-row" target={versionTarget(v)} current={shown === v.microversion} disabled={disabled} onView={(t) => void api.view(t)} onRestore={restore} onBranch={viewOnly ? undefined : () => onBranch(v.id)}>
                    <span className="versions-name">{v.name}</span>
                    {v.note && <span className="versions-summary">{v.note}</span>}
                    <span className="versions-meta">
                      {v.person} · {formatTime(v.created)}
                    </span>
                  </StateRow>
                ))}
              </ul>
            )}
            <h3>History</h3>
            <HistoryList items={items} shown={shown} disabled={disabled} onView={(t) => void api.view(t)} onRestore={restore} />
            {next !== null && (
              <button type="button" className="versions-more" onClick={() => void more()}>
                Show older
              </button>
            )}
          </>
        )}
      </div>
      {comparing && <ComparePanel doc={api.doc} workspace={api.workspace} onClose={() => setComparing(false)} />}
      {creating && <CreateVersion onCreate={api.create} onClose={() => setCreating(false)} />}
      {confirming && (
        <ConfirmDialog
          title="Restore?"
          message={`The Workspace is put back to ${confirming.title} (${confirming.detail}) as a new change. Nothing is removed from the history.`}
          confirm={{ label: 'Restore' }}
          onConfirm={() => void api.restore(confirming)}
          onCancel={() => api.setConfirming(null)}
        />
      )}
    </aside>
  )
}
