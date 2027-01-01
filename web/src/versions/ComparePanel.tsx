import { useEffect, useState } from 'react'
import { Modal, ModalButtons } from '../shell/Modal'
import { compareStates } from './mergeApi'
import type { TabRow } from './mergeApi'
import { formatTime } from './time'
import { fetchHistory, fetchVersions } from './versionsApi'
import type { HistoryItem, Version } from './versionsApi'
import { fetchWorkspaces } from './workspacesApi'
import './versions.css'

interface Props {
  doc: string
  /** The named Workspace: what "new" starts as, and whose history rows are offered. */
  workspace: string
  onClose: () => void
}

const message = (e: unknown): string => (e instanceof Error ? e.message : 'The server did not answer.')

const STATUS: Record<string, string> = { added: 'Added', removed: 'Removed', changed: 'Changed', same: 'No changes', 'not compared': 'Not compared', unreadable: 'Unreadable' }
const MARK = { added: 'Added', removed: 'Removed', changed: 'Changed' }

interface States {
  versions: Version[]
  workspaces: string[]
  history: HistoryItem[]
}

/** Pick two states of the Document (Versions, Workspaces, history rows) and read what changed from one to the other. */
export function ComparePanel({ doc, workspace, onClose }: Props) {
  const [states, setStates] = useState<States | null>(null)
  const [old, setOld] = useState('')
  const [next, setNext] = useState(`w:${workspace}`)
  /** The reply and the two states it is of: another pair shows Loading until its own arrives. */
  const [reply, setReply] = useState<{ pair: string; tabs?: TabRow[]; error?: string } | null>(null)
  const [listError, setListError] = useState<string | null>(null)
  const pair = `${old} ${next}`
  const answer = reply?.pair === pair ? reply : null
  const tabs = answer?.tabs ?? null
  const error = answer?.error ?? listError

  useEffect(() => {
    Promise.all([fetchVersions(doc), fetchWorkspaces(doc), fetchHistory(doc, workspace, null, 200)]).then(
      ([versions, workspaces, history]) => {
        setStates({ versions, workspaces: workspaces.map((w) => w.name), history: history.items })
        // from the newest Version, or from main when there is none
        const latest = versions.at(-1)
        setOld(latest ? `v:${latest.id}` : 'w:main')
      },
      (e) => setListError(`Could not list the states. ${message(e)}`),
    )
  }, [doc, workspace])

  useEffect(() => {
    if (old === '' || old === next) return
    let current = true
    const pair = `${old} ${next}`
    compareStates(doc, old, next).then(
      (out) => current && setReply({ pair, tabs: out.tabs }),
      (e) => current && setReply({ pair, error: `Could not compare. ${message(e)}` }),
    )
    return () => {
      current = false
    }
  }, [doc, old, next])

  const picker = (label: string, value: string, set: (v: string) => void) => (
    <label className="modal-field">
      <span className="modal-label">{label}</span>
      <select className="modal-input workspaces-from" value={value} onChange={(e) => set(e.target.value)}>
        <optgroup label="Versions">
          {states?.versions.map((v) => (
            <option key={v.id} value={`v:${v.id}`}>
              Version {v.name}
            </option>
          ))}
        </optgroup>
        <optgroup label="Workspaces">
          {(states?.workspaces ?? [workspace]).map((name) => (
            <option key={name} value={`w:${name}`}>
              Workspace {name}
            </option>
          ))}
        </optgroup>
        <optgroup label={`History of ${workspace}`}>
          {states?.history.map((h) => (
            <option key={h.id} value={`m:${h.id}`}>
              {[formatTime(h.created), h.person, h.summary[0]].filter(Boolean).join(' · ')}
            </option>
          ))}
        </optgroup>
      </select>
    </label>
  )

  return (
    <Modal title="Compare" className="merge-modal" onClose={onClose}>
      <div className="merge-ends">
        {picker('Old', old, setOld)}
        {picker('New', next, setNext)}
      </div>
      <div className="merge-body">
        {error && (
          <p className="modal-error" role="alert">
            {error}
          </p>
        )}
        {old === next ? (
          <p className="merge-note">Pick two different states.</p>
        ) : tabs === null ? (
          !error && <p className="merge-note">Loading</p>
        ) : (
          tabs.map((t) => (
            <section key={t.id} aria-label={t.name} data-testid="compare-tab">
              <h3>
                {t.name} <span className="versions-kind">{STATUS[t.status] ?? t.status}</span>
              </h3>
              <ul>
                {[...t.lines, ...t.other].map((line, i) => (
                  <li key={i}>{line}</li>
                ))}
                {t.features.map((f) => (
                  <li key={f.id} data-testid="compare-feature" data-kind={f.kind}>
                    <span className="merge-mark">{MARK[f.kind]}</span> <span className="merge-subject-inline">{f.name}</span>
                    {f.lines.map((line, i) => (
                      <span key={i} className="merge-why">
                        {line}
                      </span>
                    ))}
                  </li>
                ))}
              </ul>
            </section>
          ))
        )}
      </div>
      <ModalButtons buttons={[{ label: 'Close', onClick: onClose }]} />
    </Modal>
  )
}
