import { useCallback, useLayoutEffect, useMemo } from 'react'
import { featureIcon } from '../features/featureIcons'
import { Icon, paths } from '../shell/icons'
import type { FeatureEntry, StudioOutputs } from '../wire'
import type { FieldSpec, SelItem } from './dialogApi'
import type { SelectionFields } from './useSelectionFields'
import './featureField.css'

/**
 * A selection field that wants features (FS-78): the "Features" row of Mirror and of the linear and circular patterns,
 * shown when "What to mirror" is Features. A feature is not in the view, so the view's picks cannot fill the field. The
 * desktop app fills it from a click on a row of the feature list (`_tree_feature_to_dialog` of freeshape/ui/mainwindow.py).
 * Here the active field lists the features itself, since in Tablet mode the dialog covers the feature list, and in Desktop
 * mode a click on a row of the list does the same toggle (`featureListPick`).
 */

export const wantsFeatures = (spec: FieldSpec): boolean => spec.kind === 'sel' && spec.want?.includes('feature') === true

/** A field nothing in the view can fill: its words must not say "Pick in the view". */
export const wantsOnlyFeatures = (spec: FieldSpec): boolean => wantsFeatures(spec) && spec.want?.length === 1

/** A feature as a field's item, as the server holds and answers it: kind "feature", the id as the reference, no Element name. */
export const featureItem = (id: string): SelItem => ({ ok: true, kind: 'feature', ref: id, name: null })

/**
 * The features the field can take, in list order: those that build before the edited feature (before the rollback bar for
 * a new one, which goes in there) and are not suppressed. The server refuses anything else ("Pick features that come
 * before this one (and aren't suppressed)"). It does not say which types change a part, so a sketch or a plane is listed
 * too and the server's message explains such a choice.
 */
export function featureCandidates(model: Pick<StudioOutputs, 'features' | 'rollback'> | null, edited: string | null): FeatureEntry[] {
  if (model === null) return []
  const at = edited === null ? -1 : model.features.findIndex((f) => f.id === edited)
  const end = Math.min(model.rollback, at < 0 ? model.features.length : at)
  return model.features.slice(0, end).filter((f) => !f.suppressed)
}

export const NOT_A_CANDIDATE = 'Choose a feature that comes before this one and is not suppressed.'

const LIST_NOTE = /\s*\(click them in the feature list\)\s*$/

/** The field's label where the feature list is not on screen (Tablet mode): the server's, without its note about the list. */
export const labelWithoutListNote = (label: string): string => label.replace(LIST_NOTE, '')

/** The words of a selection row's hint and of its button, for a field filled from the list under it and not from the view. */
export const FEATURE_WORDS = { pick: 'Choose from the list below', picking: 'Choosing from the list below', tapOn: 'Choosing from the list: tap to stop', tapOff: 'Tap, then choose from the list' } as const

let sink: ((id: string) => boolean) | null = null

/**
 * A feature picked in the feature list (a row click). True when an open dialog's active field wants features: the click
 * was the field's (taken, or refused with a message) and must not select the row.
 */
export const featureListPick = (id: string): boolean => sink !== null && sink(id)

interface Options {
  sel: SelectionFields
  /** The dialog's rows; null until it has opened. */
  specs: readonly FieldSpec[] | null
  /** A model with the committed feature list (what the view draws). */
  model: StudioOutputs | null
  /** The edited feature's id; null for a dialog that creates one. */
  edited: string | null
}

/** The candidates of the open dialog's feature fields, the toggle of one, and the feature list's row clicks while such a field is active. */
export function useFeatureField({ sel, specs, model, edited }: Options): { candidates: FeatureEntry[]; toggle: (key: string, id: string) => void } {
  const features = model?.features ?? null
  const rollback = model?.rollback ?? 0
  const candidates = useMemo(() => featureCandidates(features === null ? null : { features, rollback }, edited), [features, rollback, edited])
  const { toggle: toggleItems, refuse, activeKey } = sel
  const toggle = useCallback((key: string, id: string) => toggleItems(key, [featureItem(id)]), [toggleItems])
  const active = activeKey === null ? null : (specs?.find((s) => s.key === activeKey && s.visible && wantsFeatures(s)) ?? null)
  const key = active === null ? null : activeKey
  useLayoutEffect(() => {
    if (key === null) return
    const mine = (id: string): boolean => {
      // the edited feature's own row: used and ignored, as the desktop does
      if (id === edited) return true
      if (candidates.some((f) => f.id === id)) toggle(key, id)
      else refuse(key, NOT_A_CANDIDATE)
      return true
    }
    sink = mine
    return () => {
      if (sink === mine) sink = null
    }
  }, [key, edited, candidates, toggle, refuse])
  return { candidates, toggle }
}

/** The features to choose from, under the active field: one toggle each, with the type's icon and the feature's name. */
export function FeatureCandidates({ candidates, chosen, onToggle }: { candidates: readonly FeatureEntry[]; chosen: ReadonlySet<string>; onToggle: (id: string) => void }) {
  if (candidates.length === 0) return <p className="dlg-feat-none">No feature comes before this one, so there is nothing to choose.</p>
  return (
    <div className="dlg-feat-list" role="group" aria-label="Features to choose from" data-testid="feature-candidates">
      {candidates.map((f) => {
        const on = chosen.has(f.id)
        return (
          <button key={f.id} type="button" className="dlg-feat" aria-pressed={on} data-feature={f.id} onClick={() => onToggle(f.id)}>
            <Icon d={featureIcon(f.type)} px={18} stroke={on ? 'var(--c-accentDark)' : 'var(--c-inkSoft)'} />
            <span className="dlg-feat-name">{f.name}</span>
            {on && <Icon d={paths.check} px={16} sw={2.2} stroke="var(--c-accentDark)" />}
          </button>
        )
      })}
    </div>
  )
}

/** The ids of the features among a field's items. */
export const chosenFeatures = (items: readonly SelItem[]): Set<string> => new Set(items.flatMap((i) => (i.kind === 'feature' && typeof i.ref === 'string' ? [i.ref] : [])))
