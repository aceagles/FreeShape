import { useState } from 'react'
import { useStudioParts } from '../assembly/PartPicker'
import type { ConnectionStore } from '../net/connection'
import { Modal, ModalButtons } from '../shell/Modal'
import { SHEET_SIZES, type NewDrawingRequest, type Orientation, type SheetSize } from './drawingApi'
import './newDrawing.css'

interface Props {
  store: ConnectionStore
  documentId: string
  tabs: readonly { id: string; kind: string; name: string }[]
  /** Called with the request; return a message to show in the dialog (it stays), or nothing to close. */
  onCreate: (req: NewDrawingRequest) => Promise<string | void>
  onCancel: () => void
}

const WHOLE = ''

/**
 * The new-drawing dialog (adding a Drawing tab): the source (a Part Studio of this Document, then one of its parts or the whole Part
 * Studio), the sheet size and orientation, and whether to lay out the standard views. Another Document's parts are not offered.
 */
export function NewDrawing({ store, documentId, tabs, onCreate, onCancel }: Props) {
  const studios = useStudioParts(store, documentId, tabs)
  const [studioTab, setStudioTab] = useState<string | null>(null)
  /** undefined: not chosen yet (the first part); null: the whole Part Studio */
  const [part, setPart] = useState<string | null | undefined>(undefined)
  const [size, setSize] = useState<SheetSize>('A3')
  const [orientation, setOrientation] = useState<Orientation>('landscape')
  const [layout, setLayout] = useState(true)
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)

  const studio = studios.find((s) => s.tab === studioTab) ?? studios[0]
  const parts = studio?.parts ?? null
  const chosen = part === undefined || (part !== null && !parts?.some((p) => p.id === part)) ? (parts?.[0]?.id ?? null) : part
  const ready = studio !== undefined && parts !== null && parts.length > 0
  const submit = async () => {
    if (!ready || studio === undefined || busy) return
    setBusy(true)
    setError(null)
    try {
      const problem = await onCreate({ studio: { tab: studio.tab, name: studio.name }, part: chosen, size, orientation, layout })
      if (typeof problem === 'string') setError(problem)
    } finally {
      setBusy(false)
    }
  }
  return (
    <Modal title="New drawing" onClose={onCancel} className="new-drawing">
      {studios.length === 0 ? (
        <p className="modal-message">This Document has no Part Studio to draw. Add one first.</p>
      ) : (
        <>
          <label className="modal-field">
            <span className="modal-label">Part Studio</span>
            <select className="modal-select" data-testid="new-drawing-studio" value={studio?.tab ?? ''} onChange={(e) => (setStudioTab(e.target.value), setPart(undefined))}>
              {studios.map((s) => (
                <option key={s.tab} value={s.tab}>
                  {s.name}
                </option>
              ))}
            </select>
          </label>
          <label className="modal-field">
            <span className="modal-label">Part</span>
            <select className="modal-select" data-testid="new-drawing-part" value={chosen ?? WHOLE} disabled={parts === null} onChange={(e) => setPart(e.target.value === WHOLE ? null : e.target.value)}>
              {parts === null && <option value={WHOLE}>Loading parts…</option>}
              {parts?.map((p) => (
                <option key={p.id} value={p.id}>
                  {p.name}
                </option>
              ))}
              {parts !== null && <option value={WHOLE}>Whole Part Studio</option>}
            </select>
          </label>
          <div className="new-drawing-pair">
            <label className="modal-field">
              <span className="modal-label">Sheet size</span>
              <select className="modal-select" data-testid="new-drawing-size" value={size} onChange={(e) => setSize(e.target.value as SheetSize)}>
                {SHEET_SIZES.map((s) => (
                  <option key={s} value={s}>
                    {s}
                  </option>
                ))}
              </select>
            </label>
            <label className="modal-field">
              <span className="modal-label">Orientation</span>
              <select className="modal-select" data-testid="new-drawing-orientation" value={orientation} onChange={(e) => setOrientation(e.target.value as Orientation)}>
                <option value="landscape">Landscape</option>
                <option value="portrait">Portrait</option>
              </select>
            </label>
          </div>
          <label className="new-drawing-check">
            <input type="checkbox" data-testid="new-drawing-layout" checked={layout} onChange={(e) => setLayout(e.target.checked)} />
            <span>Lay out standard views</span>
          </label>
        </>
      )}
      {error && (
        <p className="modal-error" role="alert">
          {error}
        </p>
      )}
      <ModalButtons
        buttons={[
          { label: 'Cancel', onClick: onCancel },
          { label: 'Create', kind: 'primary', disabled: !ready || busy, onClick: () => void submit() },
        ]}
      />
    </Modal>
  )
}
