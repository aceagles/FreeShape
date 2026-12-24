import { json, tabPath } from '../net/api'
import type { SelectionItem } from '../selection/store'
import type { Pick } from '../tools/picks'

/** A point in the model's mm. */
export type Point3 = readonly [number, number, number]

/** What the server measured (freeshape/serve.py, "Measure"): the desktop's measure readout as data. */
export interface Measure {
  title: string
  /** Label and value as text, units included, ready to show. */
  rows: readonly (readonly [string, string])[]
  /** The two measured points of a distance, or null when there is none. */
  line: readonly [Point3, Point3] | null
}

export interface MeasureReply {
  document: string
  tab: string
  revision: number
  measure: Measure | null
}

/** The most picks the measure route takes (freeshape/picking.py MAX_PICKS). */
export const MAX_MEASURE_PICKS = 200

/**
 * The selection as picks for the measure route, in selection order, or null when there is nothing the route measures.
 * Faces, edges, parts and sketch regions are measured; anything else (a vertex, a plane, a connector) is left out, as the
 * desktop leaves it out. In an Assembly the pick's `part` is the instance's id. The index counts from 1 on the server.
 * A selection of more measured items than the route takes gives null: a total over part of it would be wrong.
 */
export function measurePicks(items: readonly SelectionItem[]): Pick[] | null {
  const picks: Pick[] = []
  for (const i of items) {
    const part = i.instance ?? i.part
    if (part === null) continue
    if (i.kind === 'part') picks.push({ part, kind: 'part' })
    else if (i.kind === 'face' || i.kind === 'edge' || i.kind === 'region') picks.push({ part, kind: i.kind, index: i.index + 1 })
  }
  return picks.length === 0 || picks.length > MAX_MEASURE_PICKS ? null : picks
}

/** The measurement of `picks` on a Part Studio or Assembly tab. A query: it needs no client id and changes nothing. */
export async function fetchMeasure(doc: string, tab: string, picks: readonly Pick[], signal?: AbortSignal): Promise<Measure | null> {
  const reply = await json<MeasureReply>('POST', `${tabPath(doc, tab)}/measure`, { body: { picks }, signal })
  return reply.measure ?? null
}
