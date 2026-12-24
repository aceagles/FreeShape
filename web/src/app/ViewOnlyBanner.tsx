import type { Owner } from '../net/me'
import { VIEW_ONLY_REASON } from '../net/me'

/** Shown under the top bar while the person has only view access to the open Document. No edit control is on, and there is nothing to take over. */
export function ViewOnlyBanner({ name, owner }: { name: string; owner?: Owner | null }) {
  return (
    <div className="read-only-banner" role="status" data-testid="view-only-banner">
      <span className="banner-text">
        {VIEW_ONLY_REASON}: "{name}" is shared with you to view{owner ? `. Ask ${owner.name || owner.email} for edit access to change it` : ''}.
      </span>
    </div>
  )
}
