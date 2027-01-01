import type { ComponentProps, ReactNode } from 'react'
import { Icon, paths } from '../shell/icons'
import { size } from '../theme/tokens'
import type { FeatureEntry, StudioModel } from '../wire'
import { featureIcon } from './featureIcons'
import { FeatureList, rowTitle } from './FeatureList'
import { PartsList } from './PartsList'
import type { FeatureEdits } from './useFeatureEdits'
import './features.css'

interface Props {
  collapsed: boolean
  /** Dialog open: the dialog covers the panel, so collapsing it is off. */
  locked: boolean
  /** The current tab's kind ('studio', 'assembly', ...), or null when there is no tab. */
  tabKind: string | null
  /** The current Part Studio's outputs, or null while they load (or for a tab that is not a Part Studio). */
  outputs: StudioModel | null
  /** The load of this Part Studio failed (the shell's banner says why): with no outputs, the body says so, not "Loading". */
  failed?: boolean
  selected: string | null
  /** The part selected in the Parts list (a part id), or null. */
  selectedPart: string | null
  edits: FeatureEdits
  /** Open the feature's dialog; absent while one is open or when no edit can start. */
  onEdit?: (feature: FeatureEntry) => void
  onSelect: (id: string) => void
  /** A feature to bring into view, and what to call once it is (see FeatureList). */
  reveal?: string | null
  onRevealed?: () => void
  onSelectPart: (id: string) => void
  /** Every part id in the selection, and a way to select several (a group row of Repeated parts). */
  selectedParts?: readonly string[]
  onSelectParts?: (ids: readonly string[]) => void
  onCollapsedChange: (collapsed: boolean) => void
  /** Features whose source has a newer Version (see FeatureList). */
  outdated?: ComponentProps<typeof FeatureList>['outdated']
  /** Who has a feature open, by feature id (see FeatureList). */
  claims?: ComponentProps<typeof FeatureList>['claims']
  /** Rows after the last feature (see FeatureList). */
  after?: ReactNode
  /** The Origin rows of the feature list (see FeatureList). */
  origin?: ComponentProps<typeof FeatureList>['origin']
  /** Desktop mode: what a part's context menu asks of the shell (see PartsList). */
  partActions?: { isolate: (id: string) => void; remove: (id: string) => void }
}

/** One icon of the rail. A tap selects it; the actions are in the expanded panel. */
function RailButton({ feature, selected, rolledBack, onSelect }: { feature: FeatureEntry; selected: boolean; rolledBack: boolean; onSelect: () => void }) {
  const state = feature.error !== null ? 'failed' : feature.suppressed ? 'suppressed' : rolledBack ? 'rolled-back' : undefined
  return (
    <button
      type="button"
      className="icon-button rail-feature"
      aria-label={rowTitle(feature)}
      aria-current={selected ? 'true' : undefined}
      data-feature={feature.id}
      data-state={state}
      onClick={onSelect}
    >
      <Icon d={featureIcon(feature.type)} px={size.iconSmall} />
    </button>
  )
}

/** What the body says when there is no feature list to draw. */
function emptyText(tabKind: string | null, outputs: StudioModel | null, failed: boolean): string | null {
  if (tabKind === null) return ''
  if (tabKind !== 'studio') return 'This tab has no feature list.'
  if (outputs === null) return failed ? 'The features could not be loaded.' : 'Loading the features'
  if (!outputs.hasTree) return 'No feature list. This server is older than the client.'
  return null
}

/**
 * The feature panel and its 56 px rail. The body is the open Part Studio's feature list and, under it in the same
 * scrolling body, its Parts list.
 */
export function FeaturePanel({ collapsed, locked, tabKind, outputs, failed = false, selected, selectedPart, edits, onEdit, onSelect, onSelectPart, selectedParts, onSelectParts, onCollapsedChange, origin, claims, outdated, partActions, after, reveal, onRevealed }: Props) {
  const empty = emptyText(tabKind, outputs, failed)
  const list = empty === null ? outputs : null
  if (collapsed) {
    return (
      <div className="panel-rail" data-testid="panel-rail">
        <button type="button" className="icon-button" aria-label="Expand feature panel" onClick={() => onCollapsedChange(false)}>
          <Icon d={paths.expand} />
        </button>
        {list && list.features.length > 0 && <div className="rail-divider" />}
        {list?.features.map((f, i) => (
          <RailButton key={f.id} feature={f} selected={f.id === selected} rolledBack={i >= list.rollback} onSelect={() => onSelect(f.id)} />
        ))}
      </div>
    )
  }
  return (
    <section className="panel" data-testid="feature-panel" aria-label="Feature panel" data-selected-feature={selected ?? undefined} data-selected-part={selectedPart ?? undefined}>
      <div className="panel-header">
        <div className="panel-title">Features</div>
        <button
          type="button"
          className="icon-button"
          aria-label="Collapse feature panel"
          disabled={locked}
          onClick={() => onCollapsedChange(true)}
        >
          <Icon d={paths.collapse} />
        </button>
      </div>
      <div className="panel-body" data-testid="panel-body">
        {list ? <FeatureList outputs={list} selected={selected} edits={edits} onEdit={onEdit} onSelect={onSelect} origin={origin} claims={claims} outdated={outdated} after={after} reveal={reveal} onRevealed={onRevealed} /> : empty && <p className="panel-empty">{empty}</p>}
        <div className="panel-parts-slot" data-testid="parts-slot">
          {list && <PartsList outputs={list} selected={selectedPart} edits={edits} onSelect={onSelectPart} selectedIds={selectedParts} onSelectMany={onSelectParts} partActions={partActions} />}
        </div>
      </div>
    </section>
  )
}
