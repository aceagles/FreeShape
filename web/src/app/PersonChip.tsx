import { useMe } from '../net/me'
import '../share/share.css'

/** The signed-in person's name in a top bar, in hosted mode only. */
export function PersonChip() {
  const me = useMe()
  if (me === null) return null
  return (
    <span className="person-chip" data-testid="person-chip" title={me.email}>
      {me.name || me.email}
    </span>
  )
}
