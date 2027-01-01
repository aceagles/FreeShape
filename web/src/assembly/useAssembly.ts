import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { fetchDisplay, PartsFeed, resetLoadTimings } from '../features/studioOutputs'
import type { PartsLoad } from '../features/studioOutputs'
import type { ConnectionStore } from '../net/connection'
import { useConnection, useRefetchOnRevision } from '../net/react'
import { explainError, explainLoadError } from '../shell/errors'
import { placeMesh, placementOf } from '../viewport/placedParts'
import type { AssemblyDisplay, AssemblyOutputs, DisplayPart, Part, PartMesh } from '../wire'
import type { DragSender, PointGoal, SolvedListener, TypedAmount } from './gizmo'

/** How long meshes that arrive close together wait to be drawn in one scene build (a scene is built whole, so a build per mesh would be quadratic). */
const MESH_BATCH_MS = 50

/**
 * The Assembly's outputs as the scene builder reads them, from its display manifest and the meshes held so far (card I2.5):
 * each part carries the mesh of its key placed by its `loc` (the part's own frame; the instance's `T` is applied by the
 * scene, so a point is placed by loc, then T), or null while the mesh has not arrived, and an instance whose part has no mesh
 * yet draws nothing. `placed` keeps the placed mesh of a key between calls, so a mesh arriving does not place the others again.
 *
 * `previous` is the outputs built last for this tab: an instance whose part has no mesh yet keeps drawing the part it
 * had there (the same id, a part that had a mesh) until its new mesh arrives, as the Part Studio view does (card I2.5).
 */
export function assemblyWithMeshes(
  display: AssemblyDisplay,
  get: (key: string) => PartMesh | undefined,
  placed: Map<string, { source: PartMesh; mesh: PartMesh }> = new Map(),
  previous: AssemblyOutputs | null = null,
): AssemblyOutputs {
  const parts: Record<string, Part> = {}
  for (const [hash, d] of Object.entries(display.parts)) parts[hash] = partWithMesh(d, get, placed)
  if (previous === null) return { ...display, parts }
  const before = new Map(previous.instances.map((i) => [i.id, i]))
  let changed = false
  const instances = display.instances.map((inst) => {
    if (inst.part === null || parts[inst.part]?.mesh) return inst
    const was = before.get(inst.id)
    const old = was?.part == null ? undefined : previous.parts[was.part]
    if (was?.part == null || !old?.mesh) return inst
    parts[was.part] ??= old
    changed = true
    return { ...inst, part: was.part }
  })
  return { ...display, parts, instances: changed ? instances : display.instances }
}

function partWithMesh(d: DisplayPart, get: (key: string) => PartMesh | undefined, placed: Map<string, { source: PartMesh; mesh: PartMesh }>): Part {
  const source = get(d.mesh)
  let mesh: PartMesh | null = null
  if (source !== undefined) {
    const id = `${d.mesh}|${d.loc === null ? '' : d.loc.join(',')}`
    let hit = placed.get(id)
    if (hit === undefined || hit.source !== source) {
      hit = { source, mesh: d.loc === null ? source : placeMesh(source, placementOf(d)) }
      placed.set(id, hit)
    }
    mesh = hit.mesh
  }
  return { id: d.id, name: d.name, color: d.color, hidden: d.hidden, hash: d.hash, names: d.names, mesh, faceColors: d.faceColors }
}

/** Build the outputs with the ones built last for the same `key` (tab and Document), and keep the new ones in `last`. */
function buildAndRemember(last: { key: string | null; outputs: AssemblyOutputs | null }, key: string, build: (previous: AssemblyOutputs | null) => AssemblyOutputs): AssemblyOutputs {
  const built = build(last.key === key ? last.outputs : null)
  last.key = key
  last.outputs = built
  return built
}

export interface AssemblyEdits {
  /** An edit is on its way to the server. Edits are sent one at a time. */
  busy: boolean
  /** No edit can be made: the Document is read-only here. */
  disabled: boolean
  /** The eye of an instance (set_hidden). */
  setHidden(instance: string, hidden: boolean): void
  /** The fixed toggle of an instance (set_fixed). */
  setFixed(instance: string, fixed: boolean): void
  /** Undo and redo of the Assembly (the engine's undo and redo ops; the outputs do not say whether there is a step to take). */
  undo(): void
  redo(): void
  /** Insert a part of a Part Studio tab of this Document, or (`part` null) all its parts as they sit there: one undo step; resolves false when it failed (the refusal is shown). */
  insert(tab: string, part: string | null, config?: string): Promise<boolean>
  /** The fixed toggle of several instances: one set_fixed each, one after the other; stops at the first that fails. */
  setFixedAll(instances: readonly string[], fixed: boolean): Promise<void>
  /** A mate connector at an instance's part origin (add_origin_connector, card I10.4): one undo step, nothing new when it has one; resolves false when it failed. */
  addOriginConnector(instance: string): Promise<boolean>
  /** Delete one instance and the mates on it (delete_instances); resolves false when it failed. */
  deleteInstance(instance: string): Promise<boolean>
  /** Rename an instance or a mate (rename); resolves with a message in plain words when the server refused (the rename dialog shows it). */
  rename(id: string, name: string): Promise<string | void>
  /** A drag by a Drag handle: move_begin, move_to (the latest only while one is in flight) and move_end. */
  drag: DragSender
}

export interface AssemblyState {
  /**
   * The outputs of the Assembly tab on screen, or null while its manifest loads (or when the tab is not an Assembly). A part
   * whose mesh has not arrived has `mesh` null: its instances draw when it does (the object changes as meshes arrive).
   */
  outputs: AssemblyOutputs | null
  /** Why the newest load of the Assembly on screen failed, in plain words, or null when it did not. */
  loadError: string | null
  /** Ask for the Assembly's outputs again. */
  retry: () => void
  /** The parts' meshes as they arrive, and how many have (one object for the life of the hook): the count line reads it. */
  meshes: PartsFeed
  edits: AssemblyEdits
}

interface Options {
  store: ConnectionStore
  /** The tab on screen, and its kind; the Assembly state is empty unless the kind is 'assembly'. */
  tab: string | null
  tabKind: string | null
  readOnly: boolean
  /** The Document's name, for the words of a refusal. */
  documentName: string
  /** A refusal to show the person. */
  onError: (title: string, message: string) => void
  /** Stand-ins for the server, for tests. */
  load?: PartsLoad
}

/**
 * Loads one tab's outputs at a time (F17). `reset` starts afresh (another Document, tab or a reconnect: any answer for what
 * was asked before is dropped); `load` asks again after a revision rose. While a fetch is in flight a further `load` only
 * marks that one more is due, so a stream of revisions never cancels the answer on its way, and an answer older than the
 * outputs on screen is dropped. A fetch that fails (or an answer that cannot be decoded) is handed to `failed`, and the next
 * answer for the same question, or a reset, hands it null: a failure is said, never dropped (FS-78).
 */
export class AssemblyLoader<T extends { tab: string; revision: number } = AssemblyOutputs> {
  private gen = 0
  private busy = -1
  private again = false
  private shown: number | null = null
  private want: { doc: string; tab: string } | null = null

  constructor(
    private readonly fetch: (document: string, tab: string) => Promise<T | null>,
    private readonly show: (outputs: T) => void,
    private readonly failed: (error: { error: unknown } | null) => void = () => {},
  ) {}

  reset(doc: string, tab: string): void {
    this.gen++
    this.failed(null)
    this.shown = null
    this.again = false
    this.want = { doc, tab }
    this.run()
  }

  load(doc: string, tab: string): void {
    if (!this.want || this.want.doc !== doc || this.want.tab !== tab) return this.reset(doc, tab)
    if (this.busy === this.gen) {
      this.again = true
      return
    }
    this.run()
  }

  private run(): void {
    const want = this.want
    if (!want) return
    const gen = this.gen
    this.busy = gen
    this.fetch(want.doc, want.tab)
      .then(
        (o) => {
          if (gen !== this.gen) return
          this.failed(null)
          if (!o || o.tab !== want.tab) return
          if (this.shown !== null && o.revision < this.shown) return
          this.shown = o.revision
          this.show(o)
        },
        (error: unknown) => {
          if (gen === this.gen) this.failed({ error })
        },
      )
      .finally(() => {
        if (gen !== this.gen) return
        this.busy = -1
        if (this.again) {
          this.again = false
          this.run()
        }
      })
  }
}

/**
 * Sends a drag as move_begin carrying its first transform (nothing is sent for a press that never moves), then move_to
 * for the newest transform only (a sample that arrives while one is in flight replaces the one waiting, which loses
 * nothing: move_to is absolute against the placements move_begin remembered), and move_end once the last move has been
 * answered; move_end's reply carries where the drag ended. A refusal is shown once and ends the stream of moves. Each move's reply carries the placements its solve
 * changed (F17), handed to the listener with the motion it answered.
 *
 * Each drag keeps its own state, and its edits go out after the drag before it has sent its move_end (FS-78): a handle
 * pressed again before the last drag was answered used to lose that drag's last move and then be switched off by its end,
 * so the new drag sent nothing.
 */
export function makeDragSender(
  post: (edit: Record<string, unknown>) => Promise<unknown>,
  onError: (e: unknown) => void,
  disabled: boolean,
): DragSender {
  interface Drag {
    instance: string
    pending: { T: number[][]; amount?: TypedAmount; point?: PointGoal } | null
    /** How much of the last move's typed amount the server said was done. */
    travel: number | null
    /** The motion of the last move sent, for the placements move_end's reply brings. */
    sent: number[][] | null
    ok: boolean
    pumping: Promise<void> | null
    /** move_begin is answered: the server has this drag open. */
    begun: boolean
    /** The end of the drag before, still being answered when this one was pressed: its move_begin waits for it. */
    after: Promise<void> | null
  }
  let current: Drag | null = null
  let ending: Promise<void> | null = null
  let listener: SolvedListener | null = null
  const solved = (d: Drag, reply: unknown, T: number[][]): void => {
    const r = reply as { placements?: unknown; revision?: unknown } | null
    const revision = typeof r?.revision === 'number' ? r.revision : null
    const placements = r?.placements
    if (placements && typeof placements === 'object') listener?.(placements as Record<string, number[][]>, T, d === current, revision)
    // (a move_end that moved nothing still says how new the drag's last answer is)
    else if (revision !== null) listener?.(null, T, d === current, revision)
  }
  const fail = (d: Drag, e: unknown): void => {
    if (d.ok) onError(e)
    d.ok = false
  }
  const pump = (d: Drag): Promise<void> => {
    d.pumping ??= (async () => {
      try {
        if (d.after) await d.after
        while (d.pending && d.ok) {
          const { T, amount, point } = d.pending
          d.pending = null
          // a typed value goes as the amount it is (a matrix cannot say which way round, or how many turns); a body drag
          // sends the grabbed point's goal; a handle its motion
          const goal = point ? { point } : !amount ? { T } : amount.kind === 'move' ? { slide: { axis: amount.axis, distance: amount.value } } : { turn: { axis: amount.axis, origin: amount.origin, angle: amount.value } }
          // the first position goes with move_begin (FS-78): one round trip, not two, before the first solved step
          const first = !d.begun
          d.sent = T
          d.travel = null
          await post(first ? { op: 'move_begin', instance: d.instance, ...goal } : { op: 'move_to', ...goal }).then(
            (r) => {
              if (first) d.begun = true
              const travel = (r as { travel?: unknown } | null)?.travel
              if (typeof travel === 'number') d.travel = travel
              solved(d, r, T)
            },
            (e) => fail(d, e),
          )
        }
      } finally {
        d.pumping = null
      }
    })()
    return d.pumping
  }
  const close = (cancel: boolean): Promise<void> => {
    const d = current
    if (!d) return Promise.resolve()
    // given up: a move still waiting is not sent (one on its way is answered first, so the server has the drag to undo)
    if (cancel) d.pending = null
    const ended = (async () => {
      await pump(d)
      // move_end finishes the last move exactly (a move takes a few steps, within a time limit): its reply is where
      // the drag ended, drawn like a move's
      if (d.begun)
        await post(cancel ? { op: 'move_end', cancel: true } : { op: 'move_end' }).then(
          // (given up: everything is back where it began, whatever the last move asked)
          (r) => d.sent && solved(d, r, cancel ? [[1, 0, 0, 0], [0, 1, 0, 0], [0, 0, 1, 0], [0, 0, 0, 1]] : d.sent),
          () => {},
        )
      d.ok = false
    })()
    ending = ended
    void ended.then(() => {
      if (ending === ended) ending = null
    })
    return ended
  }
  return {
    disabled,
    begin(instance) {
      // nothing is sent until the pointer moves: a press that goes nowhere costs the server nothing
      current = { instance, pending: null, travel: null, sent: null, ok: true, pumping: null, begun: false, after: ending }
    },
    move(T, how) {
      const d = current
      if (!d) return
      d.pending = { T, ...how }
      void pump(d)
    },
    end() {
      return close(false)
    },
    cancel() {
      return close(true)
    },
    travel() {
      return current?.travel ?? null
    },
    listen(onSolved) {
      listener = onSolved
    },
  }
}

/**
 * The outputs of the Assembly tab on screen, loaded again when its revision rises (or on a reconnect), and the panel's
 * edits of it: set_hidden, set_fixed and delete_instances through the same `store.edit` path the feature panel uses (HTTP with
 * the client id and the base revision). A slower, older answer never replaces a newer one: an answer is kept unless the
 * outputs on screen have a higher revision. At most one fetch is in flight; revisions that rise meanwhile fetch once more
 * after it (F17: during a drag every move_to raises the revision, and dropping each answer because a newer fetch had
 * started left the view unchanged until the drag stopped).
 */
/** The `insert` edit: `part` only for one part, `config` only when a configuration was chosen (none: the Part Studio's active one). */
export function insertEdit(tab: string, part: string | null, config?: string): Record<string, unknown> {
  return { op: 'insert', tab, ...(part === null ? {} : { part }), ...(config ? { config } : {}) }
}

export function useAssembly({ store, tab, tabKind, readOnly, documentName, onError, load }: Options): AssemblyState {
  const { document, epoch } = useConnection(store)
  const documentId = document?.id ?? null
  const mine = tabKind === 'assembly' ? tab : null
  const [loaded, setLoaded] = useState<AssemblyDisplay | null>(null)
  const [failure, setFailure] = useState<{ error: unknown } | null>(null)
  const [meshes] = useState(() => new PartsFeed(load?.meshes))
  // (state, not refs: the loader below is made once and reads them when it fetches)
  const [fetcher] = useState(() => load?.fetchDisplay ?? fetchDisplay)
  /** The manifest asked for last: its ETag goes with the next request for the same tab (a 304 changes nothing). */
  const [held] = useState<{ current: { document: string; tab: string; etag: string | null } | null }>(() => ({ current: null }))
  const [loader] = useState(
    () =>
      new AssemblyLoader<AssemblyDisplay>(
        async (doc, id) => {
          const h = held.current
          const r = await fetcher(doc, id, h !== null && h.document === doc && h.tab === id ? h.etag : null)
          // a 304: the manifest on screen stands; ask again for its meshes that failed (a server restart, say)
          if (r === null) meshes.retryFailed()
          if (r === null || r.display.kind !== 'assembly') return null
          held.current = { document: doc, tab: id, etag: r.etag }
          return r.display as AssemblyDisplay
        },
        (display) => {
          setLoaded(display)
          // the manifest is on screen at once; its meshes load largest first and the instances draw as each arrives
          if (held.current !== null) meshes.load(held.current.document, Object.values(display.parts))
        },
        setFailure,
      ),
  )
  useEffect(() => {
    resetLoadTimings()
  }, [mine, documentId])
  useEffect(() => () => meshes.abort(), [meshes, documentId])
  useEffect(() => {
    if (mine && documentId) loader.reset(documentId, mine)
  }, [loader, mine, documentId, epoch])
  useRefetchOnRevision(store, mine ?? '', () => mine && documentId && loader.load(documentId, mine))
  // a mesh that arrives builds the outputs again, a batch at a time
  const [arrived, setArrived] = useState(0)
  useEffect(() => {
    let timer: ReturnType<typeof setTimeout> | undefined
    const off = meshes.subscribe(() => {
      timer ??= setTimeout(() => {
        timer = undefined
        setArrived((n) => n + 1)
      }, MESH_BATCH_MS)
    })
    return () => {
      off()
      clearTimeout(timer)
    }
  }, [meshes])
  const [placed] = useState(() => new Map<string, { source: PartMesh; mesh: PartMesh }>())
  /** The outputs built last, for the tab and Document they were built for: what an instance keeps drawing while its new mesh loads. */
  const [last] = useState<{ key: string | null; outputs: AssemblyOutputs | null }>(() => ({ key: null, outputs: null }))
  const outputs = useMemo(() => {
    void arrived
    if (loaded === null || loaded.tab !== mine) return null
    const key = `${documentId}|${mine}`
    return buildAndRemember(last, key, (previous) => assemblyWithMeshes(loaded, (k) => meshes.get(k), placed, previous))
  }, [loaded, mine, documentId, meshes, placed, arrived, last])
  const loadError = mine !== null && failure !== null ? explainLoadError(failure.error) : null
  const retry = useCallback(() => {
    if (mine && documentId) loader.reset(documentId, mine)
  }, [loader, mine, documentId])

  const [busy, setBusy] = useState(false)
  const inFlight = useRef(false)
  const disabled = readOnly || mine === null
  const act = useCallback(
    async (title: string, edit: Record<string, unknown>): Promise<boolean> => {
      if (mine === null || disabled || inFlight.current) return false
      inFlight.current = true
      setBusy(true)
      try {
        await store.edit(mine, edit)
        return true
      } catch (e) {
        onError(title, explainError(e, documentName))
        return false
      } finally {
        inFlight.current = false
        setBusy(false)
      }
    },
    [store, mine, disabled, onError, documentName],
  )
  const drag = useMemo(
    () =>
      makeDragSender(
        (edit) => (mine === null ? Promise.reject(new Error('no tab')) : store.edit(mine, edit)),
        (e) => onError('Could not move the instance', explainError(e, documentName)),
        disabled,
      ),
    [store, mine, disabled, onError, documentName],
  )
  const edits = useMemo<AssemblyEdits>(
    () => ({
      drag,
      busy,
      disabled,
      setHidden: (instance, hidden) => void act(hidden ? 'Could not hide the instance' : 'Could not show the instance', { op: 'set_hidden', instance, value: hidden }),
      setFixed: (instance, fixed) => void act(fixed ? 'Could not fix the instance' : 'Could not free the instance', { op: 'set_fixed', instance, value: fixed }),
      insert: (studio, part, config) => act('Could not insert the parts', insertEdit(studio, part, config)),
      undo: () => void act('Could not undo', { op: 'undo' }),
      redo: () => void act('Could not redo', { op: 'redo' }),
      setFixedAll: async (instances, fixed) => {
        for (const instance of instances) {
          if (!(await act(fixed ? 'Could not fix the instance' : 'Could not free the instance', { op: 'set_fixed', instance, value: fixed }))) return
        }
      },
      rename: async (id, name) => {
        if (mine === null || disabled) return
        if (inFlight.current) return 'Another change is still being saved. Try again in a moment.'
        inFlight.current = true
        setBusy(true)
        try {
          await store.edit(mine, { op: 'rename', id, name })
        } catch (e) {
          return explainError(e, documentName)
        } finally {
          inFlight.current = false
          setBusy(false)
        }
      },
      addOriginConnector: (instance) => act('Could not add the mate connector', { op: 'add_origin_connector', instance }),
      deleteInstance: (instance) => act('Could not delete the instance', { op: 'delete_instances', ids: [instance] }),
    }),
    [busy, disabled, act, drag, store, mine, documentName],
  )
  return { outputs, loadError, retry, meshes, edits }
}
