import { Scene, Vector3, WebGLRenderer } from 'three'
import { PointerModule } from '../input/pointer'
import type { NavHost } from '../input/pointer'
import { wireSelection } from '../selection/aimCommit'
import type { ViewContextEvent } from '../selection/aimCommit'
import type { SelectionStore } from '../selection/store'
import type { AssemblyOutputs } from '../wire'
import { ViewCamera, STANDARD_VIEWS } from '../viewport/camera'
import type { CameraState, StandardView } from '../viewport/camera'
import { viewportBackground } from '../viewport/colors'
import { rayPoint, viewRay } from '../viewport/pick'
import { panView, sameView, turnView } from '../viewport/controller'
import type { PickFilter, PickPointer } from '../viewport/pick'
import type { ConnectorPick, ElementPick } from '../viewport/pick'
import type { ConnectorScreen } from '../viewport/controller'
import { DEFAULT_VIEW, shapeAssembly } from '../viewport/visibility'
import type { ViewState } from '../viewport/visibility'
import { AssemblyPickIndex } from './pick'
import { buildAssemblyScene, EMPTY_ASSEMBLY_STATS } from './scene'
import type { AssemblyScene, AssemblyStats } from './scene'
import { assemblyBoxHits, reconcileAssembly } from './select'
import { MouseOverlay } from '../selection/mouseOverlay'
import type { BoxDrag } from '../input/pointer'
import type { SelectionItem } from '../selection/store'
import { GizmoController } from './gizmo'
import type { DragSender, GizmoShape, LiveDrag } from './gizmo'
import { DragPoses, heldByMates } from './live'
import { MeasureLine } from '../viewport/measureLine'
import { setSnapshotSource } from '../viewport/snapshot'
import type { MeasureEnds } from '../viewport/measureLine'

/** What `window.__freeshapeAssembly` reports, for tests that look at the page from outside. */
export interface AssemblyReport extends AssemblyStats {
  /** Revision of the outputs on screen; null before the first. */
  revision: number | null
  camera: CameraState
  /** Frames drawn so far. */
  frames: number
  /** Test hook: what a pointer of this kind would pick at a view position (CSS pixels from the top left), null for nothing. */
  pickAt(x: number, y: number, pointer: PickPointer, filter?: PickFilter): ElementPick | ConnectorPick | null
  /** Test hook (I10.3): where each drawn connector's triad is on screen (CSS pixels from the top left). */
  connectorScreens(): ConnectorScreen[]
  /** Screen position (CSS pixels from the view's top left) of the middle of a drawn instance's bounding box, or null. */
  screenOf(instance: string): { x: number; y: number } | null
  /** Where the instance's bounding box lies on screen (CSS pixels from the view's top left), or null when it is not drawn. */
  screenBoxOf(instance: string): { left: number; top: number; right: number; bottom: number } | null
  /** The instance's bounding box in world coordinates, mm (I1.9), or null when it is not drawn. */
  boundsOf(instance: string): { lo: number[]; hi: number[] } | null
  /** The move gizmo as drawn (positions in CSS pixels from the view's top left), or null when nothing movable is selected. */
  gizmo: GizmoShape | null
  /** The instance being dragged by its body (FS-78), or null. */
  bodyDrag: string | null
  /** Each instance's placement (4 x 4, row-major) as drawn: the outputs on screen, or where a drag has put it (F17). */
  placements: Record<string, number[][]>
  /** The two ends of the measured distance's line as drawn (card F38), or null. */
  measureLine: MeasureEnds | null
}

declare global {
  interface Window {
    __freeshapeAssembly?: AssemblyReport
  }
}

/**
 * Owns the canvas, renderer, camera and scene of an Assembly view. The same plain three.js and pointer module as the Part
 * Studio's ViewportController, over `buildAssemblyScene`: one geometry per part, one object per drawn instance.
 */
export class AssemblyController implements NavHost {
  readonly view = new ViewCamera()
  private readonly renderer: WebGLRenderer
  private readonly scene = new Scene()
  private built: AssemblyScene | null = null
  private picker: AssemblyPickIndex | null = null
  private revision: number | null = null
  private latest: AssemblyOutputs | null = null
  /** The tab's visibility settings (Shift+I, Shift+T) and what setOutputs was last given, so a change draws it again. */
  private vis: ViewState = DEFAULT_VIEW
  /** Whether the instances' connectors were drawn the last time the scene was built (K, or a dialog's field that wants one). */
  private connectorsDrawn = true
  private given: AssemblyOutputs | null = null
  private frames = 0
  private pending = 0
  private fitted = false
  /** The camera as the fit of an Assembly with nothing drawn left it; null before that fit and once a model is drawn (as the Part Studio's, eb5ff2b). */
  private emptyFit: CameraState | null = null
  /** The instances an insert made (FS-78): the view is fitted once all of them are drawn, as the desktop fits after an insert. */
  private fitFor: ReadonlySet<string> | null = null
  private disposed = false
  /** A drag drawn ahead of the outputs (F17); an instance its mates hold is drawn only where a solve put it (FS-78). */
  private readonly poses = new DragPoses()
  private sender: DragSender | null = null
  readonly pointer: PointerModule
  readonly gizmo: GizmoController
  private readonly unsubscribe: () => void
  /** Desktop mode (I9.9): the selection box and the count badge over the view. */
  private readonly overlay: MouseOverlay
  /** Desktop mode's right click (card I9.10): the shell opens a menu for what is under the pointer; coordinates are the window's. */
  private contextHandler: ((e: ViewContextEvent) => void) | null = null
  /** The line of the measured distance (card F38), drawn over the model while the readout shows it. */
  private readonly measure = new MeasureLine()
  /** Takes this view away as the source of pictures (viewport/snapshot.ts). Set once the view is whole: a constructor that throws names nothing. */
  private dropSnapshot: () => void = () => {}

  constructor(
    readonly canvas: HTMLCanvasElement,
    private readonly selection: SelectionStore,
    onGizmo: (shape: GizmoShape | null) => void = () => {},
  ) {
    this.renderer = new WebGLRenderer({ canvas, antialias: true, alpha: false, powerPreference: 'high-performance' })
    this.renderer.setClearColor(viewportBackground(), 1)
    this.scene.add(this.measure.group)
    this.pointer = new PointerModule(canvas, this)
    // the DOM overlay and the test hook change together: report as soon as the shape does, not on the next frame
    const live: LiveDrag = {
      pose: (id) => this.pose(id),
      begin: (id) => this.liveBegin(id),
      motion: (id, T) => this.liveMotion(id, T),
      done: () => this.liveDone(),
    }
    this.gizmo = new GizmoController(
      this.view,
      selection,
      (shape) => {
        onGizmo(shape)
        this.report()
      },
      live,
    )
    this.pointer.setHandleHandler(this.gizmo)
    // Escape while a part is dragged by its body gives the drag up: the part goes back where it was (FS-78)
    window.addEventListener('keydown', this.onKey, true)
    // a pen or mouse drag that starts on a part drags that part (FS-78): the instance under the press and the point pressed
    this.gizmo.setBodyPicker((x, y, pointer) => {
      const hit = this.pickAt(x, y, pointer)
      if (!hit || hit.kind === 'connector' || !hit.instance) return null
      // the ray's hit on a face, the nearest point of an edge, the corner itself
      return { instance: hit.instance, point: [hit.point[0], hit.point[1], hit.point[2]] }
    })
    this.overlay = new MouseOverlay(canvas.parentElement ?? document.body)
    this.pointer.setCursorHandler((p) => this.overlay.cursor(p))
    // a press on a gizmo handle is the handle's (the pointer module asks it first): it moves the instance and draws no box
    wireSelection(
      this.pointer,
      selection,
      (x, y, pointer, filter) => this.pickAt(x, y, pointer, filter),
      {
        hits: (b) => this.boxHits(b),
        draw: (b) => this.overlay.showBox(b),
      },
      (hit, p) => {
        const r = canvas.getBoundingClientRect()
        this.contextHandler?.({ x: r.left + p.x, y: r.top + p.y, hit, sketch: false })
      },
    )
    this.unsubscribe = selection.subscribe(() => {
      this.overlay.setCount(selection.getState().items.length)
      this.gizmo.refresh()
      this.syncConnectors()
      this.drawLook()
    })
    this.dropSnapshot = setSnapshotSource(() => this.frameNow())
    this.report()
  }

  /** The shell's answer to a right click on the view (Desktop mode); null takes it away. */
  setContextHandler(handler: ((e: ViewContextEvent) => void) | null): void {
    this.contextHandler = handler
  }

  /** Desktop or Tablet mode (I9.9): in Desktop mode the mouse toggles on a click, draws a selection box and shows the count badge. */
  setDesktop(on: boolean): void {
    if (this.disposed) return
    this.pointer.setDesktop(on)
    this.overlay.setEnabled(on)
  }

  /** The instances a released selection box takes, from where they are drawn now (see assemblyBoxHits). */
  boxHits(b: BoxDrag): SelectionItem[] {
    return this.latest && this.built ? assemblyBoxHits(this.latest, this.built.objects, this.view, b) : []
  }

  private drawLook(): void {
    if (this.disposed || !this.built) return
    this.applyLook()
    this.requestRender()
  }

  private applyLook(): void {
    const items = this.selection.getState().items.flatMap((i) => (i.instance === undefined || i.kind === 'connector' ? [] : [{ kind: i.kind, part: i.instance, index: i.index, key: null }]))
    const aimed = this.selection.getAimed()
    this.built?.setLook(items, aimed?.instance === undefined || aimed.kind === 'connector' ? null : { kind: aimed.kind, part: aimed.instance, index: aimed.index, key: null })
  }

  /** What sends a drag to the server; null (or a disabled one) shows no gizmo. */
  setDragSender(sender: DragSender | null): void {
    this.sender?.listen(null)
    this.sender = sender
    sender?.listen((placements, T, current, revision) => this.solvedStep(placements, T, current, revision))
    this.gizmo.setSender(sender)
  }

  /** Where instance `id` is drawn when that is not where the outputs on screen put it; null otherwise. */
  private pose(id: string): number[][] | null {
    return this.poses.pose(id)
  }

  private outputsT(id: string): number[][] | null {
    const T = this.latest?.instances.find((i) => i.id === id)?.T
    return T ? T.map((r) => [...r]) : null
  }

  private liveBegin(id: string): void {
    const base = this.pose(id) ?? this.outputsT(id)
    if (!base) return
    this.poses.begin(id, base, heldByMates(this.latest, id))
  }

  private liveMotion(id: string, T: number[][]): void {
    if (this.poses.motion(id, T)) this.placeOverrides()
  }

  /** A move_to answered: the instances its solve moved go where it put them; a dragged one no mate holds keeps following the pointer. */
  private solvedStep(placements: Record<string, number[][]> | null, T: number[][], current: boolean, revision: number | null): void {
    if (this.disposed || !this.poses.active) return
    this.poses.answer(placements, T, current, revision)
    this.placeOverrides()
  }

  /** The server has answered the whole drag: draw what it solved until the next outputs arrive. */
  private liveDone(): void {
    if (this.disposed) return
    const drawn = this.poses.overrides().map(([id]) => id)
    // outputs as new as the drag's last answer came while it was being answered (an undo, another person's edit): the
    // solved poses are dropped, and what they drew goes back to where those outputs put it
    if (this.poses.done() && this.built) for (const id of drawn) {
      const T = this.pose(id) === null ? this.outputsT(id) : null
      if (T) this.built.place(id, T)
    }
    this.placeOverrides()
    if (this.latest && this.built) this.picker = new AssemblyPickIndex(this.latest, this.built)
  }

  private placeOverrides(): void {
    if (this.disposed || !this.built) return
    for (const [id, P] of this.poses.overrides()) this.built.place(id, P)
    this.gizmo.refresh()
    this.report()
    this.requestRender()
  }

  /** Draw the line between the two measured points (card F38), or none for null. */
  setMeasureLine(ends: MeasureEnds | null): void {
    if (this.disposed) return
    this.measure.set(ends)
    this.report()
    this.requestRender()
  }

  resize(width: number, height: number): void {
    if (this.disposed || width < 1 || height < 1) return
    this.renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2))
    this.renderer.setSize(width, height, false)
    this.view.resize(width, height)
    this.autoFit()
    this.requestRender()
  }

  /** Replace the drawn model with this Assembly. The first model is fitted; later ones keep the camera. */
  setOutputs(sent: AssemblyOutputs): void {
    if (this.disposed) return
    this.given = sent
    this.connectorsDrawn = this.connectorsOn()
    const outputs = shapeAssembly(sent, this.vis)
    reconcileAssembly(this.selection, outputs)
    this.drop()
    // outputs that arrive once a drag is done are newer than anything its replies said
    this.poses.outputs(outputs.revision)
    this.latest = outputs
    this.gizmo.setOutputs(outputs)
    this.built = buildAssemblyScene(outputs, { transparent: new Set(this.vis.transparent), connectors: this.connectorsDrawn, mates: this.vis.mates })
    this.scene.add(this.built.root)
    if (this.poses.active) this.placeOverrides()
    this.picker = new AssemblyPickIndex(outputs, this.built)
    this.applyLook()
    this.revision = outputs.revision
    this.autoFit()
    this.fitIfShown()
    this.requestRender()
  }

  /**
   * The fits nobody asked for, by the Part Studio's rule (eb5ff2b): the first scene since the view was cleared, and, while
   * nothing solid has been drawn, each later scene, but only while the camera is still where that fit left it. A view the
   * person has moved is kept. An insert's fit (`fitWhenShown`) is asked for, as the desktop's, and is made either way.
   */
  private autoFit(): void {
    if (!this.built) return
    if (!this.fitted || (this.emptyFit !== null && sameView(this.emptyFit, this.view.state()))) this.fit()
    else if (this.built.hasModel) this.emptyFit = null
  }

  /**
   * Fit the view once every instance of `ids` is drawn: the new instances of an insert into this Assembly (FS-78). The desktop
   * fits after every insert (assembly_ui.py `insert_step`, `insert_studio_parts`: `vp.fit()`), so what was inserted is in view.
   * The outputs may arrive before or after the insert's answer; a tab change (`clear`) forgets the request.
   */
  fitWhenShown(ids: readonly string[]): void {
    if (this.disposed || ids.length === 0) return
    this.fitFor = new Set(ids)
    this.fitIfShown()
  }

  private fitIfShown(): void {
    if (this.fitFor === null || this.latest === null || this.built === null) return
    // an instance is in the scene once its part's mesh has arrived (card I2.5); one that draws nothing (hidden, no part) is not waited for
    const here = new Map(this.latest.instances.map((i) => [i.id, i]))
    const built = this.built
    const ready = (id: string): boolean => {
      const i = here.get(id)
      return i !== undefined && (built.objects.has(id) || i.hidden || i.part === null)
    }
    if (![...this.fitFor].every(ready)) return
    this.fitFor = null
    this.fit()
  }

  /** K shows the instances' connectors; so does a dialog's selection field that wants one (card I10.3). */
  private connectorsOn(): boolean {
    return this.vis.connectors || (this.selection.pickFilter !== undefined && [...this.selection.pickFilter].includes('connector'))
  }

  /** A field that wants a connector became active or ended: draw the Assembly again when that changes whether the triads show. */
  private syncConnectors(): void {
    if (this.disposed || !this.given || this.connectorsOn() === this.connectorsDrawn) return
    this.setOutputs(this.given)
  }

  /** The tab's visibility settings changed (card I9.8): draw the Assembly again by them. */
  setVisibility(vis: ViewState): void {
    if (this.disposed || vis === this.vis) return
    this.vis = vis
    if (this.given) this.setOutputs(this.given)
  }

  /** Draw nothing (the outputs have not arrived, or the tab changed). The next outputs are fitted afresh. */
  clear(): void {
    if (this.disposed) return
    this.given = null
    this.drop()
    this.gizmo.setOutputs(null)
    this.latest = null
    this.revision = null
    this.poses.clear()
    this.fitted = false
    this.emptyFit = null
    this.fitFor = null
    this.requestRender()
  }

  private drop(): void {
    if (!this.built) return
    this.scene.remove(this.built.root)
    this.built.dispose()
    this.built = null
    this.picker = null
  }

  fit(): void {
    if (!this.built) return
    this.view.fit(this.built.bounds)
    this.fitted = true
    this.emptyFit = this.built.hasModel ? null : this.view.state()
    this.requestRender()
  }

  setStandardView(name: StandardView): void {
    this.view.setBack(STANDARD_VIEWS[name])
    this.fit()
  }

  normalTo(normal?: readonly [number, number, number]): void {
    this.view.normalTo(normal)
    this.fit()
  }

  /** An arrow key: turn the view one step about the model's centre (as in a Part Studio). */
  turnStep(h: number, v: number): boolean {
    if (!this.built) return false
    turnView(this.view, this.modelCentre(), h, v)
    this.requestRender()
    return true
  }

  /** Ctrl+Shift+arrow: pan a tenth of the view. */
  panStep(sx: number, sy: number): boolean {
    if (!this.built) return false
    panView(this.view, sx, sy)
    this.requestRender()
    return true
  }

  modelCentre(): Vector3 {
    const b = this.built?.bounds
    return b ? new Vector3((b.lo[0] + b.hi[0]) / 2, (b.lo[1] + b.hi[1]) / 2, (b.lo[2] + b.hi[2]) / 2) : new Vector3()
  }

  pickPoint(x: number, y: number): Vector3 | null {
    return this.built ? rayPoint(this.built.root, viewRay(this.view, x, y)) : null
  }

  pickAt(x: number, y: number, pointer: PickPointer, filter?: PickFilter): ElementPick | ConnectorPick | null {
    return this.picker ? this.picker.pick(this.view, x, y, pointer, filter) : null
  }

  private screenOf(instance: string): { x: number; y: number } | null {
    const o = this.built?.objects.get(instance)
    const g = o?.geometry
    if (!o || !g) return null
    g.computeBoundingBox()
    const c = g.boundingBox!.getCenter(new Vector3()).applyMatrix4(o.matrix)
    const { right, up } = this.view.axes()
    const d = c.sub(this.view.target)
    return { x: this.view.width / 2 + d.dot(right) / this.view.scale, y: this.view.height / 2 - d.dot(up) / this.view.scale }
  }

  private screenBoxOf(instance: string): { left: number; top: number; right: number; bottom: number } | null {
    const o = this.built?.objects.get(instance)
    const g = o?.geometry
    if (!o || !g) return null
    g.computeBoundingBox()
    const { min, max } = g.boundingBox!
    const { right, up } = this.view.axes()
    const xs: number[] = []
    const ys: number[] = []
    for (const x of [min.x, max.x]) for (const y of [min.y, max.y]) for (const z of [min.z, max.z]) {
      const d = new Vector3(x, y, z).applyMatrix4(o.matrix).sub(this.view.target)
      xs.push(this.view.width / 2 + d.dot(right) / this.view.scale)
      ys.push(this.view.height / 2 - d.dot(up) / this.view.scale)
    }
    return { left: Math.min(...xs), top: Math.min(...ys), right: Math.max(...xs), bottom: Math.max(...ys) }
  }

  /** Draw a frame now and give the canvas: what a picture of the view is copied from (viewport/snapshot.ts). */
  private frameNow(): HTMLCanvasElement | null {
    if (this.disposed) return null
    this.render()
    return this.canvas
  }

  private boundsOf(instance: string): { lo: number[]; hi: number[] } | null {
    const o = this.built?.objects.get(instance)
    const g = o?.geometry
    if (!o || !g) return null
    g.computeBoundingBox()
    const box = g.boundingBox!.clone().applyMatrix4(o.matrix)
    return { lo: box.min.toArray(), hi: box.max.toArray() }
  }

  requestRender(): void {
    if (this.pending || this.disposed) return
    this.pending = requestAnimationFrame(() => {
      this.pending = 0
      this.render()
    })
  }

  render(): void {
    if (this.disposed) return
    this.view.apply()
    this.gizmo.refresh()
    this.built?.update(this.view.width, this.view.height, this.view.scale)
    this.measure.update(this.view.width, this.view.height, this.view.scale)
    this.renderer.render(this.scene, this.view.camera)
    this.frames++
    this.report()
  }

  private report(): void {
    window.__freeshapeAssembly = {
      ...(this.built?.stats ?? EMPTY_ASSEMBLY_STATS),
      revision: this.revision,
      camera: this.view.state(),
      frames: this.frames,
      pickAt: (x, y, pointer, filter) => this.pickAt(x, y, pointer, filter),
      screenOf: (id) => this.screenOf(id),
      screenBoxOf: (id) => this.screenBoxOf(id),
      boundsOf: (id) => this.boundsOf(id),
      connectorScreens: () => (this.built?.triads ?? []).filter((t) => t.kind === 'connector').map((t) => ({ id: t.id, instance: t.instance, ...this.view.project(t.o) })),
      gizmo: this.gizmo.current(),
      bodyDrag: this.gizmo.bodyDrag(),
      measureLine: this.measure.ends,
      placements: Object.fromEntries((this.latest?.instances ?? []).map((i) => [i.id, (this.pose(i.id) ?? i.T).map((r) => [...r])])),
    }
  }

  private readonly onKey = (e: KeyboardEvent): void => {
    if (e.key !== 'Escape' || this.gizmo.bodyDrag() === null) return
    e.preventDefault()
    e.stopPropagation()
    this.gizmo.cancel()
  }

  dispose(): void {
    window.removeEventListener('keydown', this.onKey, true)
    // the view is going (a tab switch) with a drag open: the server is told now, since no lift will come to tell it. A
    // part held by its body goes back; a handle's drag ends where it is
    this.gizmo.cancel()
    this.disposed = true
    this.dropSnapshot()
    this.sender?.listen(null)
    this.unsubscribe()
    this.pointer.setHandleHandler(null)
    this.pointer.dispose()
    this.overlay.dispose()
    if (this.pending) cancelAnimationFrame(this.pending)
    this.drop()
    this.measure.dispose()
    this.renderer.dispose()
    delete window.__freeshapeAssembly
  }
}
