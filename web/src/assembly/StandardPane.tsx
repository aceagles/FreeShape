import { useEffect, useMemo, useState } from 'react'
import type { ConnectionStore } from '../net/connection'
import { NumberPad, PadField } from '../pad/NumberPad'
import { usePadEditor } from '../pad/usePadEditor'
import { explainError } from '../shell/errors'
import { Icon, paths } from '../shell/icons'
import { fetchStandardParts, insertStandardEdit, lengthFor, parseQuantity } from './standardApi'
import type { StandardType } from './standardApi'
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
}

const mm = (n: number): string => `${Number.isInteger(n) ? n : n.toFixed(1)} mm`

/** A choice that opens a list under it, as the feature dialog's choice rows do. */
function Choice({
  name,
  label,
  value,
  options,
  onPick,
}: {
  name: string
  label: string
  value: string
  options: ReadonlyArray<readonly [string, string]>
  onPick: (v: string) => void
}) {
  const [open, setOpen] = useState(false)
  const shown = options.find(([v]) => v === value)?.[1] ?? value
  return (
    <div className="dlg-row" data-std-row={name}>
      <div className="dlg-label">{label}</div>
      <button
        type="button"
        className="dlg-field dlg-field-choice"
        aria-haspopup="listbox"
        aria-expanded={open}
        aria-label={`${label}, ${shown}`}
        data-std-field={name}
        onClick={() => setOpen(!open)}
      >
        <span>{shown}</span>
        <Icon d={open ? paths.chevronDown : paths.chevronRight} px={20} stroke="var(--c-muted)" />
      </button>
      {open && (
        <div className="dlg-list std-options" role="radiogroup" aria-label={label}>
          {options.map(([v, text]) => (
            <button
              key={v}
              type="button"
              role="radio"
              aria-checked={v === value}
              className="dlg-list-item"
              data-std-option={v}
              onClick={() => {
                setOpen(false)
                if (v !== value) onPick(v)
              }}
            >
              <span>{text}</span>
              {v === value && <Icon d={paths.check} px={20} sw={2.2} />}
            </button>
          ))}
        </div>
      )}
    </div>
  )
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
 * The Standard parts pane (card I2.7): the Standard part types of the installed Plugins from the catalogue route, with a size
 * (and, for a screw, a length) and a quantity on the pad. Insert sends `insert_standard` with no picks, so the parts go in free
 * (the hole-picking insert is another card). The Insert panel shows it in place of the Part Studio list.
 */
export function StandardPane({ store, documentId, tab, documentName, disabled, onSaid }: Props) {
  const [types, setTypes] = useState<StandardType[] | null>(null)
  const [loadError, setLoadError] = useState<string | null>(null)
  const [typeId, setTypeId] = useState<string | null>(null)
  const [size, setSize] = useState<string | null>(null)
  const [length, setLength] = useState<number | null>(null)
  const [quantity, setQuantity] = useState('1')
  const [pending, setPending] = useState(false)
  const [error, setError] = useState<string | null>(null)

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
  const ready = type !== null && size !== null && qty !== null && !disabled && !pending
  const insert = async (): Promise<void> => {
    if (!ready || type === null || size === null || qty === null) return
    setPending(true)
    setError(null)
    try {
      await store.edit(tab, insertStandardEdit(type.type, size, length, qty))
      onSaid(`Inserted ${qty === 1 ? '' : `${qty} × `}${type.label} ${size}${length === null ? '' : ` × ${length}`}`)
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
      {type !== null && type.sizes.length > 0 && (
        <Choice name="size" label="Size" value={size ?? ''} options={type.sizes.map((s) => [s.size, s.size] as const)} onPick={pickSize} />
      )}
      {sizeRow !== null && sizeRow.lengths.length > 0 && (
        <Choice
          name="length"
          label="Length"
          value={String(length)}
          options={sizeRow.lengths.map((n) => [String(n), mm(n)] as const)}
          onPick={(v) => setLength(Number(v))}
        />
      )}
      <QuantityRow text={quantity} onChange={setQuantity} />
      <div className="insert-actions">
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
