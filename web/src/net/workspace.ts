/**
 * Which Workspace of each Document this client is on: the one place that knows it. `documentUrl` adds it to a Document's
 * URL and `documentMessage` to a socket message, so no caller does either by hand. main (the default, and all folder mode
 * has) adds nothing. A past state is the read-only session `@<microversion>`, kept beside the named Workspace it was
 * opened from, which is the one to go back to.
 */
import { useSyncExternalStore } from 'react'

export const MAIN = 'main'

/** A past state being looked at: its Microversion, and what the banner calls it. */
export interface Past {
  at: string
  title: string
  detail: string
}

const named = new Map<string, string>()
const past = new Map<string, Past>()
const listeners = new Set<() => void>()
const changed = () => listeners.forEach((l) => l())
const subscribe = (l: () => void): (() => void) => {
  listeners.add(l)
  return () => listeners.delete(l)
}

/** The named Workspace: where Back to Workspace goes, and whose history and restore are meant. */
export const baseWorkspace = (doc: string): string => named.get(doc) ?? MAIN
export const pastOf = (doc: string): Past | null => past.get(doc) ?? null
/** What the server is told: `@<microversion>` for a past state, else the named Workspace. */
export const workspaceOf = (doc: string): string => {
  const p = past.get(doc)
  return p ? `@${p.at}` : baseWorkspace(doc)
}

/** Go to a named Workspace, out of any past state. */
export function setWorkspace(doc: string, workspace: string): void {
  if (workspace === MAIN) named.delete(doc)
  else named.set(doc, workspace)
  past.delete(doc)
  changed()
}
/** Look at a past state of the Workspace. */
export function setPast(doc: string, state: Past): void {
  past.set(doc, state)
  changed()
}

export const useWorkspace = (doc: string): string => useSyncExternalStore(subscribe, () => workspaceOf(doc))
export const useBaseWorkspace = (doc: string): string => useSyncExternalStore(subscribe, () => baseWorkspace(doc))
export const usePast = (doc: string): Past | null => useSyncExternalStore(subscribe, () => pastOf(doc))

/** `url` with ?workspace= when it is a Document's and that Document is off main. A URL that already says which is left alone. */
export function documentUrl(url: string): string {
  const id = /^\/documents\/([^/?]+)/.exec(url)?.[1]
  if (id === undefined || /[?&](workspace|at)=/.test(url)) return url
  const workspace = workspaceOf(decodeURIComponent(id))
  return workspace === MAIN ? url : `${url}${url.includes('?') ? '&' : '?'}workspace=${encodeURIComponent(workspace)}`
}

/** A socket message with "workspace" added when it names a Document that is off main. */
export function documentMessage(msg: object): object {
  const m = msg as { document?: unknown; workspace?: unknown }
  if (typeof m.document !== 'string' || m.workspace !== undefined) return msg
  const workspace = workspaceOf(m.document)
  return workspace === MAIN ? msg : { ...msg, workspace }
}
