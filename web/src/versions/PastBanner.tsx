import type { Past } from '../net/workspace'

/** Shown under the top bar while a past state is on screen: what it is, and the way back. */
export function PastBanner({ past, busy, onBack }: { past: Past; busy: boolean; onBack: () => void }) {
  return (
    <div className="read-only-banner" role="status" data-testid="past-banner">
      <span className="banner-text">
        Viewing {past.title}, {past.detail}. Read-only.
      </span>
      <button type="button" className="banner-button" disabled={busy} onClick={onBack}>
        Back to Workspace
      </button>
    </div>
  )
}
