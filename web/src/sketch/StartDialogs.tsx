import { Modal, ModalButtons } from '../shell/Modal'

/** Cancel on a sketch with changes: asks before the changes are thrown away. */
export function DiscardSketch({ onDiscard, onKeep }: { onDiscard: () => void; onKeep: () => void }) {
  return (
    <Modal title="Discard this sketch?" onClose={onKeep}>
      <p className="modal-message">The changes made in this sketch are thrown away and cannot be recovered.</p>
      <ModalButtons buttons={[{ label: 'Keep sketching', onClick: onKeep }, { label: 'Discard', onClick: onDiscard, kind: 'danger' }]} />
    </Modal>
  )
}
