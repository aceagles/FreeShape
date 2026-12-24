import { createContext, useContext } from 'react'

/** The person the hosted server says is signed in: GET /me. */
export interface Me {
  id: string
  email: string
  name: string
  admin: boolean
}

/** A person's role on a Document, as the hosted server reports it (freeshape/hosted/access.py). */
export type Role = 'owner' | 'admin' | 'edit' | 'view'

/** Who a Document belongs to, from a row of the hosted GET /documents. */
export interface Owner {
  name: string
  email: string
}

/**
 * Ask the server who this is. A 404 means folder mode (the route does not exist there), so the answer is null and
 * every hosted-only control stays hidden. Any other failure is null too: without an identity there is nothing to show.
 */
export async function fetchMe(signal?: AbortSignal): Promise<Me | null> {
  try {
    const res = await fetch('/me', { signal })
    if (!res.ok) return null
    const body = (await res.json()) as Partial<Me>
    if (typeof body.email !== 'string' || typeof body.name !== 'string') return null
    return { id: String(body.id ?? ''), email: body.email, name: body.name, admin: body.admin === true }
  } catch {
    return null
  }
}

/** Who is signed in, or null in folder mode. Set once by App. */
export const MeContext = createContext<Me | null>(null)
export const useMe = (): Me | null => useContext(MeContext)

/** True for a role that may not edit. A missing role (folder mode, an older server) edits as before. */
export const isViewOnly = (role: Role | null | undefined): boolean => role === 'view'
/** True for a role that may change who a Document is shared with. */
export const canShare = (role: Role | null | undefined): boolean => role === 'owner' || role === 'admin'

/** The reason shown on every disabled edit control of a view-only Document. */
export const VIEW_ONLY_REASON = 'You can only view this Document'

export const roleLabel = (role: Role): string => ({ owner: 'Owner', admin: 'Admin', edit: 'Can edit', view: 'View only' })[role]
