import { useEffect, useState } from 'react'
import type { ConnectionStore } from '../net/connection'
import { DialogArea } from '../shell/DialogArea'
import { explainError } from '../shell/errors'
import type { InstanceEntry } from '../wire'
import { fetchStandardParts, lengthFor, mm, setStandardParamsEdit } from './standardApi'
import type { StandardType } from './standardApi'
import { StandardChoice } from './StandardChoice'
import '../dialog/dialog.css'
import './insert.css'

interface Props {
  store: ConnectionStore
  documentId: string
  documentName: string
  /** The Assembly tab the instance is in. */
  tab: string
  /** A Standard part instance (`standard` is set). */
  instance: InstanceEntry
  /** The edit is being made elsewhere, or none can be (read-only Document). */
  disabled: boolean
  onClose: () => void
}


/**
 * The Edit dialog of a Standard part instance (card I2.8): its size and, for a screw, its length, from the catalogue the pane lists.
 * Apply sends `set_standard_params`; the part is rebuilt where it sits and the Mates on it stay, since they hold the part's named
 * connectors (under the head, and so on), not a place in space.
 */
export function StandardEdit({ store, documentId, documentName, tab, instance, disabled, onClose }: Props) {
  const standard = instance.standard
  const startSize = typeof standard?.params['size'] === 'string' ? standard.params['size'] : null
  const startLength = typeof standard?.params['length'] === 'number' ? standard.params['length'] : null
  const [types, setTypes] = useState<StandardType[] | null>(null)
  const [loadError, setLoadError] = useState<string | null>(null)
  const [size, setSize] = useState<string | null>(startSize)
  const [length, setLength] = useState<number | null>(startLength)
  const [pending, setPending] = useState(false)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    const ctl = new AbortController()
    fetchStandardParts(documentId, tab, ctl.signal).then(setTypes, (e: unknown) => {
      if (!ctl.signal.aborted) setLoadError(explainError(e, documentName))
    })
    return () => ctl.abort()
  }, [documentId, tab, documentName])

  const type = types?.find((t) => t.type === standard?.type) ?? null
  const sizeRow = type?.sizes.find((s) => s.size === size) ?? null
  const unchanged = size === startSize && length === startLength
  const ready = type !== null && size !== null && !disabled && !pending && !unchanged

  const pickSize = (name: string): void => {
    const s = type?.sizes.find((x) => x.size === name)
    if (s === undefined) return
    setSize(name)
    setLength(lengthFor(s, length))
    setError(null)
  }
  const apply = async (): Promise<void> => {
    if (!ready || size === null) return
    setPending(true)
    setError(null)
    try {
      await store.edit(tab, setStandardParamsEdit(instance.id, size, length))
      onClose()
    } catch (e) {
      setError(explainError(e, documentName))
      setPending(false)
    }
  }

  return (
    <DialogArea title="Edit Standard part" onClose={onClose}>
      <div className="insert-body" data-testid="standard-edit">
        <p className="insert-hint">{type === null ? instance.name : `${instance.name}: ${type.label}`}</p>
        <div className="std-scroll">
          {loadError !== null && (
            <p className="dlg-status insert-error" role="alert" data-testid="standard-edit-error">
              {loadError}
            </p>
          )}
          {types === null && loadError === null && <p className="insert-hint">Loading the Standard parts…</p>}
          {types !== null && type === null && <p className="insert-hint">This Standard part's type is not installed, so it cannot be edited.</p>}
          {type !== null && type.sizes.length > 0 && <StandardChoice name="size" label="Size" value={size ?? ''} options={type.sizes.map((s) => [s.size, s.size] as const)} onPick={pickSize} />}
          {sizeRow !== null && sizeRow.lengths.length > 0 && (
            <StandardChoice name="length" label="Length" value={String(length)} options={sizeRow.lengths.map((n) => [String(n), mm(n)] as const)} onPick={(v) => setLength(Number(v))} />
          )}
        </div>
        <div className="insert-actions std-foot">
          <button type="button" className="insert-button insert-primary" data-std-apply="" disabled={!ready} onClick={() => void apply()}>
            Apply
          </button>
          <button type="button" className="insert-button" data-std-cancel="" onClick={onClose}>
            Cancel
          </button>
        </div>
        {error !== null && (
          <p className="dlg-status insert-error" role="alert" data-testid="standard-edit-failed">
            {error}
          </p>
        )}
      </div>
    </DialogArea>
  )
}
