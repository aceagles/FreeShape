import { useCallback, useEffect, useRef, useState } from 'react'
import type { ConnectionStore } from '../net/connection'
import { fetchOutputsBytes } from '../net/api'
import { useConnection, useRefetchOnRevision } from '../net/react'
import { decodeOutputs, isVariables } from '../wire'
import type { VariablesOutputs } from '../wire'

/** The outputs of the Variable Studio `tab`, loaded again whenever its revision rises; null for any other tab kind or before the first load. */
export function useVariablesOutputs(store: ConnectionStore, tab: string | null, enabled: boolean): VariablesOutputs | null {
  const { document, epoch } = useConnection(store)
  const documentId = document?.id ?? null
  const [outputs, setOutputs] = useState<VariablesOutputs | null>(null)
  const latest = useRef(0)
  const load = useCallback(
    (id: string) => {
      if (!documentId || !enabled) return
      const mine = ++latest.current
      fetchOutputsBytes(documentId, id).then(
        (bytes) => {
          const out = decodeOutputs(bytes)
          if (mine === latest.current && isVariables(out)) setOutputs(out)
        },
        () => undefined,
      )
    },
    [documentId, enabled],
  )
  useEffect(() => {
    if (tab) load(tab)
  }, [tab, load, epoch])
  useRefetchOnRevision(store, tab ?? '', () => tab && load(tab))
  return outputs !== null && outputs.tab === tab && enabled ? outputs : null
}
