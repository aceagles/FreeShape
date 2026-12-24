import { useEffect, useMemo, useState } from 'react'
import type { SelectionItem } from '../selection/store'
import { fetchMeasure, measurePicks } from './measureApi'
import { MeasureRequester, NO_MEASURE } from './requester'
import type { MeasureFetcher, MeasureView } from './requester'

const ask: MeasureFetcher = (q, signal) => fetchMeasure(q.document, q.tab, q.picks, signal)

/**
 * The measurement of the selection, as the desktop shows it when the selection changes outside a dialog (card F38): asked
 * of the server again when the tab, its revision or the measured items change. `tab` null (no Part Studio or Assembly on
 * screen), `revision` null (its model has not arrived) or `paused` (a dialog, a sketch or a mate owns picking) shows nothing.
 */
export function useMeasure(documentId: string | null, tab: string | null, revision: number | null, items: readonly SelectionItem[], paused: boolean, fetcher: MeasureFetcher = ask): MeasureView {
  const [view, setView] = useState<MeasureView>(NO_MEASURE)
  // one requester for the life of the component; `fetcher` is read once (a test passes its own)
  const [requester] = useState(() => new MeasureRequester(fetcher, setView))
  useEffect(() => () => requester.dispose(), [requester])
  const picks = useMemo(() => JSON.stringify(measurePicks(items)), [items])
  useEffect(() => {
    const list = JSON.parse(picks) as ReturnType<typeof measurePicks>
    requester.ask(documentId === null || tab === null || revision === null || paused || list === null ? null : { document: documentId, tab, revision, picks: list })
  }, [requester, documentId, tab, revision, picks, paused])
  return view
}
