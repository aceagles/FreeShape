import { useCallback, useState } from 'react'
import { ApiError, openDocument } from '../net/api'
import type { ConnectionStore } from '../net/connection'
import { useConnection } from '../net/react'
import { baseWorkspace, pastOf, setWorkspace, useBaseWorkspace, usePast, workspaceOf } from '../net/workspace'
import { closeSession, fetchVersions } from './versionsApi'
import type { Version } from './versionsApi'
import type { Failed } from './mergeApi'
import { createWorkspace, deleteWorkspace, fetchLastChanges, fetchWorkspaces, renameWorkspace } from './workspacesApi'
import type { LastChange, Source, Workspace } from './workspacesApi'

const message = (e: unknown): string => (e instanceof Error ? e.message : 'The server did not answer.')

/** What a New Workspace is made from in the dialog: a Version's id, or the open Workspace's current state. */
export const CURRENT = ''

/** Why a create or rename of `name` was refused. */
function refusal(e: unknown, name: string): string {
  if (!(e instanceof ApiError)) return message(e)
  if (e.status === 409 && /exists/.test(e.message)) return `There is already a Workspace called "${name}".`
  if (e.status === 403) return 'You may not change the Workspaces of this Document.'
  return e.message
}

/**
 * The Workspaces of the open Document: the picker's list, moving between them, and making, renaming and deleting them.
 * The Shell keeps it above what a change of Workspace rebuilds, as it does the Versions.
 */
export function useWorkspaces(store: ConnectionStore, doc: string) {
  const { client } = useConnection(store)
  const current = useBaseWorkspace(doc)
  const past = usePast(doc) !== null
  const [open, setOpen] = useState(false)
  const [rows, setRows] = useState<Workspace[] | null>(null)
  const [changes, setChanges] = useState<Record<string, LastChange>>({})
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  /** The New Workspace dialog: what it starts from and the Versions to choose among; null when it is shut. */
  const [creating, setCreating] = useState<{ from: string; versions: Version[] | null } | null>(null)

  /** The Merge into… dialog is up. */
  const [merging, setMerging] = useState(false)
  /** A feature to go to, once the Workspace and tab it is in are on screen. */
  const [reveal, setReveal] = useState<{ tab: string; feature: string | null } | null>(null)

  const refresh = useCallback(async () => {
    try {
      const list = await fetchWorkspaces(doc)
      setRows(list)
      setChanges(await fetchLastChanges(doc, list))
    } catch (e) {
      setError(`Could not list the Workspaces. ${message(e)}`)
    }
  }, [doc])

  const show = () => {
    setError(null)
    setOpen(true)
    void refresh()
  }

  /** Leave what is on screen for the Workspace `name`, and end this client's part in the sessions left. */
  const switchTo = async (name: string): Promise<boolean> => {
    const left = new Set([workspaceOf(doc), baseWorkspace(doc)])
    setBusy(true)
    setError(null)
    try {
      const reply = await openDocument(doc, name)
      store.move(reply, () => setWorkspace(doc, name))
      left.delete(name)
      // the server refuses to rename or delete a Workspace somebody has open, this client included
      for (const w of left) void closeSession(doc, w, client)
      setOpen(false)
      return true
    } catch (e) {
      setError(e instanceof ApiError && e.status === 404 ? `There is no Workspace "${name}" any more.` : `Could not open "${name}". ${message(e)}`)
      void refresh()
      return false
    } finally {
      setBusy(false)
    }
  }

  const startCreate = (from: string = CURRENT) => {
    setCreating({ from, versions: null })
    fetchVersions(doc).then(
      (versions) => setCreating((c) => c && { ...c, versions }),
      () => setCreating((c) => c && { ...c, versions: [] }),
    )
  }

  /** Make the Workspace and move to it. Resolves to why it was refused, or null. */
  const create = async (name: string, from: string): Promise<string | null> => {
    try {
      let source: Source | undefined
      if (from !== CURRENT) source = { version: from }
      else {
        const head = (await fetchWorkspaces(doc)).find((w) => w.name === baseWorkspace(doc))?.head
        if (head) source = { microversion: head }
        else if (baseWorkspace(doc) !== 'main') return `"${baseWorkspace(doc)}" is no longer there.`
      }
      await createWorkspace(doc, name, source)
    } catch (e) {
      return refusal(e, name)
    }
    setCreating(null)
    if (!(await switchTo(name))) setOpen(true)
    return null
  }

  const rename = async (w: Workspace, name: string): Promise<string | null> => {
    try {
      await renameWorkspace(doc, w.id, name)
    } catch (e) {
      return refusal(e, name)
    }
    await refresh()
    return null
  }

  const remove = async (w: Workspace) => {
    setError(null)
    try {
      await deleteWorkspace(doc, w.id)
    } catch (e) {
      setError(`Could not delete "${w.name}": ${message(e)}`)
    }
    await refresh()
  }

  /** Shut the dialogs and go to what a merge into `target` could not build. */
  const showFailed = async (target: string, failed: Failed) => {
    setMerging(false)
    setOpen(false)
    if (failed.tab === null) return
    if ((target !== baseWorkspace(doc) || pastOf(doc) !== null) && !(await switchTo(target))) {
      setOpen(true)
      return
    }
    setReveal({ tab: failed.tab, feature: failed.feature })
  }

  return { doc, merging, setMerging, reveal, setReveal, showFailed, open, setOpen, show, current, past, rows, changes, error, busy, creating, setCreating, startCreate, create, switchTo, rename, remove }
}

export type WorkspacesApi = ReturnType<typeof useWorkspaces>
