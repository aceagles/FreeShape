import { useState } from 'react'
import { Modal, ModalButtons } from '../shell/Modal'
import { CURRENT } from './useWorkspaces'
import type { Version } from './versionsApi'
import { nameError } from './workspacesApi'

interface Props {
  /** The open Workspace, whose current state is one thing to start from. */
  current: string
  initialFrom: string
  /** Null while they are read. */
  versions: readonly Version[] | null
  /** Answers why it was refused, or null once the Workspace is made. */
  onCreate: (name: string, from: string) => Promise<string | null>
  onClose: () => void
}

/** Name a new Workspace and say what it starts from. */
export function NewWorkspace({ current, initialFrom, versions, onCreate, onClose }: Props) {
  const [name, setName] = useState('')
  const [from, setFrom] = useState(initialFrom)
  const [refused, setRefused] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const trimmed = name.trim()
  const invalid = trimmed === '' ? null : nameError(trimmed)
  const ready = !busy && trimmed !== '' && invalid === null && (from === CURRENT || versions !== null)
  const submit = async () => {
    if (!ready) return
    setBusy(true)
    setRefused(null)
    const why = await onCreate(trimmed, from)
    setBusy(false)
    setRefused(why)
  }
  const error = invalid ?? refused
  return (
    <Modal title="New Workspace" onClose={onClose}>
      <form
        onSubmit={(e) => {
          e.preventDefault()
          void submit()
        }}
      >
        <label className="modal-field">
          <span className="modal-label">Name</span>
          <input
            className="modal-input"
            autoFocus
            maxLength={64}
            autoCapitalize="none"
            autoCorrect="off"
            spellCheck={false}
            value={name}
            onChange={(e) => {
              setName(e.target.value)
              setRefused(null)
            }}
          />
        </label>
        <label className="modal-field">
          <span className="modal-label">From</span>
          <select className="modal-input workspaces-from" value={from} onChange={(e) => setFrom(e.target.value)}>
            <option value={CURRENT}>Current state of {current}</option>
            {versions?.map((v) => (
              <option key={v.id} value={v.id}>
                Version {v.name}
              </option>
            ))}
          </select>
        </label>
        <button type="submit" hidden />
      </form>
      {error && (
        <p className="modal-error" role="alert">
          {error}
        </p>
      )}
      <ModalButtons
        buttons={[
          { label: 'Cancel', onClick: onClose },
          { label: 'Create', onClick: () => void submit(), kind: 'primary', disabled: !ready },
        ]}
      />
    </Modal>
  )
}
