import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { docPath, json } from '../net/api'
import type { ConnectionStore, TabInfo } from '../net/connection'
import { useConnection } from '../net/react'
import { isForeignKey } from '../input/foreign'
import { Icon, paths } from './icons'
import './linkUpdates.css'

/** One linked Document of GET /documents/<id>/link-updates (hosted, freeshape/hosted/cross_links.py). */
export interface LinkEntry {
  document: string
  /** Null for a Document this person cannot view. */
  name: string | null
  pinned: string | null
  latest: string | null
  update_available: boolean
  error: string | null
  tabs: string[]
  sources: { tab: string; id: string; pinned: string | null; update_available: boolean }[]
}

/** How long after the last revision to ask again, so a burst of edits asks once. */
const SETTLE_MS = 300

/**
 * The links of the open Document to other Documents. Asked for when the shell opens it (and again for each Workspace or
 * past state, which builds the shell anew), once the tabs' revisions have settled after an edit, and when the window
 * takes the focus (a new Version in the other Document changes nothing here). No polling. `enabled` is false in folder
 * mode, which has no such route.
 */
export function useLinkUpdates(store: ConnectionStore, doc: string, enabled: boolean) {
  const { client, revisions } = useConnection(store)
  const [links, setLinks] = useState<LinkEntry[]>([])
  const [busy, setBusy] = useState<string | null>(null)
  const [failure, setFailure] = useState<string | null>(null)
  const turn = useRef(0)
  const asked = useRef(false)
  const url = `${docPath(doc)}/link-updates`
  const state = Object.entries(revisions)
    .map(([tab, rev]) => `${tab}:${rev}`)
    .join()

  const refresh = useCallback(async () => {
    const mine = ++turn.current
    try {
      const got = await json<{ links?: LinkEntry[] }>('GET', url)
      if (mine === turn.current) setLinks(got.links ?? [])
    } catch {
      // the notice keeps what it had: the next edit or focus asks again
    }
  }, [url])

  useEffect(() => {
    if (!enabled || state === '') return
    const wait = setTimeout(
      () => {
        asked.current = true
        void refresh()
      },
      asked.current ? SETTLE_MS : 0,
    )
    return () => clearTimeout(wait)
  }, [enabled, refresh, state])

  useEffect(() => {
    if (!enabled) return
    const on = () => void refresh()
    window.addEventListener('focus', on)
    return () => window.removeEventListener('focus', on)
  }, [enabled, refresh])

  /** Move every source from `document` to its newest Version. */
  const update = async (document: string) => {
    setBusy(document)
    setFailure(null)
    try {
      await json('POST', url, { body: { document }, headers: { 'X-Client-Id': client } })
    } catch (e) {
      setFailure(e instanceof Error ? e.message : 'The server did not answer.')
    }
    await refresh()
    setBusy(null)
  }

  /** The features or instances of `tab` whose source has a newer Version. */
  const outdated = useMemo(() => {
    const byTab = new Map<string, Set<string>>()
    for (const s of links.flatMap((l) => l.sources)) {
      if (!s.update_available) continue
      byTab.set(s.tab, (byTab.get(s.tab) ?? new Set()).add(s.id))
    }
    return (tab: string | null): ReadonlySet<string> | undefined => (tab === null ? undefined : byTab.get(tab))
  }, [links])

  return { shown: links.filter((l) => l.update_available || l.error !== null), busy, failure, update, outdated }
}

export type LinkUpdatesApi = ReturnType<typeof useLinkUpdates>

/**
 * The top bar's notice of linked Documents that have a newer Version or cannot be read: a button, there only while
 * there is something to say, and the list under it. `canUpdate` is false for a view-only person, a past state and a
 * Document open read-only: the list shows without Update.
 */
export function LinkUpdates({ api, tabs, canUpdate }: { api: LinkUpdatesApi; tabs: readonly TabInfo[]; canUpdate: boolean }) {
  const [at, setAt] = useState<{ top: number; right: number } | null>(null)
  useEffect(() => {
    if (at === null) return
    const on = (e: KeyboardEvent) => e.key === 'Escape' && !isForeignKey(e) && setAt(null)
    window.addEventListener('keydown', on)
    return () => window.removeEventListener('keydown', on)
  }, [at])
  if (api.shown.length === 0) return null
  const count = api.shown.length
  const label = `Linked Documents: ${count} to look at`
  return (
    <>
      <button
        type="button"
        className="icon-button updates-button"
        aria-label={label}
        title={label}
        aria-haspopup="dialog"
        aria-expanded={at !== null}
        onClick={(e) => {
          const box = e.currentTarget.getBoundingClientRect()
          setAt(at ? null : { top: box.bottom + 4, right: Math.max(8, window.innerWidth - box.right) })
        }}
      >
        <Icon d={paths.refresh} />
        <span className="updates-count">{count}</span>
      </button>
      {at !== null && (
        <>
          <div className="popover-scrim" onPointerDown={() => setAt(null)} />
          <div className="updates-panel" role="dialog" aria-label="Linked Documents" style={at}>
            <h2 className="updates-title">Linked Documents</h2>
            <ul className="updates-list">
              {api.shown.map((l) => {
                const name = l.name ?? 'A Document you cannot view'
                const used = l.tabs.map((id) => tabs.find((t) => t.id === id)?.name ?? id).join(', ')
                return (
                  <li key={l.document} className="updates-entry" data-link={l.document}>
                    <div className="updates-text">
                      <span className="updates-name">{name}</span>
                      {l.update_available && (
                        <span className="updates-versions">
                          Version {l.pinned} → {l.latest}
                        </span>
                      )}
                      <span className="updates-used">Used in {used}</span>
                      {l.error !== null && <span className="updates-error">{l.error}</span>}
                    </div>
                    {canUpdate && l.error === null && l.update_available && (
                      <button type="button" className="banner-button" aria-label={`Update ${name}`} disabled={api.busy !== null} onClick={() => void api.update(l.document)}>
                        {api.busy === l.document ? 'Updating…' : 'Update'}
                      </button>
                    )}
                  </li>
                )
              })}
            </ul>
            {api.failure !== null && (
              <p className="updates-error" role="alert">
                {api.failure}
              </p>
            )}
          </div>
        </>
      )}
    </>
  )
}
