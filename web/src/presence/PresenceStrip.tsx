import type { ConnectionStore } from '../net/connection'
import { useMe } from '../net/me'
import { initials, inkOn } from './presence'
import { usePeople } from './usePresence'
import './presence.css'

/** Avatars shown before the rest fold into "+N": the top bar is narrow at 1024 px. */
const SHOWN = 4

/**
 * Who is in the Workspace: one round avatar per person, their initials in their colour, oneself first and once. Hidden in
 * folder mode (no identity, no presence message) and when nobody is listed yet.
 */
export function PresenceStrip({ store }: { store: ConnectionStore }) {
  const me = useMe()
  const people = usePeople(store)
  if (me === null || people.length === 0) return null
  const ordered = [...people.filter((p) => p.person === me.id), ...people.filter((p) => p.person !== me.id)]
  const shown = ordered.slice(0, SHOWN)
  const more = ordered.slice(SHOWN)
  return (
    <div className="presence-strip" role="group" aria-label="People present" data-testid="presence-strip">
      {shown.map((p) => (
        <span
          key={p.person}
          className="presence-avatar"
          data-testid="presence-avatar"
          data-self={p.person === me.id ? '' : undefined}
          style={{ background: p.colour, color: inkOn(p.colour) }}
          title={p.person === me.id ? `${p.name || 'You'} (you)` : p.name}
        >
          {initials(p.name)}
        </span>
      ))}
      {more.length > 0 && (
        <span className="presence-avatar presence-more" data-testid="presence-more" title={more.map((p) => p.name).join(', ')}>
          +{more.length}
        </span>
      )}
    </div>
  )
}
