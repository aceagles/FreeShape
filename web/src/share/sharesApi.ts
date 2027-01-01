import { docPath, json } from '../net/api'

/** One grant of GET /documents/<id>/shares. A team grant has no email. */
export interface Grant {
  kind: 'person' | 'team'
  id: string
  name: string
  email: string | null
  role: 'view' | 'edit'
}

export interface Shares {
  owner: { id: string; name: string; email: string }
  grants: Grant[]
}

export interface Team {
  id: string
  name: string
}

/** The body of PUT: a person is named by email, a team by id. */
export type GrantBody = { kind: 'person'; email: string; role: 'view' | 'edit' } | { kind: 'team'; id: string; role: 'view' | 'edit' }

export const fetchShares = (doc: string) => json<Shares>('GET', `${docPath(doc)}/shares`, { bare: true })
export const putShares = (doc: string, grants: GrantBody[]) => json<Shares>('PUT', `${docPath(doc)}/shares`, { body: { grants }, bare: true })
/** Admin only: a non-admin gets 403. */
export const fetchTeams = async (): Promise<Team[]> => (await json<{ teams: Team[] }>('GET', '/teams')).teams

export const bodyOf = (g: Grant): GrantBody => (g.kind === 'person' ? { kind: 'person', email: g.email ?? '', role: g.role } : { kind: 'team', id: g.id, role: g.role })
