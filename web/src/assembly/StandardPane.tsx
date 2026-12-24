import { useEffect, useMemo, useState } from 'react'
import type { ConnectionStore } from '../net/connection'
import { NumberPad, PadField } from '../pad/NumberPad'
import { usePadEditor } from '../pad/usePadEditor'
import type { SelectionStore } from '../selection/store'
import { useSelection } from '../selection/useSelection'
import { explainError } from '../shell/errors'
import { fetchStandardParts, holePicks, mm, insertOntoHolesEdit, insertStandardEdit, lengthFor, parseQuantity, planStandard, planSummary } from './standardApi'
import type { StandardPlan, StandardType } from './standardApi'
import { StandardChoice } from './StandardChoice'
import '../dialog/dialog.css'
import '../features/features.css'
import './insert.css'

interface Props {
  store: ConnectionStore
  documentId: string
  /** The Assembly tab the parts go into. */
  tab: string
  documentName: string
  /** No edit can be made here (read-only Document) or one is already on its way. */
  disabled: boolean
  /** What the pane says after an insert (the panel keeps it for when the pane is left). */
  onSaid: (text: string) => void
  /** The view's selection: with "Onto holes" on, its faces and edges are the holes to insert onto. */
  selection: SelectionStore
}


/** The quantity row: a button with the number that opens the pad; Enter keeps it, Cancel puts the old one back. */
function QuantityRow({ text, onChange }: { text: string; onChange: (text: string) => void }) {
  const [padOpen, setPadOpen] = useState(false)
  const [opening, setOpening] = useState(text)
  const editor = usePadEditor({
    value: opening,
    variables: [],
    onChange,
    onCommit: () => setPadOpen(false),
    onCancel: () => {
      onChange(opening)
      setPadOpen(false)
    },
    active: padOpen,
  })
  const invalid = parseQuantity(text) === null
  if (padOpen) {
    return (
      <div className="dlg-row" data-std-row="quantity">
        <div className="dlg-number">
          <div className="dlg-number-field">
            <PadField editor={editor} label="Quantity" />
          </div>
          <NumberPad editor={editor} />
        </div>
      </div>
    )
  }
  return (
    <div className="dlg-row" data-std-row="quantity">
      <div className="dlg-label">Quantity</div>
      <div className="dlg-number">
        <button
          type="button"
          className="dlg-field"
          data-std-field="quantity"
          data-invalid={invalid ? '' : undefined}
          aria-label={`Quantity, ${text}. Tap to edit on the pad`}
          onClick={() => {
            setOpening(text)
            setPadOpen(true)
          }}
        >
          <span>{text}</span>
        </button>
      </div>
      {invalid && (
        <div className="dlg-message" role="alert">
          Quantity must be a whole number from 1 to 999.
        </div>
      )}
    </div>
  )
}

/**
 * The Standard parts pane (cards I2.7, I2.8): the Standard part types of the installed Plugins from the catalogue route, with a size
 * (and, for a screw, a length) and a quantity on the pad. Insert sends `insert_standard` with no picks, so the parts go in free.
 * "Onto holes" turns Multi mode on for hole edges and faces: each pick asks the server's plan for the holes found and the size
 * matched (the summary), and Insert sends the picks, one instance and one Mate per hole. The Insert panel shows the pane in place
 * of the Part Studio list.
 */
export function StandardPane({ store, documentId, tab, documentName, disabled, onSaid, selection }: Props) {
  const [types, setTypes] = useState<StandardType[] | null>(null)
  const [loadError, setLoadError] = useState<string | null>(null)
  const [typeId, setTypeId] = useState<string | null>(null)
  const [size, setSize] = useState<string | null>(null)
  const [length, setLength] = useState<number | null>(null)
  const [quantity, setQuantity] = useState('1')
  const [pending, setPending] = useState(false)
  const [error, setError] = useState<string | null>(null)
  // Onto holes: the plan for the picks of the view, and the length chosen for the one size found
  const [onto, setOnto] = useState(false)
  // the answer for one request (`key`): an answer to an older request is not the current one
  const [answer, setAnswer] = useState<{ key: string; plan: StandardPlan | null; error: string | null } | null>(null)
  const [holeLength, setHoleLength] = useState<number | null>(null)
  const picked = useSelection(selection)
  const picks = useMemo(() => (onto ? holePicks(picked.items) : []), [onto, picked.items])
  const planKey = typeId === null || picks.length === 0 ? null : `${typeId}|${JSON.stringify(picks)}`
  const current = answer !== null && answer.key === planKey ? answer : null
  const plan = current?.plan ?? null
  const planError = current?.error ?? null

  // the view picks faces and edges, several, while the pane is set to holes; leaving puts it back and drops the picks
  useEffect(() => {
    if (!onto) return
    selection.clear()
    selection.setPickFilter(['face', 'edge'])
    selection.setMulti(true)
    return () => {
      selection.setPickFilter(undefined)
      selection.setMulti(false)
      selection.clear()
    }
  }, [onto, selection])

  useEffect(() => {
    if (!onto || planKey === null || typeId === null) return
    const ctl = new AbortController()
    planStandard(documentId, tab, typeId, picks, ctl.signal).then(
      (p) => setAnswer({ key: planKey, plan: p, error: null }),
      (e: unknown) => {
        if (!ctl.signal.aborted) setAnswer({ key: planKey, plan: null, error: explainError(e, documentName) })
      },
    )
    return () => ctl.abort()
    // eslint-disable-next-line react-hooks/exhaustive-deps -- `planKey` stands for the type and the picks
  }, [onto, planKey, documentId, tab])

  useEffect(() => {
    const ctl = new AbortController()
    fetchStandardParts(documentId, tab, ctl.signal).then(
      (list) => {
        setTypes(list)
        const first = list[0]
        if (first !== undefined) choose(first, null)
      },
      (e: unknown) => {
        if (!ctl.signal.aborted) setLoadError(explainError(e, documentName))
      },
    )
    return () => ctl.abort()
    // eslint-disable-next-line react-hooks/exhaustive-deps -- loads once per tab; `choose` only sets state
  }, [documentId, tab])

  const type = useMemo(() => types?.find((t) => t.type === typeId) ?? null, [types, typeId])
  const sizeRow = type?.sizes.find((s) => s.size === size) ?? null

  function choose(t: StandardType, keepSize: string | null): void {
    const s = t.sizes.find((x) => x.size === keepSize) ?? t.sizes.find((x) => x.size === 'M5') ?? t.sizes[0] ?? null
    setTypeId(t.type)
    setSize(s?.size ?? null)
    setLength(s === null ? null : lengthFor(s, null))
    setError(null)
  }
  const pickSize = (name: string): void => {
    const s = type?.sizes.find((x) => x.size === name)
    if (s === undefined) return
    setSize(name)
    setLength(lengthFor(s, length))
    setError(null)
  }

  const qty = parseQuantity(quantity)
  const found = plan?.groups.reduce((n, g) => n + g.targets.length, 0) ?? 0
  // the holes found are of one size or several: the length is chosen when there is one size, else each takes the plan's default
  const holeGroup = plan !== null && plan.groups.length === 1 ? plan.groups[0]! : null
  const shownHoleLength = holeGroup === null ? null : holeLength !== null && holeGroup.lengths.includes(holeLength) ? holeLength : length !== null && holeGroup.lengths.includes(length) ? length : holeGroup.defaultLength
  const ready = type !== null && !disabled && !pending && (onto ? found > 0 : size !== null && qty !== null)
  const insert = async (): Promise<void> => {
    if (!ready || type === null) return
    setPending(true)
    setError(null)
    try {
      if (onto) {
        const lengths = holeGroup !== null && shownHoleLength !== null ? { [holeGroup.size]: shownHoleLength } : {}
        await store.edit(tab, insertOntoHolesEdit(type.type, picks, lengths))
        onSaid(`Inserted ${type.label} onto ${found === 1 ? '1 hole' : `${found} holes`}`)
        selection.clear()
      } else if (size !== null && qty !== null) {
        await store.edit(tab, insertStandardEdit(type.type, size, length, qty))
        onSaid(`Inserted ${qty === 1 ? '' : `${qty} × `}${type.label} ${size}${length === null ? '' : ` × ${length}`}`)
      }
    } catch (e) {
      setError(explainError(e, documentName))
    } finally {
      setPending(false)
    }
  }

  if (loadError !== null) {
    return (
      <p className="dlg-status insert-error" role="alert" data-testid="standard-error">
        {loadError}
      </p>
    )
  }
  if (types === null)
    return (
      <p className="insert-hint" data-testid="standard-loading">
        Loading the Standard parts…
      </p>
    )
  if (types.length === 0)
    return (
      <p className="insert-hint" data-testid="standard-empty">
        No Standard parts are installed.
      </p>
    )

  const categories = [...new Set(types.map((t) => t.category))]
  return (
    <div className="std-pane" data-testid="standard-pane">
      <div className="std-scroll">
        <div className="insert-list std-types" role="listbox" aria-label="Standard part types">
          {categories.map((c) => (
            <div key={c}>
              <div className="picker-note std-category">{c}</div>
              {types
                .filter((t) => t.category === c)
                .map((t) => (
                  <button
                    key={t.type}
                    type="button"
                    role="option"
                    aria-selected={t.type === typeId}
                    aria-current={t.type === typeId ? 'true' : undefined}
                    className="panel-row std-type"
                    data-std-type={t.type}
                    onClick={() => choose(t, size)}
                  >
                    <span className="row-text">
                      <span className="row-name">{t.label}</span>
                    </span>
                  </button>
                ))}
            </div>
          ))}
        </div>
        <button type="button" className="insert-button std-onto" data-std-onto="" aria-pressed={onto} disabled={disabled} onClick={() => setOnto(!onto)}>
          Onto holes
        </button>
        {onto ? (
          <>
            <p className="insert-hint std-summary" role="status" data-testid="standard-summary">
              {planError ?? planSummary(plan, picks.length)}
            </p>
            {holeGroup !== null && holeGroup.lengths.length > 0 && shownHoleLength !== null && (
              <StandardChoice name="length" label="Length" value={String(shownHoleLength)} options={holeGroup.lengths.map((n) => [String(n), mm(n)] as const)} onPick={(v) => setHoleLength(Number(v))} />
            )}
          </>
        ) : (
          <>
            {type !== null && type.sizes.length > 0 && (
              <StandardChoice name="size" label="Size" value={size ?? ''} options={type.sizes.map((s) => [s.size, s.size] as const)} onPick={pickSize} />
            )}
            {sizeRow !== null && sizeRow.lengths.length > 0 && (
              <StandardChoice name="length" label="Length" value={String(length)} options={sizeRow.lengths.map((n) => [String(n), mm(n)] as const)} onPick={(v) => setLength(Number(v))} />
            )}
            <QuantityRow text={quantity} onChange={setQuantity} />
          </>
        )}
      </div>
      <div className="insert-actions std-foot">
        <button type="button" className="insert-button insert-primary" data-std-insert="" disabled={!ready} onClick={() => void insert()}>
          Insert
        </button>
      </div>
      {error !== null && (
        <p className="dlg-status insert-error" role="alert" data-testid="standard-insert-error">
          {error}
        </p>
      )}
    </div>
  )
}
