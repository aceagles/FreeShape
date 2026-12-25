import { json, seg, tabPath } from '../net/api'
import { placeFrame } from '../viewport/connectors'
import type { AssemblyOutputs } from '../wire'

/**
 * The relation dialog's side of the server (card I2.5): the routes of freeshape/serve.py "Relation dialogs" (I2.4) and the
 * edits of an Assembly's relations. A reply is a preview: nothing changes in the Assembly until Accept. Nothing here holds
 * state or draws.
 */

/** One freedom of a mate, as the dialog offers it for a side. */
export interface RelationFreedom {
  dof: string
  label: string
  unit: string
}

/** A mate a side can take. */
export interface OfferedMate {
  mate: string
  name: string
  type: string
}

/** The view of a relation dialog: what every reply of the session carries. */
export interface RelationView {
  relation: string
  new: boolean
  type: string
  name: string
  ratio: number
  /** "turns/turn", "mm/mm" or "mm/rev". */
  ratio_unit: string
  reverse: boolean
  /** A screw: one mate field (`mate_a`) fills both sides. */
  same_mate: boolean
  mate_a: string | null
  mate_b: string | null
  dof_a: string | null
  dof_b: string | null
  freedoms: { a: RelationFreedom[]; b: RelationFreedom[] }
  offered: { a: OfferedMate[]; b: OfferedMate[] }
  /** Every instance's 4 x 4 placement as previewed. */
  placements: Record<string, number[][]>
  /** Why the relation cannot be stored yet, or the solver's message for it; null for none. */
  error: string | null
  dof: number
}

export interface RelationOpened extends RelationView {
  dialog: string
  document: string
  tab: string
  revision: number
}

/** What an update may set (serve.py "Relation dialogs", update). */
export interface RelationUpdate {
  type?: string
  name?: string
  mate_a?: string | null
  mate_b?: string | null
  dof_a?: string
  dof_b?: string
  ratio?: number
  reverse?: boolean
}

export type RelationSide = 'a' | 'b'

const base = (doc: string, tab: string) => `${tabPath(doc, tab)}/relations/dialog`
const at = (doc: string, tab: string, dialog: string, verb: string) => `${base(doc, tab)}/${seg(dialog)}/${verb}`
const as = (client: string) => ({ 'X-Client-Id': client })

/** Open a dialog for a new relation of `type`, or for the stored relation `relation`. */
export const openRelationDialog = (doc: string, tab: string, client: string, what: { type: string } | { relation: string }) =>
  json<RelationOpened>('POST', base(doc, tab), { body: what, headers: as(client) })
export const updateRelationDialog = (doc: string, tab: string, dialog: string, client: string, changes: RelationUpdate) =>
  json<RelationOpened>('POST', at(doc, tab, dialog, 'update'), { body: changes, headers: as(client) })
export const acceptRelationDialog = (doc: string, tab: string, dialog: string, client: string) =>
  json<{ rebuilt: string[]; revision: number | null; relation: string }>('POST', at(doc, tab, dialog, 'accept'), { body: {}, headers: as(client) })
export const cancelRelationDialog = (doc: string, tab: string, dialog: string, client: string) =>
  json<{ cancelled: boolean }>('POST', at(doc, tab, dialog, 'cancel'), { body: {}, headers: as(client) })

/** Rename a stored relation: a dialog on it, the new name, Accept (the server has no rename edit for a relation). */
export async function renameRelation(doc: string, tab: string, client: string, relation: string, name: string): Promise<void> {
  const opened = await openRelationDialog(doc, tab, client, { relation })
  try {
    await updateRelationDialog(doc, tab, opened.dialog, client, { name })
    await acceptRelationDialog(doc, tab, opened.dialog, client)
  } catch (e) {
    await cancelRelationDialog(doc, tab, opened.dialog, client).catch(() => {})
    throw e
  }
}

/** The two Assembly edits of the list: suppress or unsuppress, and delete. */
export const suppressRelationEdit = (relation: string, value: boolean) => ({ op: 'set_relation_suppressed', relation, value })
export const deleteRelationEdit = (relation: string) => ({ op: 'delete_relation', relation })

/** The server's words when no mate has a freedom to relate. */
export const NEED_A_MATE = 'Add a mate before adding a relation'
/** What a relation dialog says while a side is empty (the server's words, for a refused Accept before it was asked). */
export const NEED_BOTH_MATES = 'Pick a mate for each side first.'
export const NEED_ONE_MATE = 'Pick a cylindrical mate first.'

/** The Assembly as the relation dialog previews it: each instance where the session put it, its connectors with it. */
export function relationOutputs(outputs: AssemblyOutputs, view: RelationView): AssemblyOutputs {
  const instances = outputs.instances.map((i) => {
    const T = view.placements[i.id]
    return T === undefined ? i : { ...i, T, connectors: i.connectors.map((c) => ({ ...c, world: placeFrame(c.frame, T) })) }
  })
  return { ...outputs, instances, dof: view.dof }
}

/** The mates of `view`'s side that belong to `instance` (a mate's `a` or `b` end is an instance id). */
export function matesOn(view: RelationView, side: RelationSide, instance: string, mates: AssemblyOutputs['mates']): OfferedMate[] {
  const on = new Set(mates.filter((m) => m.a === instance || m.b === instance).map((m) => m.id))
  return view.offered[side].filter((m) => on.has(m.mate))
}
