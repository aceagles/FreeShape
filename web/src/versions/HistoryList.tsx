import { formatTime } from './time'
import { StateRow } from './StateRow'
import { historyTarget } from './useVersions'
import type { Target } from './useVersions'
import type { HistoryItem } from './versionsApi'

/** What a row that is not a plain edit is called. */
const KIND: Record<string, string> = { merge: 'Merged', restore: 'Restored', import: 'Imported' }

interface Props {
  items: readonly HistoryItem[]
  /** The Microversion on screen, when a past state is. */
  shown: string | null
  disabled: boolean
  onView: (t: Target) => void
  /** Absent for a person who may not restore. */
  onRestore?: (t: Target) => void
}

/** The Workspace's Microversions, newest first: who, when and what changed. */
export function HistoryList({ items, shown, disabled, onView, onRestore }: Props) {
  return (
    <ul className="versions-list" aria-label="History">
      {items.map((h) => (
        <StateRow key={h.id} testId="history-row" target={historyTarget(h)} current={shown === h.id} disabled={disabled} onView={onView} onRestore={onRestore}>
          <span className="versions-who">
            <span className="versions-name">{h.person}</span>
            {KIND[h.kind] && <span className="versions-kind">{KIND[h.kind]}</span>}
          </span>
          <span className="versions-meta">{formatTime(h.created)}</span>
          {h.summary.map((line, i) => (
            <span key={i} className="versions-summary">
              {line}
            </span>
          ))}
        </StateRow>
      ))}
    </ul>
  )
}
