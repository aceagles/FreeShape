import { useEffect, useRef, useState } from 'react'
import type { NewTabKind, TabInfo } from '../net/connection'
import { isLoading, LOADING_MODEL } from '../net/connection'
import { Icon, paths } from './icons'
import { MenuButton, useContextMenu } from './Menu'
import { tabMenu } from './contextMenus'
import { useMenuPress } from './rightClick'
import { createMenu } from './menus'
import type { Commands, MenuState } from './menus'
import { anchorOf, Popover, PopoverItem } from './Popover'
import type { Anchor } from './Popover'
import type { Person } from '../presence/presence'
import '../presence/presence.css'

interface Props {
  tabs: readonly TabInfo[]
  currentTab: string | null
  /** The Document is open read-only: adding, renaming and deleting are off. */
  readOnly: boolean
  /** Why the Document is read-only, as the tooltip of the disabled add-tab button. */
  readOnlyReason?: string
  onSelect: (id: string) => void
  onAdd: (kind: NewTabKind) => void
  onRename: (tab: TabInfo) => void
  onDelete: (tab: TabInfo) => void
  /**
   * Desktop mode: the strip at the foot of the window (+, the Document name, the tabs, the units). Absent: the tablet's
   * tab switcher in the top bar.
   */
  strip?: { documentName: string; commands: Commands; state: MenuState }
  /** The other people of the Workspace on each tab, by tab id (card I3.6): a dot in their colour marks the tab. Absent: no marks. */
  marks?: ReadonlyMap<string, readonly Person[]>
}

const NOBODY: readonly Person[] = []

type Open = { kind: 'tab'; tab: TabInfo; anchor: Anchor } | { kind: 'add'; anchor: Anchor }

function TabButton({ tab, current, canMenu, icon, here, onSelect, onMenu, onContext }: { tab: TabInfo; current: boolean; here: readonly Person[]; canMenu: boolean; icon: boolean; onSelect: () => void; onMenu: (el: HTMLElement) => void; onContext: (x: number, y: number) => void }) {
  // read-only: no menu, as for the feature and part rows (every item would be off). Tablet: a long press; Desktop: a right click
  const press = useMenuPress(canMenu, onMenu, onContext)
  const loading = isLoading(tab)
  return (
    <button
      type="button"
      className="tab-button"
      aria-current={current ? 'page' : undefined}
      aria-haspopup={canMenu ? 'menu' : undefined}
      data-kind={tab.kind}
      aria-busy={loading || undefined}
      title={loading ? `${tab.name}: ${LOADING_MODEL}` : undefined}
      onClick={onSelect}
      {...press}
    >
      {icon && <Icon d={tab.kind === 'assembly' ? paths.assembly : paths.tab} px={16} sw={1.5} />}
      {tab.name}
      {/* I3.2: quiet, and out of the button's name (aria-busy says it), so a spec finding the tab by name still does */}
      {loading && (
        <span className="tab-loading-note" data-testid="tab-loading" aria-hidden="true">
          {LOADING_MODEL}
        </span>
      )}
      {here.length > 0 && (
        <span className="presence-dots" data-testid="tab-presence" title={`Also here: ${here.map((p) => p.name).join(', ')}`} aria-hidden="true">
          {here.map((p) => (
            <span key={p.person} className="presence-dot" style={{ background: p.colour }} />
          ))}
        </span>
      )}
    </button>
  )
}

/**
 * The tab switcher and the add-tab button of the top bar. A short press switches tab; a press held for 500 ms opens
 * the tab's menu (Rename, Delete); a read-only Document opens no menu. The add-tab button opens a choice between a Part Studio and an Assembly.
 */
export function TabBar({ tabs, currentTab, readOnly, readOnlyReason, onSelect, onAdd, onRename, onDelete, strip, marks }: Props) {
  const [open, setOpen] = useState<Open | null>(null)
  const close = () => setOpen(null)
  const context = useContextMenu()
  const list = useRef<HTMLDivElement>(null)
  // the tablet's tab list scrolls: keep the current tab whole in it (jsdom has no scrollIntoView)
  useEffect(() => {
    const current = list.current?.querySelector<HTMLElement>('[aria-current="page"]')
    current?.scrollIntoView?.({ inline: 'nearest', block: 'nearest' })
  }, [currentTab, tabs.length])
  const tabButtons = tabs.map((t) => (
    <TabButton
      key={t.id}
      tab={t}
      current={t.id === currentTab}
      here={marks?.get(t.id) ?? NOBODY}
      canMenu={!readOnly}
      icon={strip !== undefined}
      onSelect={() => onSelect(t.id)}
      onMenu={(el) => setOpen({ kind: 'tab', tab: t, anchor: anchorOf(el) })}
      onContext={(x, y) => !readOnly && context.open({ x, y, label: `${t.name} menu`, ...tabMenu({ rename: () => onRename(t), close: () => onDelete(t) }) })}
    />
  ))
  return (
    <nav className={strip ? 'tab-strip' : 'top-bar-tabs'} aria-label="Tabs" data-region={strip ? 'tab-strip' : undefined}>
      {strip && (
        <>
          <MenuButton label="Add tab" entries={createMenu} commands={strip.commands} state={strip.state} placement="above" className="strip-plus" ariaLabel="Add tab" title={readOnly && readOnlyReason ? readOnlyReason : 'Create a Part Studio, an Assembly or a Drawing'} disabled={readOnly}>
            <Icon d={paths.plus} px={20} sw={1.6} />
          </MenuButton>
          <div className="strip-document" data-testid="strip-document" title={strip.documentName}>
            {strip.documentName}
          </div>
        </>
      )}
      {context.node}
      {strip ? <div className="strip-tabs">{tabButtons}</div> : <div className="top-bar-tab-list" ref={list}>{tabButtons}</div>}
      {strip && <div className="strip-gap" />}
      {strip && (
        <div className="strip-units" data-testid="strip-units">
          Units: millimetre
        </div>
      )}
      {!strip && (
        <button
          type="button"
          className="icon-button"
          aria-label="Add tab"
          title={readOnly ? readOnlyReason : undefined}
          aria-haspopup="menu"
          disabled={readOnly}
          onClick={(e) => setOpen({ kind: 'add', anchor: anchorOf(e.currentTarget) })}
        >
          <Icon d={paths.plus} />
        </button>
      )}
      {open?.kind === 'tab' && (
        <Popover anchor={open.anchor} label={`${open.tab.name} menu`} onClose={close}>
          <PopoverItem
            label="Rename"
            icon={<Icon d={paths.sketch} />}
            onClick={() => {
              close()
              onRename(open.tab)
            }}
          />
          <PopoverItem
            label="Delete"
            icon={<Icon d={paths.trash} />}
            danger
            onClick={() => {
              close()
              onDelete(open.tab)
            }}
          />
        </Popover>
      )}
      {open?.kind === 'add' && (
        <Popover anchor={open.anchor} label="Add tab" onClose={close}>
          <PopoverItem
            label="Part Studio"
            icon={<Icon d={paths.tab} />}
            onClick={() => {
              close()
              onAdd('studio')
            }}
          />
          <PopoverItem
            label="Assembly"
            icon={<Icon d={paths.assembly} />}
            onClick={() => {
              close()
              onAdd('assembly')
            }}
          />
          <PopoverItem
            label="Variable Studio"
            icon={<Icon d={paths.tab} />}
            onClick={() => {
              close()
              onAdd('variables')
            }}
          />
          <PopoverItem
            label="Drawing"
            icon={<Icon d={paths.tab} />}
            onClick={() => {
              close()
              onAdd('drawing')
            }}
          />
        </Popover>
      )}
    </nav>
  )
}
