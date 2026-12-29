import { useCallback, useLayoutEffect, useMemo, useRef, useState } from 'react'
import { Icon, paths } from '../shell/icons'
import { Modal, ModalButtons } from '../shell/Modal'
import { useContextMenu } from '../shell/Menu'
import { partMenu } from '../shell/contextMenus'
import type { PartActions } from '../shell/contextMenus'
import { useMenuPress } from '../shell/rightClick'
import { anchorOf, Popover, PopoverItem } from '../shell/Popover'
import type { Anchor } from '../shell/Popover'
import { TextPrompt } from '../shell/TextPrompt'
import { size } from '../theme/tokens'
import type { DisplayPart, Part, StudioModel } from '../wire'
import { cssColor, PART_PALETTE, sameColor } from './partPalette'
import type { FeatureEdits } from './useFeatureEdits'
import { useRowEye } from './useRowEye'

/** A row of the list: a part of the manifest (card I2.4) or of full outputs; the list reads its id, name, colour and eye. */
type ListedPart = Part | DisplayPart

interface Props {
  outputs: StudioModel
  selected: string | null
  edits: FeatureEdits
  onSelect: (id: string) => void
  /** Every part id in the selection (a group row selects its copies). Absent: just `selected`. */
  selectedIds?: readonly string[]
  /** Select these parts, replacing the selection (a group row). Absent: the first one goes to `onSelect`. */
  onSelectMany?: (ids: readonly string[]) => void
  /** Desktop mode's context menu: Isolate and Delete part, which the shell does (the view and the Delete part feature). */
  partActions?: { isolate: (id: string) => void; remove: (id: string) => void }
}

type Dialog = { kind: 'rename' | 'colour'; part: ListedPart } | { kind: 'group-colour'; parts: readonly ListedPart[] }

function PartButton({ part, selected, canMenu, onSelect, onMenu, onContext }: { part: ListedPart; selected: boolean; canMenu: boolean; onSelect: () => void; onMenu: (el: HTMLElement) => void; onContext: (x: number, y: number) => void }) {
  const press = useMenuPress(canMenu, onMenu, onContext)
  return (
    <button
      type="button"
      className="panel-row part-select"
      data-part={part.id}
      data-hidden={part.hidden ? '' : undefined}
      aria-current={selected ? 'true' : undefined}
      aria-haspopup={canMenu ? 'menu' : undefined}
      onClick={onSelect}
      {...press}
    >
      <Icon d={paths.cube} px={size.iconSmall} stroke="var(--c-inkSoft)" />
      <span className="row-text">
        <span className="row-name">{part.name}</span>
      </span>
      <span className="part-swatch" data-testid="part-swatch" style={{ background: cssColor(part.color) }} />
    </button>
  )
}

function PartRow({ part, child, selected, edits, onSelect, onMenu, onContext }: { part: ListedPart; child: boolean; selected: boolean; edits: FeatureEdits; onSelect: () => void; onMenu: (el: HTMLElement) => void; onContext: (x: number, y: number) => void }) {
  const { eye, bind } = useRowEye(part.hidden)
  return (
    <li className={child ? 'part-row part-child' : 'part-row'} data-part-row={part.id} data-hidden={part.hidden ? '' : undefined} data-selected={selected ? '' : undefined} {...bind}>
      <PartButton part={part} selected={selected} canMenu={!edits.disabled} onSelect={onSelect} onMenu={onMenu} onContext={onContext} />
      <button
        type="button"
        className="icon-button part-eye"
        aria-label={part.hidden ? `Show ${part.name}` : `Hide ${part.name}`}
        data-part-eye={part.id}
        data-eye={eye}
        disabled={edits.disabled || edits.busy}
        onClick={() => edits.setPartHidden(part.id, !part.hidden)}
      >
        <Icon d={part.hidden ? paths.eyeOff : paths.eye} px={size.iconSmall} />
      </button>
    </li>
  )
}

/** What the list shows: a part, or a group of Repeated parts (same `group`, two or more) with the copies under it when open. */
type Row = { kind: 'part'; part: ListedPart; child: boolean } | { kind: 'group'; key: string; parts: readonly ListedPart[]; open: boolean }

const groupKeyOf = (p: ListedPart): string | null => ('group' in p && p.group !== '' ? p.group : null)

/** Rows to mount past the visible ones, each side. */
const OVERSCAN = 6
/** Rows to assume when the list has no measured scrolling box (no layout yet). */
const FALLBACK_ROWS = 40
const FALLBACK_ROW_PX = 44

function scrollParentOf(el: HTMLElement): HTMLElement | null {
  for (let n = el.parentElement; n !== null; n = n.parentElement) {
    const o = getComputedStyle(n).overflowY
    if (o === 'auto' || o === 'scroll') return n
  }
  return el.closest<HTMLElement>('[data-testid="panel-body"]')
}

function GroupRow({ parts, open, selected, edits, onToggle, onSelect, onColour }: { parts: readonly ListedPart[]; open: boolean; selected: boolean; edits: FeatureEdits; onToggle: () => void; onSelect: () => void; onColour: () => void }) {
  const first = parts[0]!
  const name = first.name
  const hidden = parts.every((p) => p.hidden)
  const { eye, bind } = useRowEye(hidden)
  return (
    <li className="part-row part-group" data-group-row={groupKeyOf(first) ?? undefined} data-hidden={hidden ? '' : undefined} data-selected={selected ? '' : undefined} {...bind}>
      <button type="button" className="panel-row part-select" data-group={groupKeyOf(first) ?? undefined} aria-current={selected ? 'true' : undefined} onClick={onSelect}>
        <Icon d={paths.cube} px={size.iconSmall} stroke="var(--c-inkSoft)" />
        <span className="row-text">
          <span className="row-name">
            {name} <span className="part-count">×{parts.length}</span>
          </span>
        </span>
        <span className="part-swatch" data-testid="part-swatch" style={{ background: cssColor(first.color) }} />
      </button>
      <button type="button" className="icon-button part-eye part-colour" aria-label={`Colour ${name} group`} disabled={edits.disabled || edits.busy} onClick={onColour}>
        <Icon d={paths.drop} px={size.iconSmall} />
      </button>
      <button
        type="button"
        className="icon-button part-eye"
        aria-label={hidden ? `Show ${name} group` : `Hide ${name} group`}
        data-group-eye={groupKeyOf(first) ?? undefined}
        data-eye={eye}
        disabled={edits.disabled || edits.busy}
        onClick={() => edits.setPartsHidden(parts.map((p) => p.id), !hidden)}
      >
        <Icon d={hidden ? paths.eyeOff : paths.eye} px={size.iconSmall} />
      </button>
      <button type="button" className="icon-button part-eye part-disclose" aria-expanded={open} aria-label={`${open ? 'Collapse' : 'Expand'} ${name} group`} onClick={onToggle}>
        <Icon d={open ? paths.chevronDown : paths.chevronRight} px={size.iconSmall} />
      </button>
    </li>
  )
}

function ColourDialog({ part, label, onPick, onCancel }: { part: ListedPart; label?: string; onPick: (rgb: readonly number[] | null) => void; onCancel: () => void }) {
  return (
    <Modal title="Part colour" onClose={onCancel}>
      <p className="modal-message">Colour for {label ?? part.name}.</p>
      <div className="colour-grid" role="group" aria-label="Colours">
        {PART_PALETTE.map((c) => (
          <button
            key={c.name}
            type="button"
            className="colour-choice"
            aria-label={c.name}
            aria-pressed={sameColor(part.color, c.rgb)}
            style={{ background: cssColor(c.rgb) }}
            onClick={() => onPick(c.rgb)}
          />
        ))}
      </div>
      <ModalButtons
        buttons={[
          { label: 'Cancel', onClick: onCancel },
          ...(label === undefined ? [{ label: 'Default colour', onClick: () => onPick(null) }] : []),
        ]}
      />
    </Modal>
  )
}

/**
 * The Parts list of a Part Studio, under the feature list: the heading "Parts (n)" and one 44 px row per part with a
 * cube, its name and a swatch of its colour, and the eye as a 44 px button at the right end. A tap on the row selects the
 * part; a press of 500 ms opens its menu (Rename, Colour, Hide or Show). The eye, rename and colour are
 * set_part_override. Context bodies are other tabs' bodies, not parts of this studio: they are not listed.
 * The desktop's split into Parts and Surfaces is left out on purpose.
 */
export function PartsList({ outputs, selected, edits, onSelect, selectedIds, onSelectMany, partActions }: Props) {
  const [menu, setMenu] = useState<{ part: ListedPart; anchor: Anchor } | null>(null)
  const [dialog, setDialog] = useState<Dialog | null>(null)
  const parts: readonly ListedPart[] = outputs.parts
  const [open, setOpen] = useState<ReadonlySet<string>>(new Set())
  const [seen, setSeen] = useState<string | null>(null)
  const ul = useRef<HTMLUListElement>(null)
  const [win, setWin] = useState({ first: 0, count: FALLBACK_ROWS, px: FALLBACK_ROW_PX })

  // groups: parts of one list that share a `group` (two or more); a group of one is an ordinary row
  const groups = useMemo(() => {
    const by = new Map<string, ListedPart[]>()
    for (const p of parts) {
      const k = groupKeyOf(p)
      if (k !== null) by.set(k, [...(by.get(k) ?? []), p])
    }
    for (const [k, v] of by) if (v.length < 2) by.delete(k)
    return by
  }, [parts])
  const groupOf = useMemo(() => {
    const m = new Map<string, string>()
    for (const [k, v] of groups) for (const p of v) m.set(p.id, k)
    return m
  }, [groups])

  // a part picked in the viewport opens its group (adjusting state while rendering: the row is there in this render)
  if (selected !== seen) {
    setSeen(selected)
    const g = selected === null ? undefined : groupOf.get(selected)
    if (g !== undefined && !open.has(g)) setOpen(new Set(open).add(g))
  }

  const rows = useMemo(() => {
    const out: Row[] = []
    for (const p of parts) {
      const k = groupOf.get(p.id)
      if (k === undefined) out.push({ kind: 'part', part: p, child: false })
      else if (groups.get(k)![0] === p) {
        const isOpen = open.has(k)
        out.push({ kind: 'group', key: k, parts: groups.get(k)!, open: isOpen })
        if (isOpen) for (const c of groups.get(k)!) out.push({ kind: 'part', part: c, child: true })
      }
    }
    return out
  }, [parts, groups, groupOf, open])

  // windowing: rows have one fixed height (--feature-row), so the rows in view come from the scroll position
  /** The height of a mounted row (every row has the one height the CSS gives it); `fallback` when none is mounted. */
  const rowPx = (el: HTMLElement, fallback: number) => el.querySelector('li')?.getBoundingClientRect().height || fallback
  const measure = useCallback(() => {
    const el = ul.current
    const sp = el === null ? null : scrollParentOf(el)
    let next = { first: 0, count: FALLBACK_ROWS, px: FALLBACK_ROW_PX }
    if (el !== null && sp !== null && sp.clientHeight > 0) {
      const px = rowPx(el, win.px)
      const top = el.getBoundingClientRect().top - sp.getBoundingClientRect().top + sp.scrollTop
      next = { first: Math.max(0, Math.floor((sp.scrollTop - top) / px)), count: Math.ceil(sp.clientHeight / px) + 1, px }
    }
    setWin((w) => (w.first === next.first && w.count === next.count && w.px === next.px ? w : next))
  }, [win.px])
  useLayoutEffect(() => {
    const el = ul.current
    const sp = el === null ? null : scrollParentOf(el)
    measure()
    if (sp === null) return
    sp.addEventListener('scroll', measure, { passive: true })
    const ro = typeof ResizeObserver === 'undefined' ? null : new ResizeObserver(measure)
    ro?.observe(sp)
    return () => {
      sp.removeEventListener('scroll', measure)
      ro?.disconnect()
    }
  }, [measure, rows.length])

  // scroll a part picked in the viewport into view in the list
  const rowsRef = useRef(rows)
  useLayoutEffect(() => {
    rowsRef.current = rows
  }, [rows])
  useLayoutEffect(() => {
    const el = ul.current
    if (selected === null || el === null) return
    const sp = scrollParentOf(el)
    const at = rowsRef.current.findIndex((r) => r.kind === 'part' && r.part.id === selected)
    if (sp === null || at < 0 || sp.clientHeight === 0) return
    const px = rowPx(el, win.px)
    const y = el.getBoundingClientRect().top - sp.getBoundingClientRect().top + sp.scrollTop + at * px
    if (y < sp.scrollTop || y + px > sp.scrollTop + sp.clientHeight) {
      sp.scrollTop = Math.max(0, y - (sp.clientHeight - px) / 2)
      measure()
    }
  }, [selected, measure, win.px])

  const chosen = useMemo(() => new Set(selectedIds ?? (selected === null ? [] : [selected])), [selectedIds, selected])
  const selectMany = (ids: readonly string[]) => (onSelectMany !== undefined ? onSelectMany(ids) : onSelect(ids[0]!))
  const px = win.px
  const from = Math.max(0, win.first - OVERSCAN)
  const to = Math.min(rows.length, win.first + win.count + OVERSCAN)
  const close = () => setMenu(null)
  const context = useContextMenu()
  const openContext = (part: ListedPart, x: number, y: number) => {
    const actions: PartActions = {
      rename: () => setDialog({ kind: 'rename', part }),
      colour: () => setDialog({ kind: 'colour', part }),
      setHidden: (hidden) => edits.setPartHidden(part.id, hidden),
      isolate: partActions && (() => partActions.isolate(part.id)),
      remove: partActions && (() => partActions.remove(part.id)),
    }
    context.open({ x, y, label: `${part.name} menu`, ...partMenu(part, { busy: edits.busy, actions }) })
  }
  return (
    <>
      {context.node}
      <div className="parts-heading" id="parts-heading">
        Parts ({parts.length})
      </div>
      <ul className="parts-list" aria-labelledby="parts-heading" data-testid="parts-list" ref={ul} style={{ paddingTop: from * px, paddingBottom: (rows.length - to) * px }}>
        {rows.slice(from, to).map((r) =>
          r.kind === 'group' ? (
            <GroupRow
              key={`g:${r.key}`}
              parts={r.parts}
              open={r.open}
              selected={r.parts.every((p) => chosen.has(p.id))}
              edits={edits}
              onColour={() => setDialog({ kind: 'group-colour', parts: r.parts })}
              onToggle={() => setOpen((o) => { const n = new Set(o); if (!n.delete(r.key)) n.add(r.key); return n })}
              onSelect={() => selectMany(r.parts.map((p) => p.id))}
            />
          ) : (
            <PartRow key={r.part.id} part={r.part} child={r.child} selected={chosen.has(r.part.id)} edits={edits} onSelect={() => onSelect(r.part.id)} onMenu={(el) => setMenu({ part: r.part, anchor: anchorOf(el) })} onContext={(x, y) => openContext(r.part, x, y)} />
          ),
        )}
      </ul>
      {menu && (
        <Popover anchor={menu.anchor} label={`${menu.part.name} menu`} onClose={close}>
          <PopoverItem
            label="Rename"
            icon={<Icon d={paths.sketch} />}
            disabled={edits.busy}
            onClick={() => {
              close()
              setDialog({ kind: 'rename', part: menu.part })
            }}
          />
          <PopoverItem
            label="Colour"
            icon={<Icon d={paths.drop} />}
            disabled={edits.busy}
            onClick={() => {
              close()
              setDialog({ kind: 'colour', part: menu.part })
            }}
          />
          <PopoverItem
            label={menu.part.hidden ? 'Show' : 'Hide'}
            icon={<Icon d={menu.part.hidden ? paths.eye : paths.eyeOff} />}
            disabled={edits.busy}
            onClick={() => {
              close()
              edits.setPartHidden(menu.part.id, !menu.part.hidden)
            }}
          />
        </Popover>
      )}
      {dialog?.kind === 'rename' && (
        <TextPrompt
          title="Rename part"
          label="Name"
          initial={dialog.part.name}
          confirmLabel="Rename"
          onSubmit={async (value) => {
            const problem = await edits.renamePart(dialog.part.id, value)
            if (typeof problem === 'string') return problem
            setDialog(null)
          }}
          onCancel={() => setDialog(null)}
        />
      )}
      {dialog?.kind === 'group-colour' && (
        <ColourDialog
          part={dialog.parts[0]!}
          label={`${dialog.parts[0]!.name} ×${dialog.parts.length}`}
          onPick={(rgb) => {
            const parts = dialog.parts
            setDialog(null)
            if (rgb !== null) void edits.setPartsColor(parts.map((p) => p.id), rgb)
          }}
          onCancel={() => setDialog(null)}
        />
      )}
      {dialog?.kind === 'colour' && (
        <ColourDialog
          part={dialog.part}
          onPick={(rgb) => {
            const part = dialog.part
            setDialog(null)
            void edits.setPartColor(part.id, rgb)
          }}
          onCancel={() => setDialog(null)}
        />
      )}
    </>
  )
}
