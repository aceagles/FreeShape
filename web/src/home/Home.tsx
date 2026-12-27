import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { ApiError, closeDocument, createDocument, discardAutosave, listDocuments, openDocument, recoverDocument, thumbnailUrl } from '../net/api'
import type { DocumentReply, DocumentRow } from '../net/api'
import type { ConnectionStore } from '../net/connection'
import { Explorer } from '../files/Explorer'
import { useArchiveOpen, useDocumentDownload } from '../files/ArchiveFlow'
import { useConnection } from '../net/react'
import { Icon, paths } from '../shell/icons'
import { initialMode } from '../shell/mode'
import { DebugPopover, LinkStatusButton, useDebugPanel } from '../shell/LinkStatus'
import { ConfirmDialog } from '../shell/Modal'
import { TextPrompt } from '../shell/TextPrompt'
import { tokenVars } from '../shell/vars'
import { PersonChip } from '../app/PersonChip'
import { canShare, roleLabel, useMe } from '../net/me'
import { ShareDialog } from '../share/ShareDialog'
import { AutosaveDialog } from './AutosaveDialog'
import { RowMenu } from './RowMenu'
import { formatModified, recoverMark, rowStatus } from './format'
import '../shell/shell.css'
import './home.css'

type Modal =
  | { kind: 'new' }
  | { kind: 'other'; blocker: { id: string; name: string }; wanted: { id: string; name: string } }
  | { kind: 'message'; title: string; text: string }
  | { kind: 'autosave'; reply: DocumentReply }
  | { kind: 'share'; doc: { id: string; name: string } }

/** Newest first; a Document with no known time last. */
function byModified(a: DocumentRow, b: DocumentRow): number {
  return (b.modified ?? -1) - (a.modified ?? -1) || a.name.localeCompare(b.name)
}

/** The picture of a Document's model, or the plain icon when the server has none or it does not load. */
function DocTile({ row }: { row: DocumentRow }) {
  const [failed, setFailed] = useState(false)
  const src = failed ? null : thumbnailUrl(row)
  return (
    <span className="doc-tile" data-picture={src ? 'true' : undefined}>
      {src ? <img className="doc-picture" src={src} alt="" loading="lazy" decoding="async" draggable={false} onError={() => setFailed(true)} /> : <Icon d={paths.document} />}
    </span>
  )
}

/**
 * The home screen: the Documents the server knows, with when each was changed and who holds it, a New Document
 * action, and opening. `onOpened` gets the server's answer to the open call (read-only and the holder included).
 */
export function Home({
  store,
  version,
  notice,
  openNow,
  onOpened,
  now = Date.now,
}: {
  store: ConnectionStore
  version?: string
  notice?: string | null
  /** A Document to open as soon as the screen is up: the one the file explorer chose inside another Document. */
  openNow?: { id: string; name: string }
  onOpened: (reply: DocumentReply) => void
  now?: () => number
}) {
  const [rows, setRows] = useState<DocumentRow[] | null>(null)
  const [loadError, setLoadError] = useState<string | null>(null)
  const [busy, setBusy] = useState<string | null>(null)
  const [modal, setModal] = useState<Modal | null>(null)
  // the file explorer in browse mode (card I11.7); Desktop mode types its search, as the Document screen does
  const [files, setFiles] = useState(false)
  const [uiMode] = useState(initialMode)
  const debug = useDebugPanel()
  const { client } = useConnection(store)
  // hosted mode only: who is signed in (null in folder mode, where none of the hosted controls shows)
  const me = useMe()

  const load = useCallback(() => {
    listDocuments().then(
      (r) => {
        setRows(r)
        setLoadError(null)
      },
      (e: unknown) => setLoadError(e instanceof Error ? e.message : 'The Documents could not be listed.'),
    )
  }, [])
  useEffect(() => {
    load()
  }, [load])

  const sorted = useMemo(() => (rows ? [...rows].sort(byModified) : null), [rows])

  const open = async (target: { id: string; name: string }) => {
    setBusy(target.id)
    try {
      const reply = await openDocument(target.id)
      // an autosave the server kept: ask, unless another program holds the lock (nothing can be recovered then)
      if (reply.autosave && !reply.read_only) setModal({ kind: 'autosave', reply })
      else onOpened(reply)
    } catch (e) {
      if (e instanceof ApiError && e.status === 409 && e.openDocument) {
        setModal({ kind: 'other', blocker: e.openDocument, wanted: target })
      } else {
        setModal({ kind: 'message', title: `Could not open "${target.name}"`, text: e instanceof Error ? e.message : 'Something went wrong.' })
      }
      load()
    } finally {
      setBusy(null)
    }
  }

  // A Document to open as soon as the screen is up. It can arrive after the screen is: the server's "closed" message of the Document
  // being left may take the app home before the close call's own answer brings `openNow`, so it is taken whenever it changes.
  const taken = useRef<typeof openNow>(undefined)
  useEffect(() => {
    if (openNow === undefined || taken.current === openNow) return
    taken.current = openNow
    void open(openNow)
  })

  // Download (.fsdoc) of a row, and Open file… (card I11.10): the new Document opens like a row tapped
  const download = useDocumentDownload(client)
  const openFile = useArchiveOpen((made) => {
    load()
    void open(made)
  })

  /** Recover or discard the autosave of the Document the dialog is about, then go in (or say why not). */
  const answerAutosave = async (reply: DocumentReply, what: 'recover' | 'discard') => {
    const id = reply.document.id
    setModal(null)
    setBusy(id)
    try {
      if (what === 'recover') onOpened({ ...reply, tabs: (await recoverDocument(id)).tabs, autosave: null })
      else {
        await discardAutosave(id)
        onOpened({ ...reply, autosave: null })
      }
    } catch (e) {
      const text = e instanceof Error ? e.message : 'Something went wrong.'
      setModal({ kind: 'message', title: what === 'recover' ? `Could not recover "${reply.document.name}"` : `Could not discard the changes to "${reply.document.name}"`, text })
      load()
    } finally {
      setBusy(null)
    }
  }

  const create = async (name: string): Promise<string | void> => {
    let made: { id: string; name: string }
    try {
      made = await createDocument(name)
    } catch (e) {
      return e instanceof Error ? e.message : 'The Document could not be created.'
    }
    setModal(null)
    await open(made)
  }

  const closeOtherAndOpen = async (blocker: { id: string; name: string }, wanted: { id: string; name: string }) => {
    setModal(null)
    try {
      await closeDocument(blocker.id, client)
    } catch (e) {
      setModal({ kind: 'message', title: `Could not close "${blocker.name}"`, text: e instanceof Error ? e.message : 'Something went wrong.' })
      return
    }
    await open(wanted)
  }

  return (
    <div className="shell home" style={tokenVars()} data-testid="home">
      <header className="top-bar" data-region="top-bar">
        <div className="top-bar-name home-title">Documents</div>
        <div className="top-bar-gap" />
        <button type="button" className="icon-button" aria-label="Files" title="Files: browse the file roots" aria-pressed={files} onClick={() => setFiles((f) => !f)}>
          <Icon d={paths.folder} />
        </button>
        {openFile.supported === true && (
          <button type="button" className="header-button" title="Add a Document from a .fsdoc file on this device" disabled={busy !== null || openFile.busy} onClick={openFile.pick}>
            <Icon d={paths.export} />
            <span>Open file…</span>
          </button>
        )}
        <button type="button" className="icon-button" aria-label="Refresh the list" onClick={load}>
          <Icon d={paths.refresh} />
        </button>
        <button type="button" className="primary-button" onClick={() => setModal({ kind: 'new' })}>
          <Icon d={paths.plus} />
          <span>New Document</span>
        </button>
        <PersonChip />
        <LinkStatusButton store={store} open={debug.open} onToggle={debug.toggle} />
      </header>
      <main className="home-body" data-region="home">
        <div className="home-column">
          {notice && (
            <p className="home-notice" role="status" data-testid="home-notice">
              {notice}
            </p>
          )}
          {loadError && (
            <div className="home-empty" role="alert">
              <p>The Documents could not be listed: {loadError}</p>
              <button type="button" className="modal-button" onClick={load}>
                Try again
              </button>
            </div>
          )}
          {sorted && sorted.length === 0 && (
            <div className="home-empty" data-testid="home-empty">
              <p>There are no Documents yet.</p>
              <p className="home-hint">Tap New Document to make one.</p>
            </div>
          )}
          {sorted && sorted.length > 0 && (
            <ul className="doc-list" aria-label="Documents">
              {sorted.map((row) => {
                const status = rowStatus(row)
                const recover = recoverMark(row)
                return (
                  <li key={row.id} className="doc-item">
                    <button type="button" className="doc-row" disabled={row.missing || busy !== null} aria-busy={busy === row.id} onClick={() => void open(row)}>
                      <DocTile key={row.thumbnail ?? 'none'} row={row} />
                      <span className="doc-text">
                        <span className="doc-name" id={`doc-name-${row.id}`}>
                          {row.name}
                        </span>
                        <span className="doc-meta">
                          {busy === row.id ? 'Opening' : formatModified(row.modified, now())}
                          {status?.readOnly && busy !== row.id ? ', opens read-only here' : ''}
                        </span>
                      </span>
                      {me !== null && row.owner && (
                        <span className="doc-owner" data-testid="doc-owner" title={row.owner.email}>
                          {row.owner.name || row.owner.email}
                        </span>
                      )}
                      {(status || recover || (me !== null && row.role)) && (
                        <span className="doc-badges">
                          {me !== null && row.role && (
                            <span className="doc-badge" data-tone="role" data-testid="doc-role">
                              {roleLabel(row.role)}
                            </span>
                          )}
                          {recover && (
                            <span className="doc-badge" data-tone="recover" data-testid="recover-mark">
                              {recover}
                            </span>
                          )}
                          {status && (
                            <span className="doc-badge" data-tone={status.tone}>
                              {status.label}
                            </span>
                          )}
                        </span>
                      )}
                    </button>
                    {!row.missing && <RowMenu name={row.name} nameId={`doc-name-${row.id}`} disabled={busy !== null || download.busy} onDownload={() => download.start(row, status?.readOnly === true)} onShare={me !== null && canShare(row.role) ? () => setModal({ kind: 'share', doc: row }) : undefined} />}
                  </li>
                )
              })}
            </ul>
          )}
        </div>
      </main>
      {files && (
        <div className="home-explorer" data-testid="home-explorer">
          <Explorer mode="browse" placement="page" uiMode={uiMode} target={null} onOpenDocument={open} onImported={() => {}} onClose={() => setFiles(false)} now={now} />
        </div>
      )}
      {download.element}
      {openFile.element}
      {debug.open && <DebugPopover store={store} version={version} />}
      {modal?.kind === 'new' && (
        <TextPrompt title="New Document" label="Name" confirmLabel="Create" onSubmit={create} onCancel={() => setModal(null)} />
      )}
      {modal?.kind === 'autosave' && modal.reply.autosave && (
        <AutosaveDialog
          name={modal.reply.document.name}
          offer={modal.reply.autosave}
          now={now()}
          onRecover={() => void answerAutosave(modal.reply, 'recover')}
          onDiscard={() => void answerAutosave(modal.reply, 'discard')}
          onLater={() => {
            setModal(null)
            onOpened(modal.reply)
          }}
        />
      )}
      {modal?.kind === 'share' && <ShareDialog document={modal.doc} onClose={() => setModal(null)} />}
      {modal?.kind === 'other' && (
        <ConfirmDialog
          title="Another Document is open"
          message={`"${modal.blocker.name}" is still open on the server, and only one Document can be open at a time. Close it to open "${modal.wanted.name}". Changes in "${modal.blocker.name}" that are not saved are kept as an autosave you can recover when you open it again.`}
          confirm={{ label: `Close "${modal.blocker.name}"`, danger: true }}
          onConfirm={() => void closeOtherAndOpen(modal.blocker, modal.wanted)}
          onCancel={() => setModal(null)}
        />
      )}
      {modal?.kind === 'message' && (
        <ConfirmDialog title={modal.title} message={modal.text} confirm={{ label: 'OK' }} cancelLabel={null} onConfirm={() => setModal(null)} onCancel={() => setModal(null)} />
      )}
    </div>
  )
}
