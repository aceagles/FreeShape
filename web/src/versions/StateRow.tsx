import type { ReactNode } from 'react'
import type { Target } from './useVersions'

interface Props {
  target: Target
  testId: string
  current: boolean
  disabled: boolean
  onView: (t: Target) => void
  onRestore?: (t: Target) => void
  children: ReactNode
}

/** One row of the panel: tapping it opens the state read-only; Restore writes it back. */
export function StateRow({ target, testId, current, disabled, onView, onRestore, children }: Props) {
  return (
    <li className="versions-row" data-testid={testId} data-current={current ? '' : undefined}>
      <button type="button" className="versions-open" aria-current={current || undefined} disabled={disabled} onClick={() => onView(target)}>
        {children}
      </button>
      {onRestore && (
        <button type="button" className="versions-restore" aria-label={`Restore ${target.title}`} disabled={disabled} onClick={() => onRestore(target)}>
          Restore
        </button>
      )}
    </li>
  )
}
