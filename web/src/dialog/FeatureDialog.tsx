import { Fragment, useEffect, useLayoutEffect, useMemo, useState } from 'react'
import { CalibrateControls, endRuler, rulerRunning } from '../canvas/Ruler'
import type { ConnectionStore } from '../net/connection'
import type { SelectionStore } from '../selection/store'
import type { StudioModel, StudioOutputs } from '../wire'
import { DialogArea } from '../shell/DialogArea'
import { Icon, paths } from '../shell/icons'
import { useMode } from '../shell/mode'
import { StudioChoiceRow, TickTabs } from './derivedRows'
import type { TickList } from './derivedRows'
import { chosenFeatures, FEATURE_WORDS, FeatureCandidates, labelWithoutListNote, useFeatureField, wantsFeatures, wantsOnlyFeatures } from './featureField'
import { CheckRow, ChoiceRow, DesktopCheckRow, DesktopChoiceRow, DesktopNumberRow, DesktopTextRow, FlipButton, InfoRow, NumberRow, SelectionRow, TextRow } from './fields'
import type { RowKeys } from './fields'
import { setManipulatorSink } from './manipulator'
import { visibleRows } from './schema'
import { itemLabel, readableError } from './selectionFields'
import { isReadOnlyField, useSelectionFields } from './useSelectionFields'
import { WAIT_NOTE_MS, WAIT_SLOW_MS, useFeatureDialog, useLate } from './useFeatureDialog'
import type { PreviewState } from './useFeatureDialog'
import './dialog.css'

export const BUILDING_TEXT = 'Building the preview…'
export const STILL_BUILDING_TEXT = 'Still building the preview. The server has not answered for this size yet. If it does not, Cancel and try another value.'
export const ACCEPTING_TEXT = 'Accepting. The tick is off until the server has built the model.'
export const DESKTOP_ONLY_TEXT = 'This feature has settings that can only be edited on the desktop. Cancel to close it.'

export interface FeatureDialogProps {
  store: ConnectionStore
  documentId: string
  documentName: string
  tab: string
  feature: { id: string; name: string }
  /** Create a feature of this type (with these picks) instead of editing `feature`; its name is the type's label. */
  create?: { type: string; picks: readonly unknown[]; params?: Record<string, unknown> }
  /** The variable names in scope for the pad's # key, without the "#". */
  variables: readonly string[]
  /** The view's selection: while the dialog is open its picks go to the active selection field (see useSelectionFields). */
  selection: SelectionStore
  /** The model the view draws (the dialog's base once it has arrived): the names of a field's items are matched against it to highlight them, and a sketch region is named from it. */
  outputs: StudioModel | null
  /** The dialog's base (card F3), the model the refs route resolves the dialog's picks against; null until it has arrived. */
  base: StudioModel | null
  /** The committed revision on screen: the base is fetched again when it moves. */
  revision: number | null
  onPreview: (p: PreviewState | null) => void
  /** The base model to draw while the dialog is open, or null when it is over. */
  onBase: (base: StudioOutputs | null) => void
  onDone: (result: { accepted: boolean; revision: number | null }) => void
  /** Another client holds the feature: the claims view shows who (see useFeatureDialog). */
  onClaimed?: (body: Record<string, unknown>) => void
}

/**
 * The dialog of one feature, in the dialog area over the feature panel, drawn from the description the server gives:
 * a number is a field that opens the pad, a choice segmented buttons or a list, a check a switch, a selection row shows its items as chips
 * and, once tapped, takes the picks of the view. Cancel and Accept are in the header. A change is sent as one dialog update and the view draws the preview
 * the server pushes back (see useFeatureDialog and the Shell).
 */
/** What the desktop's Enter and Esc do to a feature dialog (card I9.6). */
export interface DialogKeys {
  /** Accept, when Accept is on now; false when it is not. */
  accept(): boolean
  cancel(): void
}

let openKeys: DialogKeys | null = null

/** The open feature dialog's Enter and Esc, or null when none is open. */
export const featureDialogKeys = (): DialogKeys | null => openKeys

export function FeatureDialog({ store, documentId, documentName, tab, feature, create, variables, selection, outputs, base, revision, onPreview, onBase, onDone, onClaimed }: FeatureDialogProps) {
  const dlg = useFeatureDialog({ store, documentId, documentName, tab, feature: feature.id, create, onPreview, onDone, revision, onBase, onClaimed })
  const client = store.getState().client
  const dialogId = dlg.opened?.dialog ?? null
  const owner = useMemo(() => (dialogId === null ? null : { id: dialogId, client }), [dialogId, client])
  const sel = useSelectionFields({
    selection,
    outputs,
    base,
    dialog: owner,
    documentId,
    documentName,
    tab,
    specs: dlg.view?.description.fields ?? null,
    fields: dlg.view?.fields ?? {},
    sent: dlg.sent,
    serverActive: dlg.view?.active ?? null,
    set: dlg.set,
  })
  // a field that wants features (FS-78) lists them itself; in Desktop mode a row of the feature list fills it too
  const feat = useFeatureField({ sel, specs: dlg.view?.description.fields ?? null, model: outputs ?? base, edited: dlg.opened?.feature ?? null })
  // Desktop mode (card I9.16): numbers are typed in the row; the pad opens only for a pen or a finger on a field
  const desktop = useMode() === 'desktop'
  // the number on the pad: the first number of the dialog opens with it, as in the layout; a tap on another moves it
  const [padKey, setPadKey] = useState<string | null | undefined>(undefined)
  // the drag arrows in the view send their values through this dialog, and a tap on their label opens the pad (Desktop
  // mode: focuses the typed field)
  const { set: setValues } = dlg
  useEffect(() => {
    // a drag closes the pad: it would still hold the old text and send it back on Enter
    setManipulatorSink({
      set: (v) => {
        setPadKey(null)
        setValues(v)
      },
      edit: (key) => {
        const field = desktop && key !== null ? document.querySelector<HTMLInputElement>(`.dlg-form [data-field-key="${CSS.escape(key)}"]`) : null
        if (field) {
          setPadKey(null)
          field.focus()
          field.select()
        } else setPadKey(key)
      },
    })
    return () => setManipulatorSink(null)
  }, [setValues, desktop])
  const description = dlg.view?.description ?? null
  const rows = description ? visibleRows(description.fields) : []
  const desktopOnly = description !== null && description.custom.length > 0
  const editing = desktopOnly || padKey === null ? null : (padKey ?? (desktop ? null : (rows.find((r) => r.spec.kind === 'num')?.spec.key ?? null)))
  const title = dlg.opened?.name ?? feature.name
  // Enter and Esc of Desktop mode reach this dialog through `featureDialogKeys` (the shell's one key listener)
  const canAccept = !desktopOnly && dlg.phase === 'open' && !dlg.accepting
  // FS-78: a preview or an Accept the server is slow to answer says so; without it the dialog shows old values' model, a
  // disabled tick and no reason (a fillet whose build never came back looked like nothing had happened)
  const building = useLate(dlg.previewPending, WAIT_NOTE_MS)
  const stillBuilding = useLate(dlg.previewPending, WAIT_SLOW_MS)
  const acceptWaits = useLate(dlg.accepting, WAIT_NOTE_MS)
  const waitText = acceptWaits ? ACCEPTING_TEXT : stillBuilding ? STILL_BUILDING_TEXT : building ? BUILDING_TEXT : null
  // a layout effect (card F46): a passive one runs a task after the form is drawn, and an Enter in between reached the keys
  // of the render before, which still said the dialog was opening and did nothing
  useLayoutEffect(() => {
    // a running ruler (Canvas, card I12.6) has Enter and Esc first: Enter is for its distance box, Esc ends it and not the dialog
    const keys: DialogKeys = { accept: () => !rulerRunning() && canAccept && (void dlg.accept(), true), cancel: () => (endRuler() ? undefined : dlg.cancel()) }
    openKeys = keys
    return () => {
      if (openKeys === keys) openKeys = null
    }
  })

  const actions = (
    <>
      <button type="button" className="dlg-action" aria-label="Cancel" onClick={dlg.cancel}>
        <Icon d={paths.close} />
      </button>
      {!desktopOnly && (
        <button type="button" className="dlg-action dlg-accept" aria-label="Accept" aria-busy={dlg.accepting} disabled={dlg.phase !== 'open' || dlg.accepting} onClick={() => void dlg.accept()}>
          <Icon d={paths.check} sw={2.2} />
        </button>
      )}
    </>
  )

  const values = dlg.view?.values ?? {}
  const messageOf = (key: string | null) => (key === null ? null : (dlg.errors[key] ?? values[key]?.error ?? null))
  // Enter and Esc inside a Desktop field: Accept (once the field has committed) and Cancel
  const keys: RowKeys = {
    onEnter: () => {
      if (canAccept) void dlg.accept()
    },
    onEscape: dlg.cancel,
  }
  const flipOn = (flip: { key: string | null }) => (dlg.sent[flip.key!] ?? values[flip.key!]?.value) === true
  // tick lists (card I10.2): the lists of one group are drawn once, as the tabs of one row, where the first of them stands
  const tickLists = (group: string | undefined): TickList[] =>
    rows
      .filter((r) => r.spec.kind === 'ticks' && r.spec.group === group)
      .map(({ spec }) => {
        const k = spec.key ?? ''
        const ticked = dlg.sent[k] ?? values[k]?.value
        return { spec, ticked: Array.isArray(ticked) ? ticked.filter((x): x is string => typeof x === 'string') : [], error: messageOf(k) }
      })
  const firstOfGroup = (i: number) => {
    const spec = rows[i]!.spec
    return spec.group === undefined || !rows.slice(0, i).some((r) => r.spec.kind === 'ticks' && r.spec.group === spec.group)
  }
  const tickRow = (i: number, key: string) => {
    if (!firstOfGroup(i)) return null
    const group = rows[i]!.spec.group
    const lists = group === undefined ? tickLists(undefined).filter((l) => l.spec.key === key) : tickLists(group)
    return <TickTabs key={`${key}:${i}`} lists={lists} desktop={desktop} empty="Nothing to tick." onTick={(k, ids) => dlg.set({ [k]: ids })} />
  }

  return (
    <DialogArea title={title} onClose={dlg.cancel} actions={actions}>
      <div className="dlg-notices">
        {dlg.phase === 'opening' && <div className="dlg-status">Opening {feature.name}</div>}
        {dlg.phase === 'failed' && (
          <div className="dlg-banner" role="alert">
            {dlg.failure}
          </div>
        )}
        {waitText !== null && (
          <div className="dlg-status" role="status" data-testid="dialog-wait">
            {waitText}
          </div>
        )}
        {dlg.previewError && (
          <div className="dlg-banner" role="alert" data-testid="preview-error">
            {readableError(dlg.previewError)}
          </div>
        )}
        {dlg.problem && (
          <div className="dlg-banner" role="alert" data-testid="dialog-problem">
            {readableError(dlg.problem)}
          </div>
        )}
      </div>
      {desktopOnly && (
        <p className="dlg-desktop-only" data-testid="desktop-only">
          {DESKTOP_ONLY_TEXT}
        </p>
      )}
      {description !== null && !desktopOnly && (
        <div className="dlg-form" data-testid="dialog-form" data-dlg-fields="" data-desktop={desktop ? '' : undefined}>
          {rows.map(({ spec, flip }, i) => {
            const key = spec.key ?? `row${i}`
            const v = values[key]
            if (spec.kind === 'ticks') return tickRow(i, key)
            if (spec.kind === 'choice' && spec.picker === 'studio')
              return <StudioChoiceRow key={`${key}:${i}`} spec={spec} value={dlg.sent[key] ?? v?.value} error={messageOf(key)} store={store} documentId={documentId} foreign={rows.some((r) => r.spec.key === 'source_document')} onPick={(x) => dlg.set({ [key]: x })} />
            if (desktop) {
              switch (spec.kind) {
                case 'num':
                  if (editing === key) break // a pen or a finger opened the pad on it: the Tablet row below draws it
                  return (
                    <Fragment key={`${key}:${i}`}>
                      <DesktopNumberRow spec={spec} value={v} sent={dlg.sent[key]} error={messageOf(key)} variables={variables} keys={keys} onCommit={(text) => dlg.set({ [key]: text })} onPad={() => setPadKey(key)} />
                      {flip !== null && <DesktopCheckRow spec={flip} on={flipOn(flip)} keys={keys} onToggle={() => dlg.set({ [flip.key!]: !flipOn(flip) })} />}
                    </Fragment>
                  )
                case 'choice':
                  return <DesktopChoiceRow key={`${key}:${i}`} spec={spec} value={dlg.sent[key] ?? v?.value} error={messageOf(key)} keys={keys} onPick={(x) => dlg.set({ [key]: x })} />
                case 'check': {
                  const on = (dlg.sent[key] ?? v?.value) === true
                  return <DesktopCheckRow key={`${key}:${i}`} spec={spec} on={on} keys={keys} onToggle={() => dlg.set({ [key]: !on })} />
                }
                case 'text':
                  return <DesktopTextRow key={`${key}:${i}`} spec={spec} value={typeof v?.value === 'string' ? v.value : (v?.text ?? '')} error={messageOf(key)} variables={variables} keys={keys} onCommit={(t) => dlg.set({ [key]: t })} />
              }
            }
            switch (spec.kind) {
              case 'num':
                return (
                  <NumberRow
                    key={`${key}:${i}`}
                    spec={spec}
                    value={v}
                    sent={dlg.sent[key]}
                    error={messageOf(key)}
                    info={null}
                    editing={editing === key}
                    variables={variables}
                    flip={flip === null ? null : <FlipButton spec={flip} on={(dlg.sent[flip.key!] ?? values[flip.key!]?.value) === true} onToggle={() => dlg.set({ [flip.key!]: !((dlg.sent[flip.key!] ?? values[flip.key!]?.value) === true) })} />}
                    onEdit={() => setPadKey(key)}
                    onCommit={(text) => dlg.set({ [key]: text })}
                    onDone={() => setPadKey(null)}
                  />
                )
              case 'choice':
              case 'ops':
                return <ChoiceRow key={`${key}:${i}`} spec={spec} value={dlg.sent[key] ?? v?.value} error={messageOf(key)} onPick={(x) => dlg.set({ [key]: x })} />
              case 'check': {
                const on = (dlg.sent[key] ?? v?.value) === true
                return <CheckRow key={`${key}:${i}`} spec={spec} on={on} onToggle={() => dlg.set({ [key]: !on })} />
              }
              case 'sel':
                return (
                  <SelectionRow
                    key={`${key}:${i}`}
                    spec={spec}
                    items={sel.items(key)}
                    label={(item) => itemLabel(item, outputs, base)}
                    active={sel.activeKey === key}
                    readOnly={isReadOnlyField(spec)}
                    message={sel.refusal?.key === key ? sel.refusal.text : null}
                    onActivate={() => sel.activate(key)}
                    onRemove={(n) => sel.remove(key, n)}
                    // the feature list is under the dialog in Tablet mode: the label's note about it is dropped there
                    title={!desktop && wantsFeatures(spec) ? labelWithoutListNote(spec.label ?? '') || undefined : undefined}
                    words={wantsOnlyFeatures(spec) ? FEATURE_WORDS : undefined}
                  >
                    {sel.activeKey === key && wantsFeatures(spec) && <FeatureCandidates candidates={feat.candidates} chosen={chosenFeatures(sel.items(key))} onToggle={(id) => feat.toggle(key, id)} />}
                  </SelectionRow>
                )
              case 'info':
                return <InfoRow key={`${key}:${i}`} text={spec.text ?? ''} />
              case 'text':
                return <TextRow key={`${key}:${i}`} spec={spec} value={typeof v?.value === 'string' ? v.value : (v?.text ?? '')} error={messageOf(key)} variables={variables} onCommit={(t) => dlg.set({ [key]: t })} />
              default:
                return null
            }
          })}
          {rows.length === 0 && <p className="dlg-status">This feature has nothing to set here.</p>}
          {description.type === 'canvas' && (
            <CalibrateControls editing={dlg.opened?.feature ?? null} desktop={desktop} calibrate={dlg.calibrate} onBegin={() => setPadKey(null)} fieldPad={editing !== null} ready={dlg.phase === 'open' && !dlg.accepting} />
          )}
        </div>
      )}
    </DialogArea>
  )
}
