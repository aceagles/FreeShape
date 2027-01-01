import { useState } from 'react'
import { Modal, ModalButtons, ConfirmDialog } from '../shell/Modal'
import { TextPrompt } from '../shell/TextPrompt'
import { MAIN } from '../net/workspace'
import { MergeDialog } from './MergeDialog'
import { NewWorkspace } from './NewWorkspace'
import { formatTime } from './time'
import type { WorkspacesApi } from './useWorkspaces'
import { nameError } from './workspacesApi'
import type { Workspace } from './workspacesApi'
import './versions.css'

interface Props {
  api: WorkspacesApi
  /** True for a person who only views: they may open a Workspace and nothing else. */
  viewOnly: boolean
  /** Why no other Workspace can be opened now (a dialog or sketch is open), or null. */
  blocked: string | null
}

/** The picker of the Document's Workspaces and the dialogs it opens (hosted only). */
export function WorkspacePicker({ api, viewOnly, blocked }: Props) {
  const [renaming, setRenaming] = useState<Workspace | null>(null)
  const [deleting, setDeleting] = useState<Workspace | null>(null)
  const { open, rows, changes, current, past, error, busy, creating } = api
  const disabled = busy || blocked !== null
  const changed = (w: Workspace) => {
    const last = changes[w.name]
    if (last) return `Changed ${formatTime(last.created)} by ${last.person}`
    return [`Made ${formatTime(w.created)}`, w.person].filter(Boolean).join(' by ')
  }
  // one dialog at a time: the picker waits behind the ones it opens
  if (creating) return <NewWorkspace current={current} initialFrom={creating.from} versions={creating.versions} onCreate={api.create} onClose={() => api.setCreating(null)} />
  if (!open) return null
  if (api.merging)
    return (
      <MergeDialog
        doc={api.doc}
        current={current}
        onClose={() => {
          api.setMerging(false)
          api.setOpen(false)
        }}
        onShow={(target, failed) => void api.showFailed(target, failed)}
      />
    )
  if (renaming)
    return (
      <TextPrompt
        title={`Rename "${renaming.name}"`}
        label="Name"
        initial={renaming.name}
        confirmLabel="Rename"
        maxLength={64}
        onSubmit={async (name) => {
          const refused = nameError(name) ?? (await api.rename(renaming, name))
          if (refused !== null) return refused
          setRenaming(null)
        }}
        onCancel={() => setRenaming(null)}
      />
    )
  if (deleting)
    return (
      <ConfirmDialog
        title={`Delete "${deleting.name}"?`}
        message="The Workspace goes from this list. Versions made in it stay and still open."
        confirm={{ label: 'Delete', danger: true }}
        onConfirm={() => {
          setDeleting(null)
          void api.remove(deleting)
        }}
        onCancel={() => setDeleting(null)}
      />
    )
  return (
    <Modal title="Workspaces" className="workspaces-modal" onClose={() => api.setOpen(false)}>
      {blocked && <p className="modal-message">{blocked}</p>}
      {error && (
        <p className="modal-error" role="alert">
          {error}
        </p>
      )}
      {rows === null ? (
        !error && <p className="modal-message">Loading</p>
      ) : (
        <ul className="workspaces-list" aria-label="Workspaces">
          {rows.map((w) => (
            <li key={w.id} className="versions-row" data-testid="workspace-row" data-current={w.name === current ? '' : undefined}>
              <button type="button" className="versions-open" aria-current={w.name === current || undefined} disabled={disabled} onClick={() => (w.name === current && !past ? api.setOpen(false) : void api.switchTo(w.name))}>
                <span className="versions-who">
                  <span className="versions-name">{w.name}</span>
                  {w.name === current && <span className="versions-kind">Open</span>}
                </span>
                <span className="versions-meta">{changed(w)}</span>
                {w.name === current && w.name !== MAIN && !viewOnly && <span className="versions-meta">Open another Workspace to rename or delete this one.</span>}
              </button>
              {w.name !== MAIN && !viewOnly && (
                <>
                  <button type="button" className="versions-restore" aria-label={`Rename ${w.name}`} disabled={busy || w.name === current} onClick={() => setRenaming(w)}>
                    Rename
                  </button>
                  <button type="button" className="versions-restore" aria-label={`Delete ${w.name}`} disabled={busy || w.name === current} onClick={() => setDeleting(w)}>
                    Delete
                  </button>
                </>
              )}
            </li>
          ))}
        </ul>
      )}
      <ModalButtons
        buttons={[
          ...(viewOnly
            ? []
            : [
                { label: 'Merge into…', onClick: () => api.setMerging(true), disabled },
                { label: 'New Workspace', onClick: () => api.startCreate(), disabled },
              ]),
          { label: 'Close', onClick: () => api.setOpen(false) },
        ]}
      />
    </Modal>
  )
}
