/**
 * Other Document… of the Insert panel (hosted-versions I4.3): a Document the person can view, one of its Versions, a Part
 * Studio or one of its parts, and a configuration. The server lists only what the person may view, and refuses an insert
 * naming anything else.
 */
import { useEffect, useState } from 'react'
import { docPath, json, listDocuments, seg } from '../net/api'
import { fetchVersions } from '../versions/versionsApi'
import type { Version } from '../versions/versionsApi'
import { PartPicker } from './PartPicker'
import type { PickerChoice, PickerStudio } from './PartPicker'
import type { AssemblyEdits } from './useAssembly'

interface StudioRow {
  tab: string
  name: string
  parts: PickerStudio['parts']
  configs: string[]
  active: number
}

const fetchStudios = async (doc: string, version: string, signal: AbortSignal): Promise<PickerStudio[]> => {
  const out = await json<{ studios: StudioRow[] }>('GET', `${docPath(doc)}/versions/${seg(version)}/studios`, { signal, bare: true })
  return out.studios.map((s) => ({ tab: s.tab, name: s.name, parts: s.parts, configs: s.configs, activeConfig: s.active }))
}

interface Props {
  /** The Document the Assembly is in: not offered. */
  documentId: string
  edits: AssemblyEdits
  desktop: boolean
  /** What to say after an insert. */
  onSaid: (text: string | null) => void
}

export function OtherDocumentPicker({ documentId, edits, desktop, onSaid }: Props) {
  const [documents, setDocuments] = useState<{ id: string; name: string }[] | null>(null)
  const [source, setSource] = useState('')
  // null while a list is on its way
  const [versions, setVersions] = useState<Version[] | null>(null)
  const [version, setVersion] = useState('')
  const [studios, setStudios] = useState<PickerStudio[] | null>(null)
  const [choice, setChoice] = useState<PickerChoice | null>(null)
  const [config, setConfig] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)
  const failed = (e: unknown): void => setError(e instanceof Error ? e.message : 'The list could not be read.')

  useEffect(() => {
    const ctl = new AbortController()
    listDocuments(ctl.signal).then(
      (rows) => !ctl.signal.aborted && setDocuments(rows.filter((d) => d.id !== documentId)),
      (e: unknown) => !ctl.signal.aborted && failed(e),
    )
    return () => ctl.abort()
  }, [documentId])
  useEffect(() => {
    let stale = false
    if (source === '') return
    fetchVersions(source).then(
      (rows) => {
        if (stale) return
        const newest = [...rows].reverse()
        setVersions(newest)
        setVersion(newest[0]?.id ?? '')
      },
      (e: unknown) => !stale && failed(e),
    )
    return () => {
      stale = true
    }
  }, [source])
  useEffect(() => {
    if (source === '' || version === '') return
    const ctl = new AbortController()
    fetchStudios(source, version, ctl.signal).then(
      (rows) => !ctl.signal.aborted && setStudios(rows),
      (e: unknown) => !ctl.signal.aborted && failed(e),
    )
    return () => ctl.abort()
  }, [source, version])

  const clear = (): void => {
    setStudios(null)
    setChoice(null)
    setConfig(null)
    setError(null)
    onSaid(null)
  }
  const chosen = choice === null ? undefined : studios?.find((s) => s.tab === choice.tab)
  const named = versions?.find((v) => v.id === version)?.name
  const insertable = chosen !== undefined && named !== undefined && !edits.disabled && !edits.busy && (choice?.part !== null || (chosen.parts?.length ?? 0) > 0)
  const insert = async (c: PickerChoice | null): Promise<void> => {
    const s = c === null ? undefined : studios?.find((x) => x.tab === c.tab)
    if (c === null || s === undefined || named === undefined || edits.disabled || edits.busy) return
    onSaid(null)
    const cfg = config !== null && s.configs?.includes(config) ? config : undefined
    const what = c.part === null ? s.name : (s.parts?.find((p) => p.id === c.part)?.name ?? c.part)
    if (await edits.insert(c.tab, c.part, cfg, { document: source, version: named })) onSaid(`Inserted ${what}${cfg === undefined ? '' : ` (${cfg})`} from Version ${named}`)
  }

  return (
    <div className="insert-other" data-testid="insert-other">
      <label className="insert-field">
        <span className="insert-config-label">Document</span>
        <select
          value={source}
          onChange={(e) => {
            clear()
            setVersions(null)
            setVersion('')
            setSource(e.target.value)
          }}
        >
          <option value="">{documents === null ? 'Loading…' : documents.length === 0 ? 'No other Document' : 'Choose a Document'}</option>
          {documents?.map((d) => (
            <option key={d.id} value={d.id}>
              {d.name}
            </option>
          ))}
        </select>
      </label>
      {source !== '' && versions !== null && versions.length === 0 ? (
        <p className="insert-hint">That Document has no Versions. Create one there to insert from it.</p>
      ) : (
        source !== '' && (
          <label className="insert-field">
            <span className="insert-config-label">Version</span>
            <select
              value={version}
              disabled={versions === null}
              onChange={(e) => {
                clear()
                setVersion(e.target.value)
              }}
            >
              {versions === null && <option value="">Loading…</option>}
              {versions?.map((v) => (
                <option key={v.id} value={v.id}>
                  {v.name}
                </option>
              ))}
            </select>
          </label>
        )
      )}
      {version !== '' && studios === null && error === null && <p className="insert-hint">Loading…</p>}
      {studios !== null && (
        <div className="insert-list">
          <PartPicker
            studios={studios}
            choice={choice}
            onChoose={(c) => {
              if (choice?.tab !== c.tab) setConfig(null)
              setChoice(c)
              onSaid(null)
            }}
            onActivate={desktop ? (c) => void insert(c) : undefined}
            label="Part Studios of that Version"
          />
        </div>
      )}
      {chosen?.configs !== undefined && chosen.configs.length > 0 && (
        <div className="insert-config" role="radiogroup" aria-label="Configuration">
          <span className="insert-config-label">Configuration</span>
          <button type="button" role="radio" aria-checked={config === null} className="insert-chip" onClick={() => setConfig(null)}>
            Active ({chosen.configs[chosen.activeConfig ?? 0] ?? chosen.configs[0]})
          </button>
          {chosen.configs.map((n) => (
            <button key={n} type="button" role="radio" aria-checked={config === n} className="insert-chip" onClick={() => setConfig(n)}>
              {n}
            </button>
          ))}
        </div>
      )}
      {error !== null && (
        <p className="dlg-status insert-error" role="alert">
          {error}
        </p>
      )}
      <div className="insert-actions">
        <button type="button" className="insert-button insert-primary" data-insert-go="" disabled={!insertable} onClick={() => void insert(choice)}>
          Insert
        </button>
      </div>
    </div>
  )
}
