import { Fragment, useState } from 'react'
import type React from 'react'
import { Icon, paths } from '../shell/icons'
import { ConfirmDialog } from '../shell/Modal'
import { useMode } from '../shell/mode'
import { anchorOf, Popover, PopoverItem } from '../shell/Popover'
import type { Anchor } from '../shell/Popover'
import { useMenuPress } from '../shell/rightClick'
import { size } from '../theme/tokens'
import { cssColor } from '../features/partPalette'
import type { AssemblyOutputs, InstanceConnector, InstanceEntry, MateEntry, RelationEntry } from '../wire'
import type { AssemblyEdits } from './useAssembly'
import { useRowEye } from '../features/useRowEye'
import '../features/features.css'
import './assembly.css'
import './relations.css'

/** What a mate row does (card I10.6): the double click and the Tablet popover; the Desktop menu is the shell's (`onContext`). */
export interface MateRowActions {
  edit: (mate: MateEntry) => void
  rename: (mate: MateEntry) => void
  setSuppressed: (mate: MateEntry, suppressed: boolean) => void
  remove: (mate: MateEntry) => void
}

/** What a relation row does (card I2.5): the double click and the Tablet popover; the Desktop menu is the shell's (`onContext`). */
export interface RelationRowActions {
  edit: (relation: RelationEntry) => void
  rename: (relation: RelationEntry) => void
  setSuppressed: (relation: RelationEntry, suppressed: boolean) => void
  remove: (relation: RelationEntry) => void
}

interface Props {
  collapsed: boolean
  /** Dialog open: the dialog covers the panel, so collapsing it is off. */
  locked: boolean
  /** The Assembly's outputs, or null while they load. */
  outputs: AssemblyOutputs | null
  /** The load of this Assembly failed (the shell's banner says why): with no outputs, the body says so, not "Loading". */
  failed?: boolean
  /** The instance selected (alone) in the view or the list, or null. */
  selected: string | null
  edits: AssemblyEdits
  /** Edit, Rename, Suppress and Delete of a mate; without it the Mates list is read-only. */
  mates?: MateRowActions
  /** Edit, Rename, Suppress and Delete of a relation, listed under its first mate; without it the relations are read-only. */
  relations?: RelationRowActions
  /** A click on a mate row while a relation is being made: the mate goes to the dialog's active field. Without it a click does nothing. */
  onMate?: (mate: MateEntry) => void
  onSelect: (instance: InstanceEntry) => void
  /** Edit of the selected Standard part instance (card I2.8): its size and length. Without it the panel offers no Edit. */
  onEditStandard?: (instance: InstanceEntry) => void
  /**
   * A mate connector row under an instance (FS-78, as the desktop's Instances list): while a mate is being made the
   * connector is one end of it, else its instance is selected. Without it a connector row selects its instance.
   */
  onConnector?: (instance: InstanceEntry, connector: InstanceConnector) => void
  /** Desktop mode: a right click on an instance row or a mate row (x, y: where, in window coordinates); the shell opens the menu. */
  onContext?: (target: { kind: 'instance'; instance: InstanceEntry } | { kind: 'mate'; mate: MateEntry } | { kind: 'relation'; relation: RelationEntry }, x: number, y: number) => void
  onCollapsedChange: (collapsed: boolean) => void
}

/** Mate types as the desktop spells them in its list ("revolute" -> "Revolute"). */
const typeLabel = (t: string): string => (t.length === 0 ? t : t[0]!.toUpperCase() + t.slice(1).replace(/_/g, ' '))

/**
 * The caret before an instance that offers mate connectors (FS-78): it shows or hides them as rows under the instance,
 * like the desktop's ▸ / ▾. `null` keeps the caret's column empty, so the names of a list that has carets line up.
 */
function ConnectorCaret({ inst, open, onToggle }: { inst: InstanceEntry; open: boolean | null; onToggle: () => void }) {
  if (open === null) return <span className="instance-caret" aria-hidden="true" />
  return (
    <button type="button" className="icon-button instance-caret" data-instance-caret={inst.id} aria-expanded={open} aria-label={`${open ? 'Hide' : 'Show'} the mate connectors of ${inst.name}`} title={`${open ? 'Hide' : 'Show'} the mate connectors`} onClick={onToggle}>
      <Icon d={open ? paths.chevronDown : paths.chevronRight} px={size.iconSmall} stroke="var(--c-muted)" />
    </button>
  )
}

/** The desktop's words for a connector row: its name, or "Mate connector" when it has none. */
export const connectorLabel = (c: InstanceConnector): string => c.name || 'Mate connector'

/**
 * A mate connector row under its instance (FS-78), as the desktop lists them: indented, muted, no icon, the name only. A tap or
 * click does what the desktop's click does (see `Props.onConnector`); it has no menu, as the desktop's row has none.
 */
function ConnectorRow({ inst, connector, onClick }: { inst: InstanceEntry; connector: InstanceConnector; onClick: () => void }) {
  const name = connectorLabel(connector)
  const from = connector.kind === 'origin' ? 'at its origin' : 'from its Part Studio'
  return (
    <li className="part-row connector-row" data-connector-row={`${inst.id}/${connector.id}`}>
      <button type="button" className="panel-row connector-select" data-connector={connector.id} data-connector-of={inst.id} title={`Mate connector “${name}” of ${inst.name}, ${from}\nClick it while adding a mate to use it as one end`} onClick={onClick}>
        <span className="row-text">
          <span className="row-name">{name}</span>
        </span>
      </button>
    </li>
  )
}

function InstanceRow({ inst, error, selected, edits, caret, onSelect, onMenu, onContext }: { inst: InstanceEntry; error: string | undefined; selected: boolean; edits: AssemblyEdits; caret: React.ReactNode; onSelect: () => void; onMenu: (el: HTMLElement) => void; onContext: (x: number, y: number) => void }) {
  const state = error !== undefined ? 'failed' : undefined
  const off = edits.disabled || edits.busy
  const eyeOf = useRowEye(inst.hidden)
  // Tablet mode: a long press opens the popover; Desktop mode: a right click opens the context menu (the shell's)
  const right = useMenuPress(!edits.disabled, onMenu, onContext)
  return (
    <li {...eyeOf.bind} className="part-row instance-row" data-instance-row={inst.id} data-hidden={inst.hidden ? '' : undefined} data-fixed={inst.fixed ? '' : undefined} data-selected={selected ? '' : undefined}>
      {caret}
      <button type="button" className="panel-row part-select" data-instance={inst.id} data-state={state} aria-current={selected ? 'true' : undefined} aria-haspopup={edits.disabled ? undefined : 'menu'} onClick={onSelect} {...right}>
        {/* a list with carets has the caret where the cube was (the desktop's row: caret, then the name; the swatch stays) */}
        {caret === null && <Icon d={paths.cube} px={size.iconSmall} stroke="var(--c-inkSoft)" />}
        <span className="row-text">
          <span className="row-name">{inst.name}</span>
          {error !== undefined && <span className="row-message">{error}</span>}
        </span>
        <span className="part-swatch" style={{ background: cssColor(inst.color) }} />
      </button>
      <button
        type="button"
        className="icon-button part-eye instance-fixed"
        aria-label={inst.fixed ? `Unfix ${inst.name}` : `Fix ${inst.name}`}
        aria-pressed={inst.fixed}
        data-instance-fixed={inst.id}
        data-eye={eyeOf.eyeFor(inst.fixed)}
        disabled={off}
        onClick={() => edits.setFixed(inst.id, !inst.fixed)}
      >
        <Icon d={paths.lock} px={size.iconSmall} />
      </button>
      <button
        type="button"
        className="icon-button part-eye"
        aria-label={inst.hidden ? `Show ${inst.name}` : `Hide ${inst.name}`}
        data-instance-eye={inst.id}
        data-eye={eyeOf.eye}
        disabled={off}
        onClick={() => edits.setHidden(inst.id, !inst.hidden)}
      >
        <Icon d={inst.hidden ? paths.eyeOff : paths.eye} px={size.iconSmall} />
      </button>
    </li>
  )
}

function MateRow({ mate, names, error, canEdit, onEdit, onPick, onMenu, onContext }: { mate: MateEntry; names: ReadonlyMap<string, string>; error: string | undefined; canEdit: boolean; onEdit: () => void; onPick?: () => void; onMenu: (el: HTMLElement) => void; onContext: (x: number, y: number) => void }) {
  // Tablet mode: a long press opens the popover; Desktop mode: a right click opens the context menu (the shell's) and a double click edits
  const press = useMenuPress(canEdit, onMenu, onContext)
  const detail = `${typeLabel(mate.type)}: ${names.get(mate.a) ?? mate.a} and ${names.get(mate.b) ?? mate.b}${mate.suppressed ? ', suppressed' : ''}`
  // Desktop mode shows the name alone (assembly.css); the type and the instances are the row's tooltip there
  return (
    <li className="mate-row" data-mate-row={mate.id} data-state={error !== undefined ? 'failed' : mate.suppressed ? 'suppressed' : undefined} title={detail} aria-haspopup={canEdit ? 'menu' : undefined} data-pickable={onPick ? '' : undefined} {...press} onClick={onPick} onDoubleClick={() => canEdit && onEdit()}>
      <span className="row-text">
        <span className="row-name">{mate.name}</span>
        <span className="row-message mate-detail">{detail}</span>
        {error !== undefined && <span className="row-message mate-error">{error}</span>}
      </span>
    </li>
  )
}

const RELATION_TYPE: Readonly<Record<string, string>> = { linear: 'Linear', gear: 'Gear', rack_pinion: 'Rack and pinion', screw: 'Screw' }

/** A relation under its first mate: its name, and its type, its two mates and its ratio as the row's tooltip. */
function RelationRow({ relation, names, error, canEdit, onEdit, onMenu, onContext }: { relation: RelationEntry; names: ReadonlyMap<string, string>; error: string | undefined; canEdit: boolean; onEdit: () => void; onMenu: (el: HTMLElement) => void; onContext: (x: number, y: number) => void }) {
  const press = useMenuPress(canEdit, onMenu, onContext)
  const mates = relation.a.mate === relation.b.mate ? names.get(relation.a.mate) : `${names.get(relation.a.mate) ?? relation.a.mate} and ${names.get(relation.b.mate) ?? relation.b.mate}`
  const detail = `${RELATION_TYPE[relation.type] ?? typeLabel(relation.type)}: ${mates ?? relation.a.mate}, ratio ${relation.ratio}${relation.reverse ? ', reversed' : ''}${relation.suppressed ? ', suppressed' : ''}`
  const message = error ?? relation.error ?? undefined
  return (
    <li className="relation-row" data-relation-row={relation.id} data-state={message !== undefined ? 'failed' : relation.suppressed ? 'suppressed' : undefined} title={detail} aria-haspopup={canEdit ? 'menu' : undefined} {...press} onDoubleClick={() => canEdit && onEdit()}>
      <span className="row-text">
        <span className="row-name">{relation.name}</span>
        <span className="row-message mate-detail">{detail}</span>
        {message !== undefined && <span className="row-message mate-error">{message}</span>}
      </span>
    </li>
  )
}

/**
 * The Assembly panel (card I8.1), in the place of the feature panel on an Assembly tab: "Instances (n)", one 44 px row per
 * instance (a tap selects it, with the same cube, name and colour swatch as the Parts list), a fixed toggle and the eye at the right end; under the
 * selected instance a Delete button (after a confirmation); then "Mates (n)", read-only, each with its type and any error.
 * Desktop mode (card F18), as the desktop's panel: "Instances (n)" is the title row itself, Delete is a small icon in it
 * (and the Delete key), and a mate row shows its name only.
 */
export function AssemblyPanel({ collapsed, locked, outputs, failed = false, selected, edits, mates, relations, onMate, onSelect, onEditStandard, onConnector, onContext, onCollapsedChange }: Props) {
  const [deleting, setDeleting] = useState<InstanceEntry | null>(null)
  // the instances whose mate connectors are listed under them (FS-78); all shut at first, as on the desktop
  const [opened, setOpened] = useState<ReadonlySet<string>>(() => new Set())
  const [menu, setMenu] = useState<{ instance: InstanceEntry; anchor: Anchor } | null>(null)
  const [mateMenu, setMateMenu] = useState<{ mate: MateEntry; anchor: Anchor } | null>(null)
  const [relationMenu, setRelationMenu] = useState<{ relation: RelationEntry; anchor: Anchor } | null>(null)
  const desktop = useMode() === 'desktop'
  if (collapsed) {
    return (
      <div className="panel-rail" data-testid="panel-rail">
        <button type="button" className="icon-button" aria-label="Expand feature panel" onClick={() => onCollapsedChange(false)}>
          <Icon d={paths.expand} />
        </button>
      </div>
    )
  }
  const run = (action: () => void) => {
    setMateMenu(null)
    setRelationMenu(null)
    action()
  }
  const names = new Map(outputs?.instances.map((i) => [i.id, i.name]) ?? [])
  const errors = outputs?.errors ?? {}
  const mateNames = new Map(outputs?.mates.map((m) => [m.id, m.name]) ?? [])
  const canDelete = outputs !== null && selected !== null && !edits.disabled
  const askDelete = () => setDeleting(outputs?.instances.find((i) => i.id === selected) ?? null)
  const standard = onEditStandard !== undefined && canDelete ? outputs?.instances.find((i) => i.id === selected && i.standard !== undefined) : undefined
  const editLabel = standard === undefined ? '' : `Edit Standard part ${standard.name}`
  const deleteLabel = `Delete ${(selected !== null && names.get(selected)) || selected}`
  const relationRow = (r: RelationEntry) => (
    <RelationRow key={r.id} relation={r} names={mateNames} error={errors[r.id]} canEdit={relations !== undefined && !edits.disabled} onEdit={() => relations?.edit(r)} onMenu={(el) => setRelationMenu({ relation: r, anchor: anchorOf(el) })} onContext={(x, y) => onContext?.({ kind: 'relation', relation: r }, x, y)} />
  )
  const carets = outputs?.instances.some((i) => i.connectors.length > 0) ?? false
  const toggle = (id: string) =>
    setOpened((was) => {
      const next = new Set(was)
      if (!next.delete(id)) next.add(id)
      return next
    })
  return (
    <section className="panel" data-testid="assembly-panel" aria-label="Assembly panel" data-selected-instance={selected ?? undefined}>
      <div className="panel-header">
        {desktop ? (
          <div className="panel-title" id="instances-heading">
            Instances{outputs !== null ? ` (${outputs.instances.length})` : ''}
          </div>
        ) : (
          <div className="panel-title">Assembly</div>
        )}
        {desktop && standard !== undefined && (
          <button type="button" className="icon-button instance-edit-icon" aria-label={editLabel} title="Edit Standard part" data-std-edit="" disabled={edits.busy} onClick={() => onEditStandard?.(standard)}>
            <Icon d={paths.sketch} />
          </button>
        )}
        {desktop && canDelete && (
          <button type="button" className="icon-button instance-delete-icon" aria-label={deleteLabel} title="Delete (Del)" disabled={edits.busy} onClick={askDelete}>
            <Icon d={paths.trash} />
          </button>
        )}
        <button type="button" className="icon-button" aria-label="Collapse feature panel" disabled={locked} onClick={() => onCollapsedChange(true)}>
          <Icon d={paths.collapse} />
        </button>
      </div>
      <div className="panel-body" data-testid="panel-body">
        {outputs === null ? (
          <p className="panel-empty">{failed ? 'The Assembly could not be loaded.' : 'Loading the Assembly'}</p>
        ) : (
          <>
            {errors[''] !== undefined && <p className="panel-empty assembly-error">{errors['']}</p>}
            {!desktop && (
              <div className="parts-heading" id="instances-heading">
                Instances ({outputs.instances.length})
              </div>
            )}
            <ul className="parts-list" aria-labelledby="instances-heading" data-testid="instance-list">
              {outputs.instances.map((inst) => {
                const has = inst.connectors.length > 0
                const open = has && opened.has(inst.id)
                return (
                  <Fragment key={inst.id}>
                    <InstanceRow inst={inst} error={errors[inst.id]} selected={inst.id === selected} edits={edits} caret={carets ? <ConnectorCaret inst={inst} open={has ? open : null} onToggle={() => toggle(inst.id)} /> : null} onSelect={() => onSelect(inst)} onMenu={(el) => setMenu({ instance: inst, anchor: anchorOf(el) })} onContext={(x, y) => onContext?.({ kind: 'instance', instance: inst }, x, y)} />
                    {open && inst.connectors.map((c) => <ConnectorRow key={c.id} inst={inst} connector={c} onClick={() => (onConnector ? onConnector(inst, c) : onSelect(inst))} />)}
                  </Fragment>
                )
              })}
            </ul>
            {!desktop && canDelete && (
              <div className="instance-actions">
                {standard !== undefined && (
                  <button type="button" className="instance-edit" data-std-edit="" aria-label={editLabel} disabled={edits.busy} onClick={() => onEditStandard?.(standard)}>
                    <Icon d={paths.sketch} px={size.iconSmall} />
                    Edit
                  </button>
                )}
                <button
                  type="button"
                  className="instance-delete"
                  disabled={edits.busy}
                  aria-label={deleteLabel}
                  onClick={askDelete}
                >
                  <Icon d={paths.trash} px={size.iconSmall} />
                  Delete
                </button>
              </div>
            )}
            <div className="parts-heading" id="mates-heading">
              Mates ({outputs.mates.length})
            </div>
            <ul className="parts-list" aria-labelledby="mates-heading" data-testid="mate-list">
              {outputs.mates.map((m) => (
                <Fragment key={m.id}>
                  <MateRow mate={m} names={names} error={errors[m.id]} canEdit={mates !== undefined && !edits.disabled} onEdit={() => mates?.edit(m)} onPick={onMate && (() => onMate(m))} onMenu={(el) => setMateMenu({ mate: m, anchor: anchorOf(el) })} onContext={(x, y) => onContext?.({ kind: 'mate', mate: m }, x, y)} />
                  {outputs.relations.filter((r) => r.a.mate === m.id).map((r) => relationRow(r))}
                </Fragment>
              ))}
            </ul>
          </>
        )}
      </div>
      {menu && (
        <Popover anchor={menu.anchor} label={`${menu.instance.name} menu`} onClose={() => setMenu(null)}>
          <PopoverItem
            label="Origin connector"
            icon={<Icon d={paths.plus} />}
            disabled={edits.busy}
            onClick={() => {
              const id = menu.instance.id
              setMenu(null)
              void edits.addOriginConnector(id)
            }}
          />
        </Popover>
      )}
      {mateMenu && mates && (
        <Popover anchor={mateMenu.anchor} label={`${mateMenu.mate.name} menu`} onClose={() => setMateMenu(null)}>
          <PopoverItem label="Edit…" icon={<Icon d={paths.sketch} />} disabled={edits.busy} onClick={() => run(() => mates.edit(mateMenu.mate))} />
          <PopoverItem label="Rename…" icon={<Icon d={paths.tab} />} disabled={edits.busy} onClick={() => run(() => mates.rename(mateMenu.mate))} />
          <PopoverItem label={mateMenu.mate.suppressed ? 'Unsuppress' : 'Suppress'} icon={<Icon d={mateMenu.mate.suppressed ? paths.eye : paths.eyeOff} />} disabled={edits.busy} onClick={() => run(() => mates.setSuppressed(mateMenu.mate, !mateMenu.mate.suppressed))} />
          <PopoverItem label="Delete" icon={<Icon d={paths.trash} />} danger disabled={edits.busy} onClick={() => run(() => mates.remove(mateMenu.mate))} />
        </Popover>
      )}
      {relationMenu && relations && (
        <Popover anchor={relationMenu.anchor} label={`${relationMenu.relation.name} menu`} onClose={() => setRelationMenu(null)}>
          <PopoverItem label="Edit…" icon={<Icon d={paths.sketch} />} disabled={edits.busy} onClick={() => run(() => relations.edit(relationMenu.relation))} />
          <PopoverItem label="Rename…" icon={<Icon d={paths.tab} />} disabled={edits.busy} onClick={() => run(() => relations.rename(relationMenu.relation))} />
          <PopoverItem label={relationMenu.relation.suppressed ? 'Unsuppress' : 'Suppress'} icon={<Icon d={relationMenu.relation.suppressed ? paths.eye : paths.eyeOff} />} disabled={edits.busy} onClick={() => run(() => relations.setSuppressed(relationMenu.relation, !relationMenu.relation.suppressed))} />
          <PopoverItem label="Delete" icon={<Icon d={paths.trash} />} danger disabled={edits.busy} onClick={() => run(() => relations.remove(relationMenu.relation))} />
        </Popover>
      )}
      {deleting && (
        <ConfirmDialog
          title={`Delete "${deleting.name}"?`}
          message="The instance and the mates on it are removed from the Assembly. Undo brings them back."
          confirm={{ label: 'Delete', danger: true }}
          onConfirm={() => {
            const id = deleting.id
            setDeleting(null)
            void edits.deleteInstance(id)
          }}
          onCancel={() => setDeleting(null)}
        />
      )}
    </section>
  )
}
