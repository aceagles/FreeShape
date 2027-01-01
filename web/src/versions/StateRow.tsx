import type { ReactNode } from 'react'
import type { Target } from './useVersions'

interface Props {
  target: Target
  testId: string
  current: boolean
  disabled: boolean
  onView: (t: Target) => void
  onRestore?: (t: Target) => void
  /** A Version row for a person who may edit: make a Workspace from it. The buttons then sit under the text. */
  onBranch?: () => void
  children: ReactNode
}

/** One row of the panel: tapping it opens the state read-only; Restore writes it back, Branch starts a Workspace at it. */
export function StateRow({ target, testId, current, disabled, onView, onRestore, onBranch, children }: Props) {
  return (
    <li className="versions-row" data-testid={testId} data-current={current ? '' : undefined} data-branch={onBranch ? '' : undefined}>
      <button type="button" className="versions-open" aria-current={current || undefined} disabled={disabled} onClick={() => onView(target)}>
        {children}
      </button>
      {onBranch && (
        <button type="button" className="versions-branch" aria-label={`Branch from here: ${target.title}`} disabled={disabled} onClick={onBranch}>
          Branch from here
        </button>
      )}
      {onRestore && (
        <button type="button" className="versions-restore" aria-label={`Restore ${target.title}`} disabled={disabled} onClick={() => onRestore(target)}>
          Restore
        </button>
      )}
    </li>
  )
}
