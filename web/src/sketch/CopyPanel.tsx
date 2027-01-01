import { useEffect, useRef, useState, useSyncExternalStore } from 'react'
import type { MouseEvent } from 'react'
import type { FieldSpec, SelItem } from '../dialog/dialogApi'
import { DesktopNumberRow, SelectionRow } from '../dialog/fields'
import type { RowKeys } from '../dialog/fields'
import { NumberPad, PadField } from '../pad/NumberPad'
import { usePadEditor } from '../pad/usePadEditor'
import { Icon, paths } from '../shell/icons'
import { useMode } from '../shell/mode'
import type { ShellApi } from '../shell/ShellContext'
import { PATTERN_IDS_LABEL, PATTERN_PANEL, patternNeed } from './tools/copy'
import type { CopyTools, PatternBox, PatternPanel, PatternRow, PatternRowKey } from './tools/copy'
import '../dialog/dialog.css'
import './sketch.css'

/*
 * The linear and circular pattern's picks and numbers (card I14.3, FS-78), in one small panel in the dialog area. It reads
 * as a feature dialog does: two selection boxes drawn by the dialog's own SelectionRow, "Entities to pattern" (any number)
 * and "Centre point" or "Direction" (one), each showing its picks as chips with a cross; a tap on a box makes it the one
 * the next taps in the sketch go into. A line under them says what is still needed. Then the two numbers. Tablet mode: a
 * tap on a number opens the on-screen pad on it, as the feature dialog's number rows do, and every key redraws the ghost;
 * the pad does not open by itself, since the picks come first, and a tap on a box puts it away. Desktop mode: I9.16's
 * typed fields, one data-dlg-fields group (Tab moves between them), Enter in Instances moves to the second row and Enter
 * there accepts; a pen tap opens the pad.
 */

/**
 * The panel opens the moment its tool is chosen, and the Draw list's rows choose on the pointer's lift: the list closes and
 * the browser's click for that same tap then lands on whatever of the panel is under the finger (a number, a box, Cancel).
 * So a pointer's click counts only after a press on the panel itself; a click from the keyboard (detail 0) always counts.
 */
function usePressGuard() {
  const pressed = useRef(false)
  return {
    onPointerDownCapture: () => {
      pressed.current = true
    },
    onClickCapture: (e: MouseEvent) => {
      if (pressed.current || e.detail === 0) return
      e.stopPropagation()
      e.preventDefault()
    },
  }
}

interface RowLook {
  key: PatternRowKey
  label: string
  unit: string | null
}

const PLAIN_NUMBER = /^[+-]?(\d+\.?\d*|\.\d+)$/

/** A Tablet row, closed: its label and the value as a button that opens the pad. */
function TabletRow({ look, row, onEdit }: { look: RowLook; row: PatternRow; onEdit: () => void }) {
  const t = row.text.trim()
  const shown = look.unit !== null && PLAIN_NUMBER.test(t) ? `${t} ${look.unit}` : t
  return (
    <div className="dlg-row" data-testid={`copy-row-${look.key}`}>
      <div className="dlg-label">{look.label}</div>
      <div className="dlg-number">
        <button type="button" className="dlg-field" data-invalid={row.error !== null ? '' : undefined} aria-label={`${look.label}, ${shown}. Tap to edit on the pad`} onClick={onEdit}>
          <span>{shown}</span>
        </button>
      </div>
      {row.error !== null && (
        <div className="dlg-message" role="alert">
          {row.error}
        </div>
      )}
    </div>
  )
}

/** A row on the pad: every key is a change of the row (the ghost follows); Enter closes the pad, Cancel puts the opening text back. */
function PadRow({ look, row, tool, variables, onDone }: { look: RowLook; row: PatternRow; tool: CopyTools; variables: readonly string[]; onDone: () => void }) {
  const [opening] = useState(row.text)
  const editor = usePadEditor({
    value: opening,
    variables,
    onChange: (text) => tool.edit(look.key, text),
    onCommit: onDone,
    onCancel: () => {
      tool.edit(look.key, opening)
      onDone()
    },
  })
  const box = useRef<HTMLDivElement>(null)
  useEffect(() => {
    box.current?.scrollIntoView?.({ block: 'nearest' })
  }, [])
  return (
    <div className="dlg-row" data-testid={`copy-row-${look.key}`}>
      <div ref={box} className="dlg-number">
        <div className="dlg-number-field">
          <PadField editor={editor} label={look.unit !== null ? `${look.label} (${look.unit})` : look.label} />
        </div>
        <NumberPad editor={editor} />
      </div>
      {row.error !== null && (
        <div className="dlg-message" role="alert">
          {row.error}
        </div>
      )}
    </div>
  )
}

function PanelRows({ tool, panel, variables }: { tool: CopyTools; panel: PatternPanel; variables: readonly string[] }) {
  const desktop = useMode() === 'desktop'
  // the row on the pad: Tablet mode's tapped row, or a Desktop row a pen or a finger pressed. No row when the panel opens:
  // the picks come first, and the pad would push the boxes out of a short screen (FS-78)
  const [padKey, setPadKey] = useState<PatternRowKey | null>(null)
  const form = useRef<HTMLDivElement>(null)
  const guard = usePressGuard()
  const look = PATTERN_PANEL[panel.tool]
  const rows: RowLook[] = [
    { key: 'count', label: 'Instances', unit: null },
    { key: 'second', label: look.second, unit: look.unit },
  ]
  const field = (key: PatternRowKey) => form.current?.querySelector<HTMLInputElement>(`input[data-field-key="${key}"]`) ?? null
  // Desktop mode: the count is typed first, as on the desktop
  useEffect(() => {
    if (!desktop) return
    const el = field('count')
    el?.focus()
    el?.select()
  }, [desktop])
  // Desktop mode: a click in the sketch may take the focus; with both boxes filled it is back on Instances, so the
  // desktop's keystrokes (count, Enter, spacing, Enter) follow the last pick as they did when the panel opened after it
  const picked = panel.ids.length > 0 && panel.target !== null
  useEffect(() => {
    const at = document.activeElement
    if (!desktop || !picked || (at instanceof HTMLInputElement && form.current?.contains(at))) return
    const el = field('count')
    el?.focus()
    el?.select()
  }, [desktop, picked])
  // Desktop mode: the server's opening spacing can arrive after Enter in Instances has put the focus on an empty Spacing
  // (a preview goes through the sketch solver). It is selected there, as it is when it arrives first, so the spacing typed
  // next replaces it and is not added to its end. A field already being typed in shows its own text and is left alone.
  const second = panel.second.text
  const secondWasEmpty = useRef(second.trim() === '')
  useEffect(() => {
    const el = field('second')
    if (desktop && secondWasEmpty.current && second.trim() !== '' && el !== null && document.activeElement === el && el.value === second) el.select()
    secondWasEmpty.current = second.trim() === ''
  }, [desktop, second])
  const keysOf = (key: PatternRowKey): RowKeys => ({
    // the desktop's keystrokes: count, Enter, spacing, Enter
    onEnter: () => {
      if (key === 'second') {
        tool.accept()
        return
      }
      if (tool.getState().panel?.count.error !== null) return
      const next = field('second')
      next?.focus()
      next?.select()
    },
    onEscape: tool.cancel,
  })
  const box = (key: PatternBox, label: string, multi: boolean, names: readonly string[], onRemove: (i: number) => void) => {
    const spec: FieldSpec = { key, kind: 'sel', standard: true, visible: true, label, multi }
    const items: SelItem[] = names.map((name) => ({ ok: true, name }))
    return (
      <SelectionRow
        spec={spec}
        items={items}
        label={(item) => item.name ?? ''}
        active={panel.active === key}
        readOnly={false}
        message={panel.note?.box === key ? panel.note.text : null}
        onActivate={() => {
          // the box is what is being filled now: the pad goes (its text is the row's already)
          setPadKey(null)
          tool.activate(key)
        }}
        onRemove={onRemove}
      />
    )
  }
  const targetName = tool.targetLabel()
  const need = patternNeed(panel)
  return (
    <div ref={form} className="dlg-form copy-panel" data-testid="copy-panel" data-dlg-fields="" data-desktop={desktop ? '' : undefined} {...guard}>
      {box('ids', PATTERN_IDS_LABEL, true, tool.idLabels(), (i) => tool.removeId(panel.ids[i]!))}
      {box('target', look.target, false, targetName === null ? [] : [targetName], () => tool.clearTarget())}
      {need !== null && (
        <div className="dlg-info dlg-info-row" role="status" data-testid="copy-need">
          {need}
        </div>
      )}
      {rows.map((r) => {
        const row = panel[r.key]
        if (padKey === r.key) return <PadRow key={r.key} look={r} row={row} tool={tool} variables={variables} onDone={() => setPadKey(null)} />
        if (desktop) {
          const spec: FieldSpec = { key: r.key, kind: 'num', standard: true, visible: true, label: r.label, unit: r.unit }
          return (
            <DesktopNumberRow
              key={r.key}
              spec={spec}
              value={{ value: undefined, text: row.text }}
              sent={undefined}
              error={row.error}
              variables={variables}
              keys={keysOf(r.key)}
              onCommit={(text) => tool.edit(r.key, text)}
              onPad={() => setPadKey(r.key)}
            />
          )
        }
        return <TabletRow key={r.key} look={r} row={row} onEdit={() => setPadKey(r.key)} />
      })}
      {panel.refusal !== null && (
        <div className="dlg-message copy-refusal" role="alert" data-testid="copy-refusal">
          {panel.refusal}
        </div>
      )}
    </div>
  )
}

/** The panel's body: the two selection boxes, what is still needed, the two number rows and the server's refusal under them. */
export function CopyPanel({ tool, variables }: { tool: CopyTools; variables: readonly string[] }) {
  const { panel } = useSyncExternalStore(tool.subscribe, tool.getState)
  if (panel === null) return null
  return <PanelRows key={panel.seq} tool={tool} panel={panel} variables={variables} />
}

/** Cancel and Accept in the dialog header, as a feature dialog has them. */
export function CopyActions({ tool }: { tool: CopyTools }) {
  const state = useSyncExternalStore(tool.subscribe, tool.getState)
  const guard = usePressGuard()
  if (state.panel === null) return null
  return (
    <span style={{ display: 'contents' }} {...guard}>
      <button type="button" className="dlg-action" aria-label="Cancel" disabled={state.panel.pending} onClick={tool.cancel}>
        <Icon d={paths.close} />
      </button>
      <button type="button" className="dlg-action dlg-accept" aria-label="Accept" disabled={!tool.canAccept()} onClick={() => void tool.accept()}>
        <Icon d={paths.check} sw={2.2} />
      </button>
    </span>
  )
}

/** Opens and closes the pattern panel in the shell's dialog area; the shell binds its current API and variables after each render. */
export class CopyDock {
  private api: ShellApi | null = null
  private vars: readonly string[] = []

  bind(api: ShellApi, variables: readonly string[]): void {
    this.api = api
    this.vars = variables
  }
  readonly variables = (): readonly string[] => this.vars
  readonly open = (tool: CopyTools): void => {
    const panel = tool.getState().panel
    if (panel === null) return
    this.api?.openDialog(PATTERN_PANEL[panel.tool].title, <CopyPanel tool={tool} variables={this.vars} />, <CopyActions tool={tool} />)
  }
  readonly close = (): void => this.api?.closeDialog()
}
