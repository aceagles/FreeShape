import { useState } from 'react'
import { Modal, ModalButtons } from '../shell/Modal'

/** Name and note of a new Version. `onCreate` answers why it was refused, or null, which closes the dialog. */
export function CreateVersion({ onCreate, onClose }: { onCreate: (name: string, note: string) => Promise<string | null>; onClose: () => void }) {
  const [name, setName] = useState('')
  const [note, setNote] = useState('')
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const submit = async () => {
    if (busy || name.trim() === '') return
    setBusy(true)
    const refused = await onCreate(name.trim(), note.trim())
    setBusy(false)
    if (refused === null) onClose()
    else setError(refused)
  }
  return (
    <Modal title="Create Version" onClose={onClose}>
      <form
        onSubmit={(e) => {
          e.preventDefault()
          void submit()
        }}
      >
        <label className="modal-field">
          <span className="modal-label">Name</span>
          <input className="modal-input" autoFocus maxLength={100} value={name} onChange={(e) => setName(e.target.value)} />
        </label>
        <label className="modal-field">
          <span className="modal-label">Note</span>
          <input className="modal-input" value={note} onChange={(e) => setNote(e.target.value)} />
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
          { label: 'Create', onClick: () => void submit(), kind: 'primary', disabled: busy || name.trim() === '' },
        ]}
      />
    </Modal>
  )
}
