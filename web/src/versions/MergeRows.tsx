import type { Change, Clash, Rekeyed, Skip } from './mergeApi'
import { showValue, subject } from './mergeText'

/** Values changed on both sides: what each side has, with the source's marked as the one that goes in. */
export function ClashList({ clashes, source, target }: { clashes: readonly Clash[]; source: string; target: string }) {
  if (clashes.length === 0) return null
  const side = (value: unknown, clash: Clash, whose: string) => {
    if (value === null || value === undefined) return clash.key?.[0] === 'position' ? 'not in the list' : 'deleted'
    return showValue(value, clash.key) ?? `${whose}'s version`
  }
  return (
    <section aria-label="Clashes">
      <h3>Clashes ({clashes.length})</h3>
      <ul>
        {clashes.map((c, i) => (
          <li key={i} className="merge-clash">
            <span className="merge-subject">
              {c.tab_name ? `${c.tab_name} · ` : ''}
              {subject(c)}
            </span>
            <span className="merge-side" data-wins="">
              {source}: {side(c.source, c, source)} <span className="merge-wins">Goes in</span>
            </span>
            <span className="merge-side">
              {target}: {side(c.target, c, target)}
            </span>
            {c.base !== null && c.base !== undefined && showValue(c.base, c.key) !== null && <span className="merge-why">Before: {showValue(c.base, c.key)}</span>}
          </li>
        ))}
      </ul>
    </section>
  )
}

/** Changes of the source that do not go in, each with why. */
export function SkipList({ skips, target }: { skips: readonly Skip[]; target: string }) {
  if (skips.length === 0) return null
  return (
    <section aria-label="Skipped">
      <h3>Skipped ({skips.length})</h3>
      <ul>
        {skips.map((s, i) => (
          <li key={i}>
            <span className="merge-subject">
              {s.tab_name ? `${s.tab_name} · ` : ''}
              {subject(s)}
            </span>
            <span className="merge-why">{s.message.replace(/\bthe target\b/g, target)}</span>
          </li>
        ))}
      </ul>
    </section>
  )
}

/** Things both sides added under one id: the source's gets a new one. */
export function RekeyedList({ rekeyed, changes, source }: { rekeyed: readonly Rekeyed[]; changes: readonly Change[]; source: string }) {
  if (rekeyed.length === 0) return null
  const named = (r: Rekeyed): string => {
    const change = changes.find((c) => c.action === 'add' && (r.kind === 'tab' ? c.tab === r.new && c.feature === null : c.tab === r.tab && c.feature === r.new))
    const name = r.kind === 'tab' ? change?.tab_name : change?.feature_name
    return name ?? `A ${r.kind}`
  }
  return (
    <section aria-label="Re-keyed ids">
      <h3>Re-keyed ids ({rekeyed.length})</h3>
      <ul>
        {rekeyed.map((r, i) => (
          <li key={i}>
            {named(r)} from {source}: id {r.old} becomes {r.new}
          </li>
        ))}
      </ul>
    </section>
  )
}
