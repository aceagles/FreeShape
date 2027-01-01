import { useCallback, useEffect, useState } from 'react'
import { fetchHealth } from './health'
import { installSurfaceGuards, installZoomGuards } from './input/surface'
import { installDropGuard } from './viewport/fileDrop'
import { Home } from './home/Home'
import type { BuildCheck } from './net/buildCheck'
import { ApiError, listDocuments, openDocument } from './net/api'
import type { DocumentReply } from './net/api'
import type { ConnectionStore } from './net/connection'
import { useConnection } from './net/react'
import { setWorkspace, useBaseWorkspace } from './net/workspace'
import { readAddress, validAddress, writeAddress } from './versions/workspacesApi'
import { Shell } from './shell/Shell'
import { UpdateBanner } from './shell/UpdateBanner'
import { fetchMe, MeContext } from './net/me'
import type { Me, Role } from './net/me'

type Screen = { kind: 'starting' } | { kind: 'home'; notice?: string; open?: { id: string; name: string } } | { kind: 'document'; id: string; name: string; role?: Role }

/**
 * The client: the home screen (src/home) and, inside a Document, the app shell (src/shell), over the live connection.
 *
 * It starts straight in a Document when the server has exactly one that is already open, or just one Document at
 * all and it is open: that is a server started on one Document folder, and the home screen would be a pointless
 * extra tap there. It does the same after a reload when the Documents root has one Document open. In every other
 * case it starts on the home screen. The server version from /health shows in the debug panel.
 *
 * A URL with `?doc=<id>&w=<workspace>` goes straight there instead. Hosted, or once a URL has named a Document, the
 * URL follows what is open.
 *
 * With `build` (main.tsx), a row above either screen offers a reload once the server serves a newer client (UpdateBanner).
 */
export function App({ store, build }: { store: ConnectionStore; build?: BuildCheck }) {
  const [version, setVersion] = useState<string | undefined>()
  const [screen, setScreen] = useState<Screen>({ kind: 'starting' })
  // who is signed in: null in folder mode (GET /me answers 404), and until the answer comes
  const [me, setMe] = useState<Me | null>(null)
  const { ended } = useConnection(store)

  useEffect(() => installSurfaceGuards(), [])
  useEffect(() => installZoomGuards(), [])
  useEffect(() => installDropGuard(), [])

  useEffect(() => {
    const ctl = new AbortController()
    fetchMe(ctl.signal).then((m) => !ctl.signal.aborted && setMe(m))
    return () => ctl.abort()
  }, [])

  useEffect(() => {
    let live = true
    fetchHealth().then(
      (h) => live && setVersion(h.version),
      () => {},
    )
    return () => {
      live = false
    }
  }, [])

  const enter = useCallback(
    (reply: DocumentReply) => {
      store.watch(reply.document.id, reply)
      setScreen({ kind: 'document', id: reply.document.id, name: reply.document.name, role: reply.role ?? undefined })
    },
    [store],
  )

  const openId = screen.kind === 'document' ? screen.id : null
  const workspace = useBaseWorkspace(openId ?? '')
  useEffect(() => {
    if (screen.kind === 'starting' || (me === null && readAddress(window.location.search) === null)) return
    writeAddress(openId, workspace)
  }, [screen.kind, me, openId, workspace])

  useEffect(() => {
    let live = true
    const address = readAddress(window.location.search)
    if (address !== null) {
      const gone = 'There is no such Document or Workspace. It may have been renamed or deleted, or you may not have access to it.'
      // the effect above then takes the Document out of the URL
      const home = (notice: string) => setScreen({ kind: 'home', notice })
      if (!validAddress(address)) {
        home(gone)
        return
      }
      openDocument(address.doc, address.workspace).then(
        (reply) => {
          if (!live) return
          setWorkspace(reply.document.id, address.workspace)
          // folder mode: an autosave is asked about on the home screen, as for a Document tapped there
          if (reply.autosave && !reply.read_only) setScreen({ kind: 'home', open: reply.document })
          else enter(reply)
        },
        (e: unknown) => {
          if (live) home(e instanceof ApiError && e.status === 404 ? gone : `Could not open the Document. ${e instanceof Error ? e.message : ''}`)
        },
      )
      return () => {
        live = false
      }
    }
    listDocuments()
      .then(async (rows) => {
        const open = rows.filter((r) => r.open && !r.missing)
        const resume = rows.length === 1 ? open[0] : open.length === 1 ? open[0] : undefined
        if (!resume) return false
        const reply = await openDocument(resume.id)
        if (live) enter(reply)
        return true
      })
      .then(
        (entered) => live && !entered && setScreen({ kind: 'home' }),
        () => live && setScreen({ kind: 'home' }),
      )
    return () => {
      live = false
    }
  }, [enter])

  useEffect(() => {
    if (ended && screen.kind === 'document') {
      store.unwatch()
      const notice =
        ended === 'idle'
          ? `"${screen.name}" was closed because nobody was connected to it for a while. Changes that were not saved are kept. Open it again to carry on or recover them.`
          : `"${screen.name}" ${ended === 'closed' ? 'was closed on the server' : 'is no longer open on the server'}. Open it again to carry on.`
      // eslint-disable-next-line react-hooks/set-state-in-effect
      setScreen({ kind: 'home', notice })
    }
  }, [ended, screen, store])

  const leave = useCallback(
    (next?: { id: string; name: string }) => {
      store.unwatch()
      setScreen({ kind: 'home', open: next })
    },
    [store],
  )

  // the banner keeps the first slot whether it shows or not, so its coming and going never remounts the screen under it
  const banner = build && <UpdateBanner build={build} />
  const body =
    screen.kind === 'document' ? (
      <Shell store={store} documentId={screen.id} version={version} role={screen.role} onLeave={leave} />
    ) : screen.kind === 'home' ? (
      <Home store={store} version={version} notice={screen.notice} openNow={screen.open} onOpened={enter} />
    ) : (
      <div className="app-starting" data-testid="starting" />
    )
  return (
    <MeContext.Provider value={me}>
      {banner}
      {body}
    </MeContext.Provider>
  )
}
