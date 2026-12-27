import { useEffect, useMemo, useSyncExternalStore } from 'react'
import type { ConnectionStore } from '../net/connection'
import { useMe } from '../net/me'
import type { LookItem } from '../viewport/looks'
import { othersOf, picksOf } from './presence'
import type { Person } from './presence'

const NONE: readonly Person[] = []

/** Everyone in the Workspace the server last listed, oneself included. Empty in folder mode (no presence message ever comes). */
export function usePeople(store: ConnectionStore): readonly Person[] {
  return useSyncExternalStore(store.onPresence, () => store.people(), () => NONE)
}

/** The people of the Workspace other than oneself; empty in folder mode. */
export function useOthers(store: ConnectionStore): Person[] {
  const people = usePeople(store)
  const me = useMe()
  return useMemo(() => (me === null ? [] : othersOf(people, me.id)), [people, me])
}

/**
 * Tell the server which tab one has open and what is selected in it: on every change of either, and again when the
 * socket is greeted anew (a reconnect). Does nothing in folder mode (`me` is null there).
 */
export function usePresenceSender(store: ConnectionStore, tab: string | null, items: readonly LookItem[]): void {
  const me = useMe()
  const body = useMemo(() => JSON.stringify(picksOf(items)), [items])
  useEffect(() => {
    if (me === null) return
    const send = () => store.sendPresence(tab, JSON.parse(body) as ReturnType<typeof picksOf>)
    send()
    return store.onHello(send)
  }, [store, me, tab, body])
}
