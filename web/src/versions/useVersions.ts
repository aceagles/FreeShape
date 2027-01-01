import { useCallback, useEffect, useRef, useState } from 'react'
import { ApiError, fetchDocumentTabs, openDocument } from '../net/api'
import type { ConnectionStore } from '../net/connection'
import { useConnection } from '../net/react'
import { baseWorkspace, pastOf, setPast, setWorkspace, useBaseWorkspace, usePast } from '../net/workspace'
import { closeSession, createVersion, fetchHistory, fetchVersions, holderNames, openPast, restoreTo } from './versionsApi'
import type { HistoryItem, Version } from './versionsApi'
import { formatTime } from './time'

/** A state a row stands for: what to open (`at`), what to restore to, and what to call it. */
export interface Target {
  at: string
  microversion: string
  title: string
  detail: string
}

export const versionTarget = (v: Version): Target => ({ at: `v:${v.id}`, microversion: v.microversion, title: `Version "${v.name}"`, detail: `${v.person}, ${formatTime(v.created)}` })
export const historyTarget = (h: HistoryItem): Target => ({ at: h.id, microversion: h.id, title: `the state of ${formatTime(h.created)}`, detail: `changed by ${h.person}` })

/** How long the model must be still before the history is asked again. */
const SETTLE_MS = 400

const message = (e: unknown): string => (e instanceof Error ? e.message : 'The server did not answer.')

/**
 * The Versions and history of the open Document and what can be done with them. The Shell keeps it above what a change of
 * Workspace rebuilds, so the lists, the pages already read and the scroll position outlast opening a past state.
 */
export function useVersions(store: ConnectionStore, doc: string, enabled: boolean) {
  const { revisions, client } = useConnection(store)
  const past = usePast(doc)
  const [open, setOpen] = useState(false)
  const [versions, setVersions] = useState<Version[] | null>(null)
  const [items, setItems] = useState<HistoryItem[] | null>(null)
  const [next, setNext] = useState<string | null>(null)
  // what an action was refused with stays until the next action; a failed read only until a read works
  const [error, setError] = useState<string | null>(null)
  const [readError, setReadError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const [confirming, setConfirming] = useState<Target | null>(null)
  const scrollRef = useRef(0)
  const paging = useRef(false)
  // the history is the named Workspace's: another one starts its list again
  const base = useBaseWorkspace(doc)
  const [listed, setListed] = useState(base)
  if (listed !== base) {
    setListed(base)
    setItems(null)
    setNext(null)
  }
  /** The rows held, for a refresh to add to. */
  const held = useRef<HistoryItem[] | null>(null)
  useEffect(() => {
    held.current = items
  })
  const shown = enabled && open

  /** Read the Versions and the newest page; rows already read stay under the new ones. */
  const refresh = useCallback(async () => {
    try {
      const [list, page] = await Promise.all([fetchVersions(doc), fetchHistory(doc, base)])
      if (baseWorkspace(doc) !== base) return
      setVersions(list)
      const old = held.current
      const known = old === null || old.length === 0 ? -1 : page.items.findIndex((i) => i.id === old[0]!.id)
      if (known < 0) {
        setItems(page.items)
        setNext(page.next)
      } else setItems([...page.items.slice(0, known), ...old!])
      setReadError(null)
    } catch (e) {
      setReadError(message(e))
    }
  }, [doc, base])

  // on opening the panel, and again after the model has moved (a past state never moves)
  const moved = past === null ? JSON.stringify(revisions) : null
  const wasShown = useRef(false)
  useEffect(() => {
    if (!shown) {
      wasShown.current = false
      return
    }
    const t = setTimeout(() => void refresh(), wasShown.current ? SETTLE_MS : 0)
    wasShown.current = true
    return () => clearTimeout(t)
  }, [shown, moved, refresh])

  const more = async () => {
    if (paging.current || next === null) return
    paging.current = true
    try {
      const page = await fetchHistory(doc, base, next)
      if (baseWorkspace(doc) !== base) return
      setItems((old) => [...(old ?? []), ...page.items])
      setNext(page.next)
    } catch (e) {
      setReadError(message(e))
    } finally {
      paging.current = false
    }
  }

  /** Show `target` read-only. */
  const view = async (target: Target) => {
    setBusy(true)
    setError(null)
    const left = pastOf(doc)
    // the state already on screen under another row's name: only the banner changes
    if (left !== null && left.at === target.microversion) {
      setPast(doc, { at: left.at, title: target.title, detail: target.detail })
      setBusy(false)
      return
    }
    try {
      const reply = await openPast(doc, target.at)
      const at = reply.at ?? target.microversion
      store.move(reply, () => setPast(doc, { at, title: target.title, detail: target.detail }))
      if (left !== null && left.at !== at) void closeSession(doc, `@${left.at}`, client)
    } catch (e) {
      setError(`Could not open ${target.title}. ${message(e)}`)
    } finally {
      setBusy(false)
    }
  }

  /** Leave the past state for the Workspace it was opened from. */
  const back = async () => {
    const left = pastOf(doc)
    if (left === null) return
    const base = baseWorkspace(doc)
    setBusy(true)
    try {
      const reply = await openDocument(doc, base)
      store.move(reply, () => setWorkspace(doc, base))
      void closeSession(doc, `@${left.at}`, client)
      setError(null)
    } catch (e) {
      setError(`Could not go back to the Workspace. ${message(e)}`)
    } finally {
      setBusy(false)
    }
  }

  const restore = async (target: Target) => {
    setConfirming(null)
    setBusy(true)
    setError(null)
    try {
      const reply = await restoreTo(doc, baseWorkspace(doc), target.microversion)
      if (pastOf(doc) !== null) await back()
      else {
        store.setTabs((await fetchDocumentTabs(doc)).tabs)
        store.reload()
      }
      await refresh()
      if (reply.unchanged) setError('Nothing to restore: the Workspace is already like that.')
    } catch (e) {
      if (e instanceof ApiError && e.status === 409 && e.body.error === 'claimed') {
        const names = holderNames(e.body)
        setError(`Cannot restore: ${names.length > 0 ? names.join(' and ') : 'someone'} ${names.length > 1 ? 'are' : 'is'} editing what it would change. Try again when they have finished.`)
      } else setError(`Could not restore. ${message(e)}`)
    } finally {
      setBusy(false)
    }
  }

  /** Name the head of the Workspace. Resolves to why it was refused, or null. */
  const create = async (name: string, note: string): Promise<string | null> => {
    try {
      await createVersion(doc, { name, note, workspace: baseWorkspace(doc) })
    } catch (e) {
      if (!(e instanceof ApiError)) return message(e)
      if (e.status === 409) return `There is already a Version called "${name}".`
      if (e.status === 400) return 'A name needs 1 to 100 characters.'
      if (e.status === 403) return 'You may not create Versions of this Document.'
      return e.message
    }
    await refresh()
    return null
  }

  return { doc, workspace: base, open, setOpen, past, versions, items, next, error: error ?? readError, busy, confirming, setConfirming, scrollRef, more, view, back, restore, create }
}

export type VersionsApi = ReturnType<typeof useVersions>
