import { useEffect, useState } from 'react'
import { ApiError } from '../net/api'
import { useMe } from '../net/me'
import { Modal, ModalButtons } from '../shell/Modal'
import { bodyOf, fetchShares, fetchTeams, putShares } from './sharesApi'
import type { Grant, GrantBody, Shares, Team } from './sharesApi'
import './share.css'

type GrantRole = Grant['role']

const sameGrant = (a: GrantBody, b: GrantBody): boolean => a.kind === b.kind && (a.kind === 'person' ? a.email.toLowerCase() === (b as typeof a).email.toLowerCase() : a.id === (b as typeof a).id)

/**
 * The Share dialog of a hosted Document: the owner, the people and teams it is shared with at view or edit, and a field to
 * add one by email (or, for an admin, by team name). Every change sends the whole edited list with PUT .../shares and shows what
 * the server answers. Only the owner and admins may change it: a 403 says so.
 */
export function ShareDialog({ document, onClose }: { document: { id: string; name: string }; onClose: () => void }) {
  const me = useMe()
  const [shares, setShares] = useState<Shares | null>(null)
  const [teams, setTeams] = useState<Team[]>([])
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const [text, setText] = useState('')
  const [role, setRole] = useState<GrantRole>('view')
  const admin = me?.admin === true

  const fail = (e: unknown) => setError(e instanceof ApiError && e.status === 403 ? 'Only the owner can share' : e instanceof Error ? e.message : 'The list could not be saved.')

  useEffect(() => {
    let live = true
    fetchShares(document.id).then(
      (s) => live && setShares(s),
      (e: unknown) => live && fail(e),
    )
    // teams are listed for an admin only (GET /teams is admin-only); everyone else adds people by email
    if (admin) fetchTeams().then((t) => live && setTeams(t), () => {})
    return () => {
      live = false
    }
  }, [document.id, admin])

  /** Send `next` as the whole list. */
  const apply = async (next: GrantBody[]): Promise<boolean> => {
    setBusy(true)
    setError(null)
    try {
      setShares(await putShares(document.id, next))
      return true
    } catch (e) {
      fail(e)
      return false
    } finally {
      setBusy(false)
    }
  }

  const current = (): GrantBody[] => (shares?.grants ?? []).map(bodyOf)

  const add = async () => {
    const who = text.trim()
    if (!who || shares === null) return
    let grant: GrantBody
    if (who.includes('@')) grant = { kind: 'person', email: who, role }
    else {
      const team = teams.find((t) => t.name.toLowerCase() === who.toLowerCase())
      if (!admin) return setError('Enter an email address.')
      if (team === undefined) return setError(`There is no team called "${who}". Enter an email address, or a team name.`)
      grant = { kind: 'team', id: team.id, role }
    }
    if (await apply([...current().filter((g) => !sameGrant(g, grant)), grant])) setText('')
  }

  const setRoleOf = (g: Grant, next: GrantRole) => void apply(current().map((c) => (sameGrant(c, bodyOf(g)) ? { ...c, role: next } : c)))
  const remove = (g: Grant) => void apply(current().filter((c) => !sameGrant(c, bodyOf(g))))

  return (
    <Modal title={`Share "${document.name}"`} onClose={onClose} className="share-dialog">
      {shares === null && error === null && <p className="modal-message">Loading</p>}
      {shares !== null && (
        <>
          <ul className="share-list" aria-label="People with access">
            <li className="share-row" data-testid="share-owner">
              <span className="share-who">
                <span className="share-name">{shares.owner.name || shares.owner.email}</span>
                <span className="share-email">{shares.owner.email}</span>
              </span>
              <span className="share-fixed">Owner</span>
            </li>
            {shares.grants.map((g) => (
              <li key={`${g.kind}:${g.id}`} className="share-row" data-testid="share-grant">
                <span className="share-who">
                  <span className="share-name">{g.name}</span>
                  <span className="share-email">{g.kind === 'team' ? 'Team' : g.email}</span>
                </span>
                <select className="share-role" aria-label={`Access for ${g.name}`} value={g.role} disabled={busy} onChange={(e) => setRoleOf(g, e.target.value as GrantRole)}>
                  <option value="view">Can view</option>
                  <option value="edit">Can edit</option>
                </select>
                <button type="button" className="modal-button" aria-label={`Remove ${g.name}`} disabled={busy} onClick={() => remove(g)}>
                  Remove
                </button>
              </li>
            ))}
          </ul>
          <form
            className="share-add"
            onSubmit={(e) => {
              e.preventDefault()
              void add()
            }}
          >
            <input
              className="modal-input"
              type="text"
              aria-label={admin ? 'Email or team name' : 'Email'}
              placeholder={admin ? 'Email or team name' : 'Email'}
              value={text}
              autoCapitalize="off"
              autoCorrect="off"
              spellCheck={false}
              onChange={(e) => setText(e.target.value)}
            />
            <select className="share-role" aria-label="Access to give" value={role} onChange={(e) => setRole(e.target.value as GrantRole)}>
              <option value="view">Can view</option>
              <option value="edit">Can edit</option>
            </select>
            <button type="submit" className="modal-button" data-kind="primary" disabled={busy || text.trim() === ''}>
              Add
            </button>
          </form>
        </>
      )}
      {error && (
        <p className="modal-error" role="alert">
          {error}
        </p>
      )}
      <ModalButtons buttons={[{ label: 'Done', onClick: onClose, kind: 'primary' }]} />
    </Modal>
  )
}
