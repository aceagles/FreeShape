import { useEffect, useState, useSyncExternalStore } from 'react'
import { initials, inkOn } from '../presence/presence'
import type { Person } from '../presence/presence'
import { lostText, restoredText, takeEnabled } from './claims'
import type { ClaimsStore } from './ClaimsStore'
import { WatchDrawing } from './WatchDrawing'
import './claims.css'

/** A feature's name for a sentence, from its tab and id. */
export type ClaimViewNames = (tab: string, feature: string) => string

export function useClaims(store: ClaimsStore) {
  return useSyncExternalStore(store.subscribe, store.getState)
}

/** The holder's initials in their colour, as the feature list shows them on a claimed row. */
export function HolderBadge({ name, colour }: { name: string; colour?: string }) {
  return (
    <span className="claim-badge" data-testid="claim-badge" title={`${name} has this open`} aria-label={`${name} has this open`} style={colour ? { background: colour, color: inkOn(colour) } : undefined}>
      {initials(name)}
    </span>
  )
}

/** The colour of a person, from the Workspace's presence list. */
export const colourOf = (people: readonly Person[], person: string): string | undefined => people.find((p) => p.person === person)?.colour

/**
 * The view of a claimed feature: the holder's sketch or dialog preview, drawn as they have it and updated as they work, and the
 * two ways to get it. Request asks them; Take over opens after they refuse, or 20 s after the request goes unanswered.
 */
export function WatchView({ store, nameOf }: { store: ClaimsStore; nameOf: ClaimViewNames }) {
  const { watch: w } = useClaims(store)
  const [now, setNow] = useState(() => Date.now())
  const asked = w?.asked ?? null
  const refused = w?.refused ?? false
  const takeAfterMs = w?.takeAfterMs ?? 0
  // Take over opens by itself when the wait is over: one timer, set at the request
  useEffect(() => {
    if (asked === null || refused) return
    const left = asked + takeAfterMs - Date.now()
    if (left <= 0) return
    const t = setTimeout(() => setNow(Date.now()), left)
    return () => clearTimeout(t)
  }, [asked, refused, takeAfterMs])
  if (w === null) return null
  const can = takeEnabled(w, now)
  const waiting = w.asked !== null && !w.refused && !can
  const feature = nameOf(w.tab, w.feature)
  return (
    <section className="watch-view" role="region" aria-label={`${w.holder.name} is editing ${feature}`} data-testid="watch-view">
      <header className="watch-head">
        <h2 className="watch-title">
          {w.holder.name} is editing {feature}
        </h2>
        <button type="button" className="watch-close" aria-label="Close this view" onClick={() => store.leave()}>
          ×
        </button>
      </header>
      <div className="watch-body">
        {w.sketch !== null ? (
          <WatchDrawing data={w.sketch.data} ok={w.sketch.ok} />
        ) : w.preview !== null ? (
          <p className="watch-preview" data-testid="watch-preview" data-ok={w.preview.ok ? undefined : 'false'}>
            {w.preview.ok ? 'Their change builds.' : `Their change does not build: ${w.preview.error ?? 'no reason given'}`}
          </p>
        ) : (
          <p className="watch-empty">Waiting for {w.holder.name} to make a change.</p>
        )}
      </div>
      <p className="watch-note" role="status" data-testid="watch-note">
        {w.note ?? (waiting ? `Asked ${w.holder.name}. You can take it over if there is no answer in a few seconds.` : '')}
      </p>
      <footer className="watch-actions">
        <button type="button" className="watch-button" onClick={() => store.request()} disabled={waiting}>
          Request
        </button>
        <button type="button" className="watch-button" onClick={() => store.take()} disabled={!can} title={can ? undefined : 'Open after they refuse, or 20 seconds after you ask'}>
          Take over
        </button>
      </footer>
    </section>
  )
}

/** The prompt for someone asking for a feature this client holds: Give hands it over, Keep refuses. */
export function ClaimPrompts({ store, nameOf }: { store: ClaimsStore; nameOf: ClaimViewNames }) {
  const { incoming } = useClaims(store)
  return (
    <>
      {incoming.map((r) => {
        const feature = nameOf(r.tab, r.feature)
        return (
          <div className="claim-banner" role="alertdialog" aria-label={`${r.by.name} asks for ${feature}`} data-testid="claim-prompt" key={`${r.tab}/${r.feature}`}>
            <span className="banner-text">
              {r.by.name} would like to edit {feature}.
            </span>
            <button type="button" className="banner-button" onClick={() => store.answer(r.tab, r.feature, true)}>
              Give
            </button>
            <button type="button" className="banner-button" onClick={() => store.answer(r.tab, r.feature, false)}>
              Keep
            </button>
          </div>
        )
      })}
    </>
  )
}

/** What happened to a claim that was this client's, and where a sketch came from when it was a draft. */
export function ClaimNotices({ store, nameOf }: { store: ClaimsStore; nameOf: ClaimViewNames }) {
  const { lost, restored } = useClaims(store)
  return (
    <>
      {lost !== null && (
        <div className="claim-banner" role="status" data-testid="claim-lost">
          <span className="banner-text">{lostText(nameOf(lost.tab, lost.feature), lost.by, lost.reason, lost.discarded, lost.committed)}</span>
          <button type="button" className="banner-button" onClick={() => store.dismissLost()}>
            Dismiss
          </button>
        </div>
      )}
      {restored !== null && (
        <div className="claim-banner" role="status" data-testid="claim-restored">
          <span className="banner-text">{restoredText(restored.by, restored.updated)}</span>
          <button type="button" className="banner-button" onClick={() => store.dismissRestored()}>
            Dismiss
          </button>
        </div>
      )}
    </>
  )
}
