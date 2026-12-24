import { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react'
import { ApiError } from '../net/api'
import type { ConnectionStore } from '../net/connection'
import { evaluateNumber } from '../pad/editor'
import type { SelectionItem, SelectionStore } from '../selection/store'
import { DialogArea } from '../shell/DialogArea'
import { explainError } from '../shell/errors'
import { Icon, paths } from '../shell/icons'
import { useMode } from '../shell/mode'
import { ToolIcon } from '../tools/icons'
import type { FieldSpec, SelItem } from '../dialog/dialogApi'
import { DesktopNumberRow, NumberRow, SelectionRow } from '../dialog/fields'
import type { RowKeys } from '../dialog/fields'
import type { AssemblyOutputs } from '../wire'
import type { AssemblyTypes } from './strip'
import { acceptRelationDialog, cancelRelationDialog, matesOn, NEED_BOTH_MATES, NEED_ONE_MATE, openRelationDialog, updateRelationDialog } from './relationApi'
import type { RelationSide, RelationUpdate, RelationView } from './relationApi'
import '../dialog/dialog.css'
import './mates.css'
import './relations.css'

/** The field that wants a mate next: the first empty one, or none when both are filled. */
const next = (r: RelationView): RelationSide | null => (r.mate_a === null ? 'a' : r.same_mate || r.mate_b !== null ? null : 'b')

/** What opens a relation dialog: a new relation of a type, or a stored relation to edit. */
export interface RelationStart {
  /** Counts the starts, so a new dialog is a new component. */
  seq: number
  tab: string
  what: { type: string } | { relation: string }
}

export const RELATION_HINT = 'Pick a mate from the Mates list or the choices below, or click a part in the view that has one mate to use.'

/** What the desktop's Enter and Esc do to the open relation dialog, the mate rows of the list, and the type buttons of the toolbar while it is open. */
export interface RelationKeys {
  accept(): boolean
  cancel(): void
  setType(type: string): void
  /** The type the dialog shows now, or null before it has opened. */
  type(): string | null
  /** A mate of the list: it goes to the active field. */
  pickMate(mate: string): void
}

let openKeys: RelationKeys | null = null

/** The open relation dialog's keys, or null when none is open. */
export const relationDialogKeys = (): RelationKeys | null => openKeys

export interface RelationDone {
  accepted: boolean
  revision: number | null
  /** The last preview, which the view keeps drawing until the revision an accept made arrives. */
  view: RelationView | null
}

interface Options {
  store: ConnectionStore
  documentId: string
  documentName: string
  tab: string
  start: RelationStart
  /** The committed Assembly: its mates' instances, for a click in the view. */
  outputs: AssemblyOutputs | null
  selection: SelectionStore
  /** The preview to draw (null: the committed Assembly again). */
  onView: (view: RelationView | null) => void
  onDone: (done: RelationDone) => void
}

export interface RelationDialogState {
  phase: 'opening' | 'open' | 'failed'
  failure: string | null
  view: RelationView | null
  /** The field a mate goes to, or null when none is active. */
  active: RelationSide | null
  /** What was sent and has no answer yet, by key: the field shows it at once. */
  sent: Record<string, unknown>
  /** Accept (or an update) was refused or failed; the dialog stays open with every value. */
  problem: string | null
  accepting: boolean
  activate(side: RelationSide | null): void
  clear(side: RelationSide): void
  set(changes: RelationUpdate): void
  /** Put a mate in the active field. */
  pickMate(mate: string): void
  accept(): Promise<void>
  cancel(): void
}

/**
 * One relation dialog against the server (freeshape/serve.py "Relation dialogs"): opens it, sends each change as one update (one at a
 * time, in order), takes each reply as the preview to draw, and ends it with Accept or Cancel. A mate chosen in the list, among the
 * choices, or by a click on one of its parts in the view goes to the active field, and the other field becomes the active one when
 * it is empty. Leaving the screen with the dialog open cancels it on the server.
 */
export function useRelationDialog({ store, documentId, documentName, tab, start, outputs, selection, onView, onDone }: Options): RelationDialogState {
  const [phase, setPhase] = useState<RelationDialogState['phase']>('opening')
  const [failure, setFailure] = useState<string | null>(null)
  const [view, setView] = useState<RelationView | null>(null)
  const [active, setActiveState] = useState<RelationSide | null>(null)
  const activeRef = useRef<RelationSide | null>(null)
  const [sent, setSent] = useState<Record<string, unknown>>({})
  const [problem, setProblem] = useState<string | null>(null)
  const [accepting, setAccepting] = useState(false)
  const dialog = useRef<string | null>(null)
  const over = useRef(false)
  const queue = useRef<Promise<void>>(Promise.resolve())
  const client = store.getState().client
  const latest = useRef({ outputs, view, onView, onDone, documentName })
  useLayoutEffect(() => {
    latest.current = { outputs, view, onView, onDone, documentName }
  })
  const setActive = useCallback((side: RelationSide | null) => {
    activeRef.current = side
    setActiveState(side)
  }, [])
  const show = useCallback((r: RelationView) => {
    setView(r)
    latest.current.view = r
    latest.current.onView(r)
  }, [])

  const send = useCallback(
    (changes: RelationUpdate, after?: (r: RelationView) => void) => {
      if (over.current) return
      const keys = Object.keys(changes)
      setSent((old) => ({ ...old, ...Object.fromEntries(keys.map((k) => [k, (changes as Record<string, unknown>)[k]])) }))
      queue.current = queue.current.then(async () => {
        try {
          if (over.current || dialog.current === null) return
          const r = await updateRelationDialog(documentId, tab, dialog.current, client, changes)
          if (over.current) return
          show(r)
          setProblem(null)
          after?.(r)
        } catch (e) {
          if (!over.current) setProblem(explainError(e, latest.current.documentName))
        } finally {
          setSent((old) => {
            const rest = { ...old }
            for (const k of keys) delete rest[k]
            return rest
          })
        }
      })
    },
    [documentId, tab, client, show],
  )

  useEffect(() => {
    let dead = false
    openRelationDialog(documentId, tab, client, start.what).then(
      (r) => {
        if (dead) {
          void cancelRelationDialog(documentId, tab, r.dialog, client).catch(() => {})
          return
        }
        dialog.current = r.dialog
        show(r)
        setPhase('open')
        setActive(next(r))
      },
      (e: unknown) => {
        if (dead) return
        setFailure(explainError(e, latest.current.documentName))
        setPhase('failed')
      },
    )
    return () => {
      dead = true
      const did = dialog.current
      if (did !== null && !over.current) {
        over.current = true
        void cancelRelationDialog(documentId, tab, did, client).catch(() => {})
      }
      latest.current.onView(null)
    }
  }, [documentId, tab, client, start, show, setActive])

  const pickMate = useCallback(
    (mate: string) => {
      const side = activeRef.current
      if (side === null) return
      send({ [side === 'a' ? 'mate_a' : 'mate_b']: mate }, (r) => setActive(next(r)))
    },
    [send, setActive],
  )
  // a click on a part of the view: the one mate the active field can take on that instance, else a word about the choice
  const pick = useCallback(
    (item: SelectionItem | null) => {
      const side = activeRef.current
      const v = latest.current.view
      const o = latest.current.outputs
      if (item === null || side === null || v === null || o === null || item.instance === undefined) return
      const on = matesOn(v, side, item.instance, o.mates)
      const name = o.instances.find((i) => i.id === item.instance)?.name ?? item.instance
      if (on.length === 1) return pickMate(on[0]!.mate)
      setProblem(on.length === 0 ? `${name} has no mate this field can take.` : `${name} has ${on.length} mates this field can take: pick one from the Mates list.`)
    },
    [pickMate],
  )
  const picker = useRef(pick)
  useLayoutEffect(() => {
    picker.current = pick
  }, [pick])
  const [stable] = useState(() => (item: SelectionItem | null) => picker.current(item))
  useLayoutEffect(() => {
    selection.enterDialog()
    return () => selection.leaveDialog()
  }, [selection])
  useLayoutEffect(() => {
    selection.setPickFilter(active === null ? [] : ['face', 'edge'])
    selection.setDialogMulti(false)
    selection.setFieldPicker(active === null ? null : stable)
  }, [selection, active, stable])

  const accept = useCallback(async () => {
    const v = latest.current.view
    if (over.current || dialog.current === null || v === null) return
    if (v.mate_a === null || (!v.same_mate && v.mate_b === null)) {
      setProblem(v.same_mate ? NEED_ONE_MATE : NEED_BOTH_MATES)
      return
    }
    setAccepting(true)
    setProblem(null)
    try {
      await queue.current
      const r = await acceptRelationDialog(documentId, tab, dialog.current, client)
      over.current = true
      latest.current.onDone({ accepted: true, revision: r.revision, view: latest.current.view })
    } catch (e) {
      const name = latest.current.documentName
      setProblem(
        e instanceof ApiError && e.status === 423
          ? `"${name}" is open read-only here, so Accept did nothing. Your values stay in the dialog: use Take over in the banner and Accept again, or Cancel.`
          : explainError(e, name),
      )
    } finally {
      setAccepting(false)
    }
  }, [documentId, tab, client])

  const cancel = useCallback(() => {
    if (over.current) return
    over.current = true
    const did = dialog.current
    if (did !== null) void cancelRelationDialog(documentId, tab, did, client).catch(() => {})
    latest.current.onDone({ accepted: false, revision: null, view: null })
  }, [documentId, tab, client])

  const clear = useCallback(
    (side: RelationSide) => {
      send({ [side === 'a' ? 'mate_a' : 'mate_b']: null })
      setActive(side)
    },
    [send, setActive],
  )
  const activate = useCallback((side: RelationSide | null) => setActive(side === activeRef.current ? null : side), [setActive])

  return { phase, failure, view, active, sent, problem, accepting, activate, clear, set: send, pickMate, accept, cancel }
}

const ratioSpec = (unit: string): FieldSpec => ({ key: 'ratio', kind: 'num', standard: true, visible: true, label: 'Ratio', unit })
const selectionSpec = (side: RelationSide, label: string): FieldSpec => ({ key: side, kind: 'sel', standard: true, visible: true, label, want: ['mate'], multi: false, number: false, list: false, tip: null })

export interface RelationDialogProps {
  store: ConnectionStore
  documentId: string
  documentName: string
  tab: string
  start: RelationStart
  /** The mate and relation types and their labels and help, from the server (null until it has answered). */
  types: AssemblyTypes | null
  outputs: AssemblyOutputs | null
  selection: SelectionStore
  onView: (view: RelationView | null) => void
  onDone: (done: RelationDone) => void
}

/**
 * The relation dialog (card I2.5), in the dialog area, as the desktop's RelationDialog (freeshape/ui/assembly_ui.py): a row of the type
 * buttons, the type's help line, the two mate fields (the active one highlighted, each with a clear button) with the mates each can
 * take, the freedom of a mate that has several of the kind, the Ratio and Reverse. Numbers are typed in Desktop mode and set on the
 * pad in Tablet mode. Cancel and Accept are in the header; Enter and Esc reach them through `relationDialogKeys`.
 */
export function RelationDialog({ store, documentId, documentName, tab, start, types, outputs, selection, onView, onDone }: RelationDialogProps) {
  const dlg = useRelationDialog({ store, documentId, documentName, tab, start, outputs, selection, onView, onDone })
  const desktop = useMode() === 'desktop'
  const view = dlg.view
  const [padOpen, setPadOpen] = useState(false)
  const [typed, setTyped] = useState<string | null>(null)
  const { set, accept, cancel, pickMate } = dlg
  const type = (dlg.sent['type'] as string | undefined) ?? view?.type ?? null
  const latestType = useRef(type)
  useLayoutEffect(() => {
    latestType.current = view?.type ?? null
  })
  const canAccept = dlg.phase === 'open' && !dlg.accepting
  useLayoutEffect(() => {
    const keys: RelationKeys = {
      accept: () => canAccept && (void accept(), true),
      cancel,
      setType: (t) => {
        if (t !== latestType.current) set({ type: t })
      },
      type: () => latestType.current,
      pickMate,
    }
    openKeys = keys
    return () => {
      if (openKeys === keys) openKeys = null
    }
  }, [canAccept, accept, cancel, set, pickMate])

  const info = types?.relations.find((r) => r.id === type)
  const mateName = (id: string | null): string | null => (id === null ? null : (outputs?.mates.find((m) => m.id === id)?.name ?? id))
  const sides: readonly RelationSide[] = view?.same_mate ? ['a'] : ['a', 'b']
  const sideLabel = (side: RelationSide): string => (view?.same_mate ? 'Mate' : side === 'a' ? 'First mate' : 'Second mate')
  const sideItems = (side: RelationSide): SelItem[] => {
    const text = mateName(view?.[side === 'a' ? 'mate_a' : 'mate_b'] ?? null)
    return text === null ? [] : [{ ok: true, kind: 'mate', name: text }]
  }
  const commitRatio = (text: string) => {
    const r = evaluateNumber(text)
    if (!r.ok) return setTyped(r.error)
    if (r.value === 0) return setTyped('The ratio cannot be zero.')
    setTyped(null)
    set({ ratio: r.value })
  }
  const keys: RowKeys = { onEnter: () => void accept(), onEscape: cancel }
  const ratioRow = () => {
    if (view === null) return null
    const spec = ratioSpec(view.ratio_unit)
    const value = { value: view.ratio }
    const sent = dlg.sent['ratio']
    if (desktop && !padOpen) return <DesktopNumberRow key="ratio" spec={spec} value={value} sent={sent} error={typed} variables={[]} keys={keys} onCommit={commitRatio} onPad={() => setPadOpen(true)} />
    return <NumberRow key="ratio" spec={spec} value={value} sent={sent} error={typed} info={null} editing={padOpen} variables={[]} flip={null} onEdit={() => setPadOpen(true)} onCommit={commitRatio} onDone={() => setPadOpen(false)} />
  }
  const reverseOn = (dlg.sent['reverse'] ?? view?.reverse) === true
  const offers = view !== null && dlg.active !== null ? view.offered[dlg.active] : []

  const actions = (
    <>
      <button type="button" className="dlg-action" aria-label="Cancel" onClick={cancel}>
        <Icon d={paths.close} />
      </button>
      <button type="button" className="dlg-action dlg-accept" aria-label="Accept" disabled={dlg.phase !== 'open' || dlg.accepting} onClick={() => void accept()}>
        <Icon d={paths.check} sw={2.2} />
      </button>
    </>
  )
  const title = view?.name ?? (type !== null ? (info?.label ?? type) : 'Relation')

  return (
    <DialogArea title={title} onClose={cancel} actions={actions}>
      <div className="dlg-notices">
        {dlg.phase === 'opening' && <div className="dlg-status">Opening the relation</div>}
        {dlg.phase === 'failed' && (
          <div className="dlg-banner" role="alert">
            {dlg.failure}
          </div>
        )}
        {dlg.problem && (
          <div className="dlg-banner" role="alert" data-testid="dialog-problem">
            {dlg.problem}
          </div>
        )}
      </div>
      {view !== null && (
        <div className="dlg-form relation-form" data-testid="relation-form" data-dlg-fields="" data-desktop={desktop ? '' : undefined} data-relation-type={view.type}>
          <div className="mate-types" role="radiogroup" aria-label="Relation type">
            {(types?.relations ?? []).map((r) => (
              <button key={r.id} type="button" role="radio" className="mate-type" aria-checked={type === r.id} aria-label={r.label} title={`${r.label} — ${r.help}`} data-relation-type-button={r.id} onClick={() => type !== r.id && set({ type: r.id })}>
                <ToolIcon name={`r_${r.id}`} px={22} />
              </button>
            ))}
          </div>
          {info !== undefined && (
            <div className="dlg-info mate-help" data-testid="relation-help">
              <b>{info.label}</b> — {info.help}
            </div>
          )}
          {sides.map((side) => {
            const choices = view.freedoms[side]
            const chosen = side === 'a' ? view.dof_a : view.dof_b
            return (
              <div key={side} className="relation-side">
                <SelectionRow spec={selectionSpec(side, sideLabel(side))} items={sideItems(side)} label={(item) => item.name ?? ''} active={dlg.active === side} readOnly={false} message={null} onActivate={() => dlg.activate(side)} onRemove={() => dlg.clear(side)} />
                {choices.length > 1 && (
                  <div className="relation-dofs" role="radiogroup" aria-label={`${sideLabel(side)} freedom`}>
                    {choices.map((c) => (
                      <button key={c.dof} type="button" role="radio" className="relation-dof" aria-checked={chosen === c.dof} data-dof={c.dof} onClick={() => chosen !== c.dof && set({ [side === 'a' ? 'dof_a' : 'dof_b']: c.dof })}>
                        {c.label}
                      </button>
                    ))}
                  </div>
                )}
              </div>
            )
          })}
          {dlg.active !== null && (
            <div className="relation-offers" role="group" aria-label={`Choices for the ${sideLabel(dlg.active).toLowerCase()}`} data-testid="relation-offers">
              {offers.length === 0 && <div className="dlg-info">No mate can take this field.</div>}
              {offers.map((m) => (
                <button key={m.mate} type="button" className="relation-offer" data-offered-mate={m.mate} aria-pressed={view[dlg.active === 'a' ? 'mate_a' : 'mate_b'] === m.mate} onClick={() => pickMate(m.mate)}>
                  {m.name}
                </button>
              ))}
            </div>
          )}
          <div className="dlg-info mate-hint" data-testid="relation-hint">
            {RELATION_HINT}
          </div>
          {view.error !== null && (
            <div className="dlg-banner" role="alert" data-testid="relation-error">
              {view.error}
            </div>
          )}
          {ratioRow()}
          <div className="mate-options">
            <button type="button" className="mate-option" aria-pressed={reverseOn} title="Turn the second side the other way round" data-field-key="reverse" data-dlg-field="" onClick={() => set({ reverse: !reverseOn })}>
              <Icon d={paths.flip} px={18} sw={1.8} />
              <span>Reverse</span>
            </button>
          </div>
        </div>
      )}
    </DialogArea>
  )
}
