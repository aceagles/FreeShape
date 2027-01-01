/**
 * The hosted Workspace routes and the URL that says which Document and Workspace are open. The routes are about the whole
 * Document, so they are `bare`: the Workspace on screen is not added to them.
 */
import { docPath, json, request, seg } from '../net/api'
import { MAIN } from '../net/workspace'
import { fetchHistory, personName, time } from './versionsApi'

/** One row of GET /documents/<id>/workspaces. `created` is ms since the epoch; `head` is null before the first change. */
export interface Workspace {
  id: string
  name: string
  head: string | null
  created: number
  person: string
}

/** When a Workspace's head was made and by whom. */
export interface LastChange {
  person: string
  created: number
}

/** What a new Workspace is made from: absent, main's head. */
export type Source = { version: string } | { microversion: string }

type Raw = Record<string, unknown>

export async function fetchWorkspaces(doc: string): Promise<Workspace[]> {
  const out = await json<{ workspaces?: Raw[] }>('GET', `${docPath(doc)}/workspaces`, { bare: true })
  return (out.workspaces ?? []).map((r) => ({
    id: String(r.id),
    name: String(r.name),
    head: typeof r.head === 'string' ? r.head : null,
    created: time(r.created),
    person: personName(r.person),
  }))
}

/** The newest history row of each Workspace, by name. One that cannot be read is left out: the list still shows. */
export async function fetchLastChanges(doc: string, list: readonly Workspace[]): Promise<Record<string, LastChange>> {
  const found = await Promise.all(
    list.map((w) =>
      fetchHistory(doc, w.name, null, 1).then(
        (page) => [w.name, page.items[0]] as const,
        () => [w.name, undefined] as const,
      ),
    ),
  )
  return Object.fromEntries(found.flatMap(([name, item]) => (item ? [[name, { person: item.person, created: item.created }]] : [])))
}

export const createWorkspace = (doc: string, name: string, from?: Source) => request('POST', `${docPath(doc)}/workspaces`, { body: { name, from }, bare: true })
export const renameWorkspace = (doc: string, id: string, name: string) => request('PATCH', `${docPath(doc)}/workspaces/${seg(id)}`, { body: { name }, bare: true })
export const deleteWorkspace = (doc: string, id: string) => request('DELETE', `${docPath(doc)}/workspaces/${seg(id)}`, { bare: true })

/** Why `name` cannot be a Workspace's (the server's rule), or null. */
export const nameError = (name: string): string | null => (/^[A-Za-z0-9_.-]{1,64}$/.test(name) ? null : "Use 1 to 64 letters, digits, '.', '_' or '-' (no spaces).")

/** The Document and Workspace the page URL names (`?doc=<id>&w=<workspace>`); null without a `doc`. */
export function readAddress(search: string): { doc: string; workspace: string } | null {
  const q = new URLSearchParams(search)
  const doc = q.get('doc')
  return doc === null ? null : { doc, workspace: q.get('w') ?? MAIN }
}

/** Whether ids taken from a URL are ones the server could have: they go into request paths. */
export const validAddress = (a: { doc: string; workspace: string }): boolean => /^[A-Za-z0-9_-]{1,64}$/.test(a.doc) && nameError(a.workspace) === null

/** Put the open Document (null: none) in the page URL, in place: Back and Forward gain no entries. main has no `w`. */
export function writeAddress(doc: string | null, workspace: string): void {
  const url = new URL(window.location.href)
  url.searchParams.delete('doc')
  url.searchParams.delete('w')
  if (doc !== null) {
    url.searchParams.set('doc', doc)
    if (workspace !== MAIN) url.searchParams.set('w', workspace)
  }
  if (url.href !== window.location.href) window.history.replaceState(window.history.state, '', url)
}
