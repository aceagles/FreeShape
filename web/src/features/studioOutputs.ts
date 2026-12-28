import { useCallback, useEffect, useRef, useState } from 'react'
import type { ConnectionStore } from '../net/connection'
import { fetchOutputsBytes } from '../net/api'
import { useConnection, useRefetchOnRevision } from '../net/react'
import { decodeOutputs, isStudio } from '../wire'
import type { StudioOutputs } from '../wire'

/** Fetch and decode a tab's outputs from `/documents/<document>/tabs/<tab>/outputs`. */
export async function fetchStudio(document: string, tab: string, signal?: AbortSignal): Promise<StudioOutputs | null> {
  const out = decodeOutputs(await fetchOutputsBytes(document, tab, signal))
  return isStudio(out) ? out : null
}

/**
 * The load timings the benchmark script (scripts/bench_large.py) reads from the page as `window.__fsLoadTimings`.
 * Times are `performance.now()` values (ms since navigation); the script takes its own `performance.now()` at the tap on
 * the Document and subtracts. `firstPart` is when the first part of the tab on screen was drawn, `lastPart` when the
 * last one was, `parts` how many are drawn so far; `firstPart` and `lastPart` are null until a part is drawn. The values
 * reset when the tab (or Document) on screen changes. A loader that draws parts in steps calls {@link noteDrawn} with the
 * running count at each step; today's loader draws them all at once, so firstPart equals lastPart.
 */
export interface LoadTimings {
  firstPart: number | null
  lastPart: number | null
  parts: number
}

declare global {
  interface Window {
    __fsLoadTimings?: LoadTimings
  }
}

/** Start the timings again, for a tab whose parts are not drawn yet. */
export function resetLoadTimings(): void {
  if (typeof window === 'undefined') return
  window.__fsLoadTimings = { firstPart: null, lastPart: null, parts: 0 }
}

/** Record that `parts` parts are now drawn (the running total, not the number added). */
export function noteDrawn(parts: number): void {
  if (typeof window === 'undefined' || parts <= 0) return
  const now = performance.now()
  const t = window.__fsLoadTimings ?? { firstPart: null, lastPart: null, parts: 0 }
  window.__fsLoadTimings = { firstPart: t.firstPart ?? now, lastPart: now, parts }
}

/** What {@link useStudioOutputs} gives. */
export interface StudioLoad {
  /** The last outputs that loaded, or null before the first. */
  outputs: StudioOutputs | null
  /** Why the newest load for the tab on screen failed (the fetch or the decoding), or null when it did not. */
  error: unknown
  /** Ask for the tab's outputs again. */
  retry: () => void
}

/**
 * The outputs of the Part Studio `tab`, loaded again whenever the tab's revision rises (or `epoch` does: a reconnect
 * or take-over). The viewport and the feature panel both read this one copy. A tab that is not a Part Studio leaves
 * the last outputs in place (see `outputs.tab`: compare it with the tab you mean). A slower, older answer never
 * replaces a newer one.
 *
 * A load that fails is reported in `error`, never dropped: with nothing said, the panel read "Loading the features" for
 * ever over a blank view (FS-78). The next load that succeeds clears it.
 */
export function useStudioOutputs(store: ConnectionStore, tab: string | null): StudioLoad {
  const { document, epoch } = useConnection(store)
  const documentId = document?.id ?? null
  const [outputs, setOutputs] = useState<StudioOutputs | null>(null)
  const [failure, setFailure] = useState<{ document: string; tab: string; error: unknown } | null>(null)
  const latest = useRef(0)
  const load = useCallback(
    (id: string) => {
      if (!documentId) return
      const mine = ++latest.current
      fetchStudio(documentId, id).then(
        (o) => {
          if (mine !== latest.current) return
          setFailure(null)
          if (o) setOutputs(o)
        },
        (error: unknown) => {
          if (mine === latest.current) setFailure({ document: documentId, tab: id, error })
        },
      )
    },
    [documentId],
  )
  useEffect(() => {
    resetLoadTimings()
  }, [tab, documentId])
  useEffect(() => {
    if (outputs && outputs.tab === tab) noteDrawn(outputs.parts.length)
  }, [outputs, tab])
  useEffect(() => {
    if (tab) load(tab)
  }, [tab, load, epoch])
  useRefetchOnRevision(store, tab ?? '', () => tab && load(tab))
  const retry = useCallback(() => {
    if (tab) load(tab)
  }, [tab, load])
  const error = failure !== null && failure.tab === tab && failure.document === documentId ? failure.error : null
  return { outputs, error, retry }
}
