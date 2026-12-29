import { Group, MathUtils, Plane, Quaternion, Scene, Vector3, WebGLRenderer } from 'three'
import type { Object3D } from 'three'
import { ManipulatorLayer } from '../dialog/manipulator'
import { PointerModule } from '../input/pointer'
import type { NavHost } from '../input/pointer'
import { wireSelection } from '../selection/aimCommit'
import type { BoxSource, ContextSink, ViewContextEvent } from '../selection/aimCommit'
import { MouseOverlay } from '../selection/mouseOverlay'
import type { SelectionItem, SelectionStore } from '../selection/store'
import type { OtherLook } from './looks'
import { BOX_KINDS, studioBoxHits } from './boxSelect'
import type { DisplayPart, PartMesh, StudioDisplay, StudioOutputs } from '../wire'
import { sceneColor, sceneDraw } from '../theme/tokens'
import { placeMesh, PlacedParts } from './placedParts'
import type { MeshSource } from './placedParts'
import { SketchMode } from '../sketch/mode'
import type { SketchReport } from '../sketch/mode'
import type { SketchStore } from '../sketch/store'
import { viewportBackground } from './colors'
import { ViewCamera } from './camera'
import { MeasureLine } from './measureLine'
import type { MeasureEnds } from './measureLine'
import type { Bounds, CameraState, StandardView } from './camera'
import { STANDARD_VIEWS } from './camera'
import { PickIndex, rayPoint, viewRay } from './pick'
import type { PickFilter, PickHit, PickKind, PickPointer } from './pick'
import { tintFeature } from './previewTint'
import { buildScene, DEFAULT_PLANES, EMPTY_STATS, paddedBounds } from './scene'
import { DEFAULT_VIEW, shapeStudio } from './visibility'
import type { ViewState } from './visibility'
import type { BuiltScene, SceneStats } from './scene'
import { setSeeThrough } from './seeThrough'
import { endOnScreen } from '../canvas/ruler'
import type { RulerView } from '../canvas/ruler'
import { TextureCache } from './canvases'
import type { ImageFetcher } from './canvases'
import { setSnapshotSource } from './snapshot'

/**
 * While a manifest's parts arrive, a frame waits at least this long after the last one, and at least this factor times
 * the last frame's own time (the browser's compositing after a WebGL frame is not in that time, and costs as much
 * again or more), so drawing takes a quarter of the main thread at most and the mesh responses are not held up.
 */
const LOAD_FRAME_GAP_MS = 250
const LOAD_FRAME_GAP_FACTOR = 8

/** What `window.__freeshapeViewport` reports, for tests that look at the page from outside. */
export interface ViewportReport extends SceneStats {
  /** Revision of the outputs on screen; null before the first. */
  revision: number | null
  camera: CameraState
  /** Frames drawn so far. */
  frames: number
  /** Id of the part drawn highlighted, or null (a selected part the eye hides is not drawn, so it is null). */
  highlightedPart: string | null
  /** Why nothing is drawn when the tab on screen is not a Part Studio (its kind: assembly, drawing, variables); null otherwise. */
  emptyKind: string | null
  /** Test hook: the number of the dialog preview drawn in place of the committed model, or null. */
  preview: number | null
  /** Test hook: the feature whose result is drawn tinted (a dialog's edited feature), or null; `tintedParts` is how many parts (the ghost's parts while a dialog is open). */
  tintedFeature: string | null
  tintedParts: number
  /** Test hook: the selection store, as a reader sees it (card I4.2). */
  selection: SelectionReport
  /** Test hook: the open sketch (I7.7) as a reader sees it, or null when no sketch is open in this view. */
  sketch: SketchReport | null
  /** The two ends of the measured distance's line as drawn (card F38), or null. */
  measureLine: MeasureEnds | null
  /** Test hook: what a pointer of this kind would pick at a view position (CSS pixels from the top left), null for nothing. */
  pickAt(x: number, y: number, pointer: PickPointer, filter?: readonly PickKind[]): PickHit | null
  /** Test hook (I10.3): where each drawn mate connector's triad is on screen (CSS pixels from the top left), by its id. */
  connectorScreens(): ConnectorScreen[]
  /** Test hook (F40): a point of each curve drawn of the shown sketches (the middle of the curve; a point entity's place), on screen in CSS pixels from the view's top left. Empty while a sketch is open. */
  sketchCurveScreens(): SketchCurveScreen[]
  /** Test hook (I12.5): each drawn canvas's centre on screen (CSS pixels from the top left), whether its picture is on it, and why its image failed, if it did. */
  canvasScreens(): CanvasScreen[]
  /** Test hook (I12.6): the frame of every canvas drawn, a dialog's preview ones too: its size, whether it is the preview, and where a point of its frame (mm from the centre along its drawn x and y) is on screen. */
  canvasFrames(): CanvasFrame[]
  /** Test hook (I9.9): what a selection box dragged from (x0, y0) to (x1, y1) would take, with the selection's filter. */
  boxHits(x0: number, y0: number, x1: number, y1: number): SelectionItemReport[]
  /** Test hook (I1.6): the box round the drawn parts in model mm, or null when nothing is drawn. */
  modelBounds(): { lo: number[]; hi: number[] } | null
  /** Ids of the drawn parts a section leaves in view (their placed box reaches the kept side), or null with no section. */
  sectionKept: string[] | null
  /** Test hook (card I5.3): cut the model with the plane `normal` . p = `at`, keeping the side where it is at least `at`; null puts the whole model back. */
  setSection(plane: SectionPlane | null): void
}

/** A section plane: the model is kept where `normal` . p >= `at` (mm). */
export interface SectionPlane {
  normal: [number, number, number]
  at: number
}

/** A point of a drawn sketch curve on screen. */
export interface SketchCurveScreen {
  sketch: string
  /** The sketch entity's id. */
  id: string
  construction: boolean
  x: number
  y: number
}

/** Where a mate connector's triad is on screen. */
export interface ConnectorScreen {
  id: string
  instance?: string
  x: number
  y: number
}

/** Where a canvas's centre is on screen. */
export interface CanvasScreen {
  id: string
  x: number
  y: number
  /** A point inside the rectangle, a quarter of its width and height from the centre along the picture's x and y: clear of the origin triad that sits on a canvas centred on the origin. */
  inside: { x: number; y: number }
  pictured: boolean
  error: string | null
}

/** A canvas's frame for the tests (card I12.6). */
export interface CanvasFrame {
  id: string
  preview: boolean
  width: number
  height: number
  /** The drawn x direction, a unit vector, Rotation and flips applied. */
  xdir: [number, number, number]
  /** Where the point (u, v) of the frame, in mm from the image centre along the drawn x and y, is on screen. */
  at(u: number, v: number): { x: number; y: number }
}

/** An item of the selection as the test hook reports it. */
/**
 * A dialog's preview: its number, and the feature whose result is tinted. Without `ghost` the drawn outputs are the
 * preview itself, tinted (after Accept, until the revision it made arrives). With `ghost` (card F3, while the dialog is
 * open) the drawn outputs are the model the dialog picks against, and `ghost` is the preview, drawn over it translucent
 * and never picked: what the pen hits is what the feature can use.
 */
export interface PreviewLook {
  number: number
  feature: string
  ghost?: StudioOutputs | null
}

export interface SelectionItemReport {
  kind: PickKind
  part: string | null
  index: number
  name: string | null
  key: string | null
}

/** The selection as the test hook reports it. */
export interface SelectionReport {
  count: number
  items: SelectionItemReport[]
  /** Multi mode is on (the toggle, or a dialog field that takes several items). */
  multi: boolean
  /** The item under the pen or mouse, or null. */
  aimed: SelectionItemReport | null
  /** Times the selection or the Aim changed what the view draws: an Aim move that changes nothing does not count. */
  looks: number
}

/** The arrow keys turn the view this many degrees (freeshape/ui/viewport.py ARROW_STEP_DEG). */
export const ARROW_STEP_DEG = 15

const tri3 = (v: Vector3): [number, number, number] => [v.x, v.y, v.z]

/**
 * An arrow key (the desktop's `rotate_step`): turn the view `deg` about its own up axis (`h`, the Right arrow is -1) or its
 * right axis (`v`, the Up arrow is +1), about `pivot`, which keeps its place in the model. From the Right view six Right
 * arrows reach the Front view.
 */
export function turnView(view: ViewCamera, pivot: Vector3, h: number, v: number, deg = ARROW_STEP_DEG): void {
  const { right, up, back } = view.axes()
  const q = new Quaternion().setFromAxisAngle(h !== 0 ? up : right, MathUtils.degToRad(deg) * (h !== 0 ? h : v))
  view.target.sub(pivot).applyQuaternion(q).add(pivot)
  view.lookAtPlane(tri3(back.applyQuaternion(q)), tri3(up.applyQuaternion(q)))
}

/** Ctrl+Shift+arrow: the model moves the way the arrow points (`sx` right, `sy` down), a tenth of the view's width or height. */
export function panView(view: ViewCamera, sx: number, sy: number): void {
  view.pan((sx * view.width) / 10, (sy * view.height) / 10)
}

/**
 * N in the 3D view (the desktop's `look_along`): look straight at a flat thing with this normal from the nearer side, or from
 * the other side when the view already is square to it; with no normal, look from the opposite side. The zoom stays; up snaps
 * to the nearest direction along or across `axes` (else X, Y, Z) as it lies on screen; `anchor` comes to the middle of the view.
 */
export function lookAlong(view: ViewCamera, normal: Vector3 | null, anchor: Vector3 | null = null, axes: readonly Vector3[] = []): void {
  const { up, back } = view.axes()
  let nb: Vector3
  if (normal === null) nb = back.clone().negate()
  else {
    nb = normal.clone().normalize()
    if (nb.dot(back) < 0) nb.negate()
    if (nb.dot(back) > 1 - 1e-6) nb.negate()
  }
  let u = up.clone().addScaledVector(nb, -up.dot(nb))
  if (u.length() < 1e-6) u = back.clone().addScaledVector(nb, -back.dot(nb))
  u.normalize()
  let best: { score: number; dir: Vector3 } | null = null
  const world = [new Vector3(1, 0, 0), new Vector3(0, 1, 0), new Vector3(0, 0, 1)]
  for (const axis of axes.length > 0 ? axes : world) {
    const a = axis.clone().addScaledVector(nb, -axis.dot(nb))
    if (a.length() < 1e-6) continue
    a.normalize()
    const across = new Vector3().crossVectors(nb, a)
    for (const cand of [a, a.clone().negate(), across, across.clone().negate()]) {
      const score = cand.dot(u)
      if (best === null || score > best.score + 1e-9) best = { score, dir: cand }
    }
  }
  if (best !== null) u = best.dir
  if (anchor !== null) view.target.copy(anchor).addScaledVector(nb, view.target.clone().sub(anchor).dot(nb))
  view.lookAtPlane(tri3(nb), tri3(u))
}

const reportItem = (i: SelectionItem): SelectionItemReport => ({ kind: i.kind, part: i.part, index: i.index, name: i.name, key: i.key })

/** The two cameras look at the same place the same way: target, zoom, direction and roll (the view's size is not compared). */
export function sameView(a: CameraState, b: CameraState): boolean {
  const near = (x: number, y: number) => Math.abs(x - y) <= 1e-9 * Math.max(1, Math.abs(x), Math.abs(y))
  return near(a.scale, b.scale) && near(a.roll, b.roll) && [0, 1, 2].every((i) => near(a.target[i]!, b.target[i]!) && near(a.back[i]!, b.back[i]!))
}

declare global {
  interface Window {
    __freeshapeViewport?: ViewportReport
  }
}

/**
 * Owns the canvas, the renderer, the camera and the current scene of one viewport. Plain three.js: React only
 * mounts it (see Viewport.tsx). The camera is fitted to the first scene it gets and to the first model, unless the
 * person has moved the view in between; later outputs keep the view (see `autoFit`).
 */
export class ViewportController implements NavHost {
  readonly view = new ViewCamera()
  private renderer: WebGLRenderer
  private readonly scene = new Scene()
  private built: BuiltScene | null = null
  private picker: PickIndex | null = null
  private frames = 0
  private pending = 0
  /** The timer of a frame waiting for its turn while parts load (requestLoadRender), or 0. */
  private loadTimer = 0
  /** performance.now() before which a frame for arriving parts waits: the last frame's end plus a gap that grows with its cost. */
  private nextLoadFrame = 0
  /** A fit has been made since the view was last cleared. */
  private fitted = false
  /** The camera as the fit of a scene with nothing drawn left it; null before that fit, and once a model has been drawn. */
  private emptyFit: CameraState | null = null
  private disposed = false
  private highlighted: string | null = null
  private emptyKind: string | null = null
  private previewNumber: number | null = null
  private tinted: { feature: string; parts: number } | null = null
  /** Half-size of the default planes of the last scene that had a model: an emptied studio keeps it. */
  private planeHalf: number | null = null
  readonly pointer: PointerModule
  private readonly manipulators: ManipulatorLayer
  private looks = 0
  private sketchMode: SketchMode | null = null
  /** The view as it was when the sketch opened: put back when it closes (the sketch squares and fits the view to itself). */
  private beforeSketch: CameraState | null = null
  private sketchStore: SketchStore | null = null
  /** The outputs drawn now (what N reads a face's or plane's normal from): full outputs, or a display manifest. */
  private outputs: StudioOutputs | StudioDisplay | null = null
  /**
   * Card I2.4: a display manifest's parts are drawn here as their meshes arrive, by mesh key and placement, and stay
   * across manifests while their hash does not change; the built scene draws the rest (planes, sketches, canvases).
   * Full outputs (a dialog's base and its previews) are drawn by the built scene as before, and these are then empty.
   */
  private readonly placed = new PlacedParts()
  /** The Context bodies of a manifest, drawn translucent and never highlighted (as scene.ts draws them). */
  private readonly contextParts = new PlacedParts()
  /** Holds the two layers: what picks and pivots read for a manifest's parts. */
  private readonly partsRoot = new Group()
  /** Where a manifest's meshes come from (the shell's PartsFeed); null draws none. */
  private meshes: MeshSource | null = null
  private dropMeshes: () => void = () => {}
  /** The manifest drawn now, shaped by the visibility settings; null when full outputs (or nothing) are drawn. */
  private display: StudioDisplay | null = null
  /** The built scene's planes took the manifest's box of parts still to come; `fit` is the camera a fit then left, or null. */
  private provisional: { fit: CameraState | null } | null = null
  /** Fits made so far (setDisplay tells whether it fitted). */
  private fits = 0
  /** The placed parts changed since the picker was built: it is built again at the next pick. */
  private pickerStale = false
  /**
   * What the test hook reports as drawn: the stats and revision of the last outputs whose parts are all on screen. A
   * manifest's parts arrive one by one; until the last has, the hook keeps saying what was drawn before, so a spec that
   * waits for a revision reads that revision's whole model.
   */
  private shown: { stats: SceneStats; revision: number | null } = { stats: EMPTY_STATS, revision: null }
  private readonly unsubscribe: () => void
  /** Desktop mode (I9.9): the box and the count badge drawn over the view, and the box's source for the selection. */
  private readonly overlay: MouseOverlay
  private readonly box: BoxSource
  /** The tab's visibility settings (P, Shift+P, Shift+I, Shift+T): what setOutputs draws by. */
  private vis: ViewState = DEFAULT_VIEW
  /** The section plane (card I5.3): what is on its far side is clipped from the drawing and cannot be picked. Null: no section. */
  private section: Plane | null = null
  /** The plane the section view chose when it was turned on (the unflipped one), until it is turned off. */
  private sectionBase: SectionPlane | null = null
  /** Whether the mate connectors were drawn the last time the scene was built (K, or a dialog's field that wants one). */
  private connectorsDrawn = true
  private centresDrawn = false
  /** The pictures of the canvases (I12.5), cached per blob; null until the shell says where to fetch them. */
  private images: TextureCache | null = null
  private imageSource: ImageFetcher | null = null
  /** Desktop mode's right click (card I9.10): the shell opens a menu for what is under the pointer; coordinates are the window's. */
  private contextHandler: ((e: ViewContextEvent) => void) | null = null
  /** Called after each frame is drawn (the ruler's marks and magnifier, I12.6). */
  private readonly frameListeners = new Set<() => void>()
  /** What setOutputs was last given, so a change of `vis` draws it again. */
  private lastShown: { shown: StudioOutputs | StudioDisplay; preview: PreviewLook | null } | null = null
  /** The line of the measured distance (card F38), drawn over the model while the readout shows it. */
  private readonly measure = new MeasureLine()

  /** Takes this view away as the source of pictures (viewport/snapshot.ts). Set once the view is whole: a constructor that throws names nothing. */
  private dropSnapshot: () => void = () => {}

  /** Throws when the browser cannot create a WebGL context. The viewport draws and picks for `selection`. */
  constructor(
    readonly canvas: HTMLCanvasElement,
    private readonly selection: SelectionStore,
  ) {
    this.renderer = new WebGLRenderer({ canvas, antialias: true, alpha: false, powerPreference: 'high-performance' })
    this.renderer.setClearColor(viewportBackground(), 1)
    this.scene.add(this.measure.group)
    this.partsRoot.name = 'parts'
    this.partsRoot.add(this.placed.root, this.contextParts.root)
    this.scene.add(this.partsRoot)
    this.pointer = new PointerModule(canvas, this)
    this.manipulators = new ManipulatorLayer(canvas.parentElement ?? document.body, this.view, () => this.requestRender())
    this.overlay = new MouseOverlay(canvas.parentElement ?? document.body)
    this.box = { hits: (b, filter) => this.boxHits(b, filter), draw: (b) => this.overlay.showBox(b) }
    this.pointer.setCursorHandler((p) => this.overlay.cursor(p))
    this.pointer.setHandleHandler(this.manipulators)
    wireSelection(this.pointer, selection, (x, y, pointer, filter) => this.pickAt(x, y, pointer, filter), this.box, this.contextSink)
    // the store tells us once per real change: an Aim move that lands on the same item never gets here
    this.unsubscribe = selection.subscribe(() => {
      this.syncConnectors()
      this.drawLook()
    })
    this.dropSnapshot = setSnapshotSource(() => this.frameNow())
    this.report()
  }

  /** What other people have selected, in their colours (card I3.6): drawn under one's own selection. */
  private others: readonly OtherLook[] = []

  /** Draw what other people have selected (card I3.6); an empty list draws none. */
  setOthers(others: readonly OtherLook[]): void {
    if (this.disposed) return
    this.others = others
    this.drawLook()
  }

  /** Draw a frame now and give the canvas: what a picture of the view is copied from (viewport/snapshot.ts). */
  private frameNow(): HTMLCanvasElement | null {
    if (this.disposed) return null
    this.render()
    return this.canvas
  }

  /** Draw the line between the two measured points (card F38), or none for null. */
  setMeasureLine(ends: MeasureEnds | null): void {
    if (this.disposed) return
    this.measure.set(ends)
    this.report()
    this.requestRender()
  }

  /** Where the view's own position (x, y) is in the window. */
  private windowAt(x: number, y: number): { x: number; y: number } {
    const r = this.canvas.getBoundingClientRect()
    return { x: r.left + x, y: r.top + y }
  }

  private readonly contextSink: ContextSink = (hit, p) => this.contextHandler?.({ ...this.windowAt(p.x, p.y), hit, sketch: false })

  /** The shell's answer to a right click on the view (Desktop mode); null takes it away. */
  setContextHandler(handler: ((e: ViewContextEvent) => void) | null): void {
    this.contextHandler = handler
  }

  /** Desktop or Tablet mode (I9.9): in Desktop mode the mouse toggles on a click, draws a selection box and shows the count badge. */
  setDesktop(on: boolean): void {
    if (this.disposed) return
    this.pointer.setDesktop(on)
    this.overlay.setEnabled(on && this.sketchMode === null)
  }

  /**
   * The items a released selection box takes (I9.9), worked out here from what is drawn (see boxSelect.ts): the drawn
   * parts' faces, edges and vertices and the shown sketches' regions, as `filter` allows (else the desktop's defaults).
   */
  boxHits(b: { x0: number; y0: number; x1: number; y1: number }, filter?: SelectionStore['pickFilter']): SelectionItem[] {
    const picker = this.ensurePicker()
    if (!this.outputs || !picker) return []
    // a manifest's parts are read where they sit, from the meshes they are drawn with
    const studio = this.display === null ? (this.outputs as StudioOutputs) : ({ ...this.display, parts: this.display.parts.flatMap((p) => this.placedPart(p).map((m) => ({ ...p, mesh: m.mesh }))) } as unknown as StudioOutputs)
    return studioBoxHits(studio, new Set(picker.partIds), this.view, b, filter ?? BOX_KINDS)
  }

  /** A drawn part of the manifest as a part with its mesh placed where it sits; none when it is not drawn. */
  private placedPart(p: Pick<DisplayPart, 'id'>): (Omit<DisplayPart, 'mesh'> & { mesh: PartMesh })[] {
    const d = this.placed.drawnMesh(p.id) ?? this.contextParts.drawnMesh(p.id)
    return d ? [{ id: p.id, mesh: placeMesh(d.mesh, d.matrix) } as Omit<DisplayPart, 'mesh'> & { mesh: PartMesh }] : []
  }

  /**
   * Enter sketch mode for the sketch `store` has open (I7.7), or leave it with null. In sketch mode the view faces the
   * sketch plane, the solids are see-through, the sketch is drawn over them, and the pointer picks sketch items instead
   * of parts. Leaving puts the solids and the part selection's pointer wiring back.
   */
  setSketch(store: SketchStore | null): void {
    if (this.disposed) return
    // the same store again (an effect that re-ran for another reason) changes nothing: no new sketch mode, no camera move
    if (store !== null && store === this.sketchStore) return
    this.sketchStore = store
    if (store && this.sketchMode === null) this.beforeSketch = this.view.state()
    this.sketchMode?.dispose()
    this.sketchMode = null
    if (!store && this.beforeSketch) {
      this.view.restore(this.beforeSketch)
      this.beforeSketch = null
    }
    if (store) {
      this.sketchMode = new SketchMode(
        {
          view: this.view,
          pointer: this.pointer,
          overlayParent: this.canvas.parentElement ?? document.body,
          requestRender: () => this.requestRender(),
          modelBounds: () => this.modelBounds(),
          drawBox: (b) => this.overlay.showBox(b),
          onContext: (x, y) => this.contextHandler?.({ ...this.windowAt(x, y), hit: null, sketch: true }),
        },
        store,
      )
    } else {
      wireSelection(this.pointer, this.selection, (x, y, pointer, filter) => this.pickAt(x, y, pointer, filter), this.box, this.contextSink)
      // the sketch's Drag handles gave up the hook: the drag arrows of a preview take it back
      this.pointer.setHandleHandler(this.manipulators)
    }
    // the desktop shows no count badge in a sketch
    this.overlay.setEnabled(this.pointer.desktop && this.sketchMode === null)
    if (this.built) this.seeThrough(this.built.root, store !== null)
    setSeeThrough(this.partsRoot, store !== null)
    this.report()
    this.requestRender()
  }

  /** Solids see-through while a sketch is open, and the committed sketches' regions and curves not drawn (the open sketch shows its own). */
  private seeThrough(root: Object3D, on: boolean): void {
    setSeeThrough(root, on)
    for (const name of ['sketch-regions', 'sketch-curves']) {
      const drawn = root.getObjectByName(name)
      if (drawn) drawn.visible = !on
    }
  }

  /** Draw the selection and the Aim: once per change, and the view is drawn again once. */
  private drawLook(): void {
    if (this.disposed) return
    this.overlay.setCount(this.selection.getState().items.length)
    this.applyLook()
    this.looks++
    this.report()
    this.requestRender()
  }

  /** Draw the selection and the Aim on the built scene and the placed parts; not counted as a change of look (see drawLook). */
  private applyLook(): void {
    const state = this.selection.getState()
    const first = this.built?.setLook(state.items, this.selection.getAimed(), this.others) ?? null
    const placed = this.placed.setLook(state.items, this.selection.getAimed(), this.others)
    this.highlighted = first ?? placed
  }

  /** Match the canvas to its box (CSS pixels). */
  resize(width: number, height: number): void {
    if (this.disposed || width < 1 || height < 1) return
    this.renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2))
    this.renderer.setSize(width, height, false)
    this.view.resize(width, height)
    this.autoFit()
    this.requestRender()
  }

  /**
   * The fits nobody asked for: the first scene drawn since the view was cleared, and, when that scene had nothing drawn
   * (a Part Studio with only a sketch), each scene after it up to the first model, but only while the camera is still
   * where that fit left it. Once the person has moved the view it is theirs: a dialog's base, its previews and the first
   * solid it makes are drawn in the view as it is.
   */
  private autoFit(): void {
    if (!this.built) return
    if (!this.fitted || (this.emptyFit !== null && sameView(this.emptyFit, this.view.state()))) this.fit()
    else if (this.built.hasModel) this.emptyFit = null
  }

  /**
   * Replace the drawn model with this studio. The first model is fitted (see `autoFit`); later ones keep the camera.
   * A display manifest (card I2.4) draws its parts from the mesh source as their meshes arrive (see `setMeshes`); full
   * outputs (a dialog's base, a preview) are drawn whole by the built scene.
   */
  setOutputs(given: StudioOutputs | StudioDisplay, preview: PreviewLook | null = null): void {
    if (this.disposed) return
    this.lastShown = { shown: given, preview }
    this.connectorsDrawn = this.connectorsOn()
    this.centresDrawn = this.centresOn()
    if (preview === null && isDisplay(given)) {
      this.setDisplay(shapeStudio(given, this.vis))
      return
    }
    const full = given as StudioOutputs
    this.display = null
    this.provisional = null
    this.syncParts()
    const shown = shapeStudio(full, this.vis)
    let outputs = shown
    this.previewNumber = preview?.number ?? null
    this.tinted = null
    const ghost = preview?.ghost ?? null
    if (preview && !ghost) {
      const t = tintFeature(shown, preview.feature)
      outputs = t.outputs
      this.tinted = { feature: preview.feature, parts: t.tinted }
    }
    // what is selected survives the rebuild when its part and Element name are still there (see SelectionStore.reconcile)
    this.selection.reconcile(outputs)
    // the drag arrows belong to the preview: while a dialog is open that is the ghost over the base (card F3)
    this.manipulators.set((ghost ?? shown).manipulators)
    if (this.built) {
      this.scene.remove(this.built.root)
      this.built.dispose()
    }
    this.built = buildScene(outputs, { keepPlaneHalf: this.planeHalf, ghost, hiddenPlanes: this.vis.hiddenPlanes, transparent: new Set(this.vis.transparent), connectors: this.connectorsDrawn, sketchCentres: this.centresDrawn, images: this.images })
    if (preview && ghost) this.tinted = { feature: preview.feature, parts: this.built.stats.ghostParts }
    this.scene.add(this.built.root)
    if (this.sketchMode) this.seeThrough(this.built.root, true)
    this.picker = new PickIndex(outputs, this.built)
    this.pickerStale = false
    this.highlighted = this.built.setLook(this.selection.getState().items, this.selection.getAimed(), this.others)
    if (this.built.hasModel) this.planeHalf = this.built.stats.planeHalf
    this.outputs = outputs
    this.shown = { stats: this.built.stats, revision: outputs.revision }
    this.emptyKind = null
    this.autoFit()
    this.requestRender()
  }

  /** Draw a display manifest (card I2.4): its parts through the placed layers, the rest through a built scene with no part. */
  private setDisplay(display: StudioDisplay): void {
    this.previewNumber = null
    this.tinted = null
    this.display = display
    this.outputs = display
    this.selection.reconcile(display, (p) => this.meshes?.get(p.mesh))
    this.manipulators.set(display.manipulators)
    this.syncParts()
    this.provisional = null
    this.buildBare(display)
    this.emptyKind = null
    this.noteShown()
    const fits = this.fits
    this.autoFit()
    // parts still to come were boxed by the manifest: once the last arrives the planes (and a fit made now) take the meshes
    this.provisional = this.complete() ? null : { fit: this.fits > fits ? this.view.state() : null }
    this.requestRender()
  }

  /** The built scene of a manifest: everything but its parts, with the planes sized for the model box as it is now. */
  private buildBare(display: StudioDisplay): void {
    if (this.built) {
      this.scene.remove(this.built.root)
      this.built.dispose()
    }
    const bare = { ...display, parts: [], context: [] } as unknown as StudioOutputs
    this.built = buildScene(bare, { keepPlaneHalf: this.planeHalf, hiddenPlanes: this.vis.hiddenPlanes, connectors: this.connectorsDrawn, sketchCentres: this.centresDrawn, images: this.images, model: this.modelBox() })
    this.scene.add(this.built.root)
    if (this.sketchMode) this.seeThrough(this.built.root, true)
    this.picker = null
    this.pickerStale = true
    this.applyLook()
    if (this.built.hasModel) this.planeHalf = this.built.stats.planeHalf
  }

  /** Every part of the manifest drawn now is drawn as listed, or its mesh failed: nothing more will arrive for it. */
  private complete(): boolean {
    const d = this.display
    if (d === null) return true
    const failed = (key: string) => this.meshes?.failed(key) ?? false
    return this.placed.complete(d.parts, failed) && this.contextParts.complete(d.context, failed)
  }

  /**
   * Where a manifest's meshes come from (the shell's PartsFeed, card I2.4). Each mesh that arrives adds the parts that
   * use it; the same source again changes nothing.
   */
  setMeshes(source: MeshSource | null): void {
    if (this.disposed || source === this.meshes) return
    this.dropMeshes()
    this.meshes = source
    this.dropMeshes = source === null ? () => {} : source.subscribe(() => this.meshesArrived())
    this.meshesArrived()
  }

  /** A mesh arrived (or failed): draw the parts that were waiting for it. */
  private meshesArrived(): void {
    if (this.disposed) return
    if (this.syncParts()) this.applyLook()
    if (this.provisional !== null && this.display !== null && this.complete()) {
      const fit = this.provisional.fit
      this.provisional = null
      this.buildBare(this.display)
      // the first fit took the manifest's boxes: fit the meshes, unless the person has moved the view since
      if (fit !== null && sameView(fit, this.view.state())) this.fit()
    }
    this.noteShown()
    this.report()
    if (this.complete()) this.requestRender()
    else this.requestLoadRender()
  }

  /**
   * A frame for parts that arrived while more are still to come: drawn once the gap after the last frame has passed
   * (see `nextLoadFrame`), so a load draws a few frames, not one per animation frame. In WebKit with a software GL,
   * each frame of a large model costs about a second of the main thread, and the mesh responses wait behind it: drawing
   * every frame made 600 meshes take 117 s, drawing none took 2 s (card I2.8). A frame asked for in any other way
   * (the camera, the selection, the last part arriving) is drawn at the next animation frame as ever.
   */
  private requestLoadRender(): void {
    if (this.pending || this.loadTimer || this.disposed) return
    const wait = this.nextLoadFrame - performance.now()
    if (wait <= 0) this.requestRender()
    else
      this.loadTimer = window.setTimeout(() => {
        this.loadTimer = 0
        this.requestRender()
      }, wait)
  }

  /** Bring the placed layers to the manifest drawn now (empty for full outputs). Returns whether a part was added or removed. */
  private syncParts(): boolean {
    const d = this.display
    const meshes = this.meshes ?? NO_MESHES
    const transparent = new Set(this.vis.transparent)
    const a = this.placed.sync(d?.parts ?? [], meshes, (p) => (transparent.has(p.id) ? sceneDraw.contextAlpha : 1))
    const b = this.contextParts.sync(d?.context ?? [], meshes, () => sceneDraw.contextAlpha)
    if (!a && !b) return false
    this.pickerStale = true
    // parts added while a sketch is open are see-through like the rest
    if (this.sketchMode) setSeeThrough(this.partsRoot, true)
    return true
  }

  /** Every part of the manifest is drawn (or its mesh failed): the hook now reports this manifest. */
  private noteShown(): void {
    const d = this.display
    if (d === null || this.built === null || this.provisional !== null || !this.complete()) return
    const transparent = new Set(this.vis.transparent)
    const ids = d.parts.filter((p) => !p.hidden && this.placed.objectOf(p.id) !== null).map((p) => p.id)
    const stats: SceneStats = { ...this.built.stats, parts: ids.length, visibleParts: ids.length, visiblePartIds: ids, partColors: {}, partSizes: {}, faces: 0, edges: 0, triangles: 0 }
    stats.hiddenParts = d.parts.filter((p) => p.hidden).length
    stats.transparentParts = ids.filter((id) => transparent.has(id)).length
    stats.context = this.contextParts.stats.parts
    for (const p of d.parts) {
      const m = this.placed.drawnMesh(p.id)
      if (!m) continue
      stats.partColors[p.id] = p.color.length >= 3 ? [p.color[0]!, p.color[1]!, p.color[2]!] : [...sceneColor.part]
      stats.partSizes[p.id] = this.placed.extentOf(p.id) ?? [0, 0, 0]
      stats.faces += m.mesh.faceRanges.length
      stats.edges += m.mesh.edges.length
      stats.triangles += m.mesh.indices.length / 3
    }
    this.shown = { stats, revision: d.revision }
  }

  /** The picker for what is drawn now: built again when the placed parts changed since the last pick. */
  private ensurePicker(): PickIndex | null {
    if (this.built === null || this.outputs === null) return null
    if (this.picker === null || this.pickerStale) {
      const built = this.built
      this.picker = this.display === null ? new PickIndex(this.outputs, built) : new PickIndex(this.display, { root: this.partsRoot, stats: built.stats, triads: built.triads, canvases: built.canvases, sketchCurves: built.sketchCurves })
      this.pickerStale = false
    }
    return this.picker
  }

  /**
   * The unpadded box round a manifest's model: the drawn parts' meshes where they sit, and the manifest's box of each
   * part not drawn yet, so the first fit and the planes take the whole model before its meshes arrive. Null for none.
   */
  private modelBox(): { lo: number[]; hi: number[] } | null {
    const d = this.display
    if (d === null) return null
    const lo = [Infinity, Infinity, Infinity]
    const hi = [-Infinity, -Infinity, -Infinity]
    const take = (a: readonly number[], b: readonly number[]) => {
      for (let k = 0; k < 3; k++) {
        lo[k] = Math.min(lo[k]!, a[k]!)
        hi[k] = Math.max(hi[k]!, b[k]!)
      }
    }
    const drawn = this.placed.rawBounds
    if (drawn) take(drawn.lo, drawn.hi)
    for (const p of d.parts) if (!p.hidden && this.placed.drawnMesh(p.id) === null) take(p.bbox[0], p.bbox[1])
    return Number.isFinite(lo[0]) ? { lo, hi } : null
  }

  /** The padded box round what is drawn (see scene.ts paddedBounds), or null when there is no model. */
  private modelBounds(): Bounds | null {
    if (this.built === null) return null
    if (this.display === null) return this.built.hasModel ? this.built.bounds : null
    const b = this.modelBox()
    return b === null ? null : paddedBounds(b.lo, b.hi)
  }

  /**
   * Where the canvases' pictures come from (card I12.5): `GET .../images/<blob>` for this tab, as the shell's function. A new
   * source (another tab) drops the textures of the old one and draws again; the same one changes nothing.
   */
  setImages(source: ImageFetcher | null): void {
    if (this.disposed || source === this.imageSource) return
    this.imageSource = source
    this.images?.dispose()
    this.images = source === null ? null : new TextureCache(source, () => this.picturesArrived())
    if (this.lastShown) this.setOutputs(this.lastShown.shown, this.lastShown.preview)
  }

  /** A picture was fetched (or failed): put it on its canvas and draw. */
  private picturesArrived(): void {
    if (this.disposed) return
    this.built?.refreshCanvases()
    this.report()
    this.requestRender()
  }

  /** K shows the mate connectors; so does a dialog's selection field that wants one, as the desktop shows what a dialog picks (card I10.3). */
  private connectorsOn(): boolean {
    return this.vis.connectors || (this.selection.pickFilter !== undefined && [...this.selection.pickFilter].includes('connector'))
  }

  /** A dialog's selection field that takes sketch geometry is active (FS-78): the centres of circles and arcs are drawn, since a pick of one stands for its centre. */
  private centresOn(): boolean {
    return this.selection.pickFilter !== undefined && [...this.selection.pickFilter].includes('sketch_line')
  }

  /** A field that wants a connector or sketch geometry became active or ended: draw the scene again when that changes whether the triads or the centres show. */
  private syncConnectors(): void {
    if (this.disposed || !this.lastShown || (this.connectorsOn() === this.connectorsDrawn && this.centresOn() === this.centresDrawn)) return
    this.setOutputs(this.lastShown.shown, this.lastShown.preview)
  }

  /** The tab's visibility settings changed (card I9.8): draw the model again by them. */
  setVisibility(vis: ViewState): void {
    if (this.disposed || vis === this.vis) return
    this.vis = vis
    this.syncSection()
    if (this.lastShown) this.setOutputs(this.lastShown.shown, this.lastShown.preview)
  }

  /**
   * Draw nothing: the tab on screen is not a Part Studio (`kind` says which), or its outputs have not arrived. No part,
   * plane or highlight of another tab stays. The next outputs are fitted afresh, and the planes' size is forgotten.
   */
  clear(kind: string | null = null): void {
    if (this.disposed) return
    if (this.built) {
      this.scene.remove(this.built.root)
      this.built.dispose()
      this.built = null
    }
    this.picker = null
    this.display = null
    this.provisional = null
    this.syncParts()
    this.shown = { stats: EMPTY_STATS, revision: null }
    this.lastShown = null
    this.highlighted = null
    this.planeHalf = null
    this.outputs = null
    this.fitted = false
    this.emptyFit = null
    this.emptyKind = kind
    this.previewNumber = null
    this.tinted = null
    this.manipulators.clear()
    this.requestRender()
  }

  fit(): void {
    if (!this.built) return
    this.view.fit(this.built.fitBounds)
    this.fits++
    this.fitted = true
    // an empty studio is fitted to the default box, but the first model that is drawn is fitted too (see autoFit)
    this.emptyFit = this.built.hasModel ? null : this.view.state()
    this.requestRender()
  }

  /** Look along a standard view and fit the model. */
  setStandardView(name: StandardView): void {
    // a standard view cannot keep a sketch square to its plane: the sketch goes to its 3D mode
    this.sketchMode?.leavePlanar()
    this.view.setBack(STANDARD_VIEWS[name])
    this.fit()
  }

  /** Look straight at the nearest face direction, or at the given outward normal, and fit the model. */
  normalTo(normal?: readonly [number, number, number]): void {
    if (this.sketchMode) {
      // in a sketch the cube's Normal to squares the view to the sketch plane
      this.sketchMode.normalTo()
      return
    }
    this.view.normalTo(normal)
    this.fit()
  }

  /** An arrow key: turn the view one step about the model's centre. Not in a sketch, where the arrows are the sketch's. */
  turnStep(h: number, v: number): boolean {
    if (this.sketchMode || !this.built) return false
    turnView(this.view, this.modelCentre(), h, v)
    this.requestRender()
    return true
  }

  /** Ctrl+Shift+arrow: pan a tenth of the view. Not in a sketch. */
  panStep(sx: number, sy: number): boolean {
    if (this.sketchMode || !this.built) return false
    panView(this.view, sx, sy)
    this.requestRender()
    return true
  }

  /**
   * N (the desktop's `_normal_key`): in a sketch, square the view to its plane. Otherwise look straight at `item` (the face,
   * plane or region under the mouse, or else the selected one) from the nearer side, the other side when pressed again;
   * with nothing, look from the opposite side. A curved face: nothing.
   */
  normalKey(item: SelectionItem | null): boolean {
    if (this.sketchMode) {
      this.sketchMode.normalTo()
      return true
    }
    const flat = item === null ? undefined : this.flatOf(item)
    if (flat === null) return true
    lookAlong(this.view, flat?.normal ?? null, flat?.anchor ?? null, flat?.axes ?? [])
    this.requestRender()
    return true
  }

  /** The normal, a point and the in-plane axes of a flat face, plane or region; null for a curved face; undefined for anything else. */
  private flatOf(item: SelectionItem): { normal: Vector3; anchor: Vector3; axes: Vector3[] } | null | undefined {
    const o = this.outputs
    if (o === null) return undefined
    const v = (t: readonly number[]) => new Vector3(t[0], t[1], t[2])
    if (item.kind === 'plane' && item.key !== null) {
      const p = DEFAULT_PLANES.find((d) => d.name === item.key) ?? o.planes[item.key]
      return p ? { normal: v(p.n), anchor: v(p.o), axes: [v(p.x)] } : undefined
    }
    if (item.kind === 'region') {
      const s = o.sketches.find((k) => k.id === item.part)
      const r = s?.regions[item.index]
      return s && r ? { normal: v(s.plane.normal), anchor: v(r.c), axes: [v(s.plane.xdir)] } : undefined
    }
    if (item.kind !== 'face') return undefined
    const mesh = this.partMesh(item.part)
    const range = mesh?.faceRanges[item.index]
    if (!mesh || !range) return undefined
    const corner = (k: number) => new Vector3(mesh.positions[3 * k], mesh.positions[3 * k + 1], mesh.positions[3 * k + 2])
    let normal: Vector3 | null = null
    const sum = new Vector3()
    let n = 0
    for (let t = range[0]; t < range[1]; t++) {
      const [a, b, c] = [corner(mesh.indices[3 * t]!), corner(mesh.indices[3 * t + 1]!), corner(mesh.indices[3 * t + 2]!)]
      sum.add(a).add(b).add(c)
      n += 3
      const tn = new Vector3().crossVectors(b.clone().sub(a), c.clone().sub(a))
      if (tn.length() < 1e-12) continue
      tn.normalize()
      if (normal === null) normal = tn
      else if (Math.abs(normal.dot(tn)) < 1 - 1e-4) return null
    }
    return normal === null ? null : { normal, anchor: sum.divideScalar(n), axes: [] }
  }

  /** A drawn part's mesh where it sits (a studio part or a Context body), or undefined. */
  private partMesh(id: string | null): PartMesh | undefined {
    const o = this.outputs
    if (o === null || id === null) return undefined
    if (this.display !== null) return this.placedPart({ id })[0]?.mesh
    const full = o as StudioOutputs
    return (full.parts.find((p) => p.id === id) ?? full.context.find((p) => p.id === id))?.mesh ?? undefined
  }

  modelCentre(): Vector3 {
    const b = this.modelBounds() ?? this.built?.bounds
    return b ? new Vector3((b.lo[0] + b.hi[0]) / 2, (b.lo[1] + b.hi[1]) / 2, (b.lo[2] + b.hi[2]) / 2) : new Vector3()
  }

  /** The model point under a view position (CSS pixels from the top left): the nearest hit of a ray along the view. */
  pickPoint(x: number, y: number): Vector3 | null {
    if (!this.built) return null
    const ray = viewRay(this.view, x, y)
    const hits = [rayPoint(this.built.root, ray), rayPoint(this.partsRoot, ray)].filter((h): h is Vector3 => h !== null)
    return hits.sort((a, b) => a.distanceTo(ray.origin) - b.distanceTo(ray.origin))[0] ?? null
  }

  /**
   * What is under a view position for this pointer kind (see pick.ts), or null. Nothing is drawn by it and nothing is
   * kept: the pointer wiring (card I4.2) calls it, and so does the test hook `pickAt`.
   */
  pickAt(x: number, y: number, pointer: PickPointer, filter?: PickFilter): PickHit | null {
    const hit = this.ensurePicker()?.pick(this.view, x, y, pointer, filter) ?? null
    // what the section cuts away is not there to pick: a hit on the cut side is a miss
    if (hit !== null && this.section !== null && 'point' in hit && this.section.distanceToPoint(new Vector3(...(hit.point as [number, number, number]))) < -1e-6) return null
    return hit
  }

  /**
   * Section view (the tab's `section` state): turned on, it cuts through the middle of the model's box, square to the world
   * axis the view looks most nearly along, and keeps the side away from the eye; Flip keeps the other. Turned off it clears.
   */
  private syncSection(): void {
    const want = this.vis.section
    if (want === null) {
      if (this.sectionBase !== null) {
        this.sectionBase = null
        this.setSection(null)
      }
      return
    }
    if (this.sectionBase === null) {
      const b = this.modelBounds()
      if (b === null) return
      const back = this.view.axes().back
      const k = [back.x, back.y, back.z].reduce((best, v, i, a) => (Math.abs(v) > Math.abs(a[best]!) ? i : best), 0)
      const normal: [number, number, number] = [0, 0, 0]
      normal[k] = [back.x, back.y, back.z][k]! > 0 ? -1 : 1
      this.sectionBase = { normal, at: normal[k]! * ((b.lo[k]! + b.hi[k]!) / 2) }
    }
    const base = this.sectionBase
    const sign = want.flip ? -1 : 1
    this.setSection({ normal: [base.normal[0] * sign, base.normal[1] * sign, base.normal[2] * sign], at: base.at * sign })
  }

  /**
   * Cut the model with a plane (card I5.3): the renderer clips what lies where `normal` . p < `at`, over every placed part, so a
   * Repeated part is cut where it sits (the clip is in world space; each copy's own placement is in its matrix). Null ends it.
   */
  setSection(plane: SectionPlane | null): void {
    if (this.disposed) return
    this.section = plane === null ? null : new Plane(new Vector3(...plane.normal).normalize(), -plane.at / Math.hypot(...plane.normal))
    this.renderer.clippingPlanes = this.section === null ? [] : [this.section]
    this.report()
    this.requestRender()
  }

  private canvasScreens(): CanvasScreen[] {
    const pictured = new Set(this.built?.canvasPictures() ?? [])
    const blobOf = (id: string): string => this.outputs?.canvases.find((o) => o.id === id)?.blob ?? ''
    return (this.built?.canvases ?? []).map((c) => ({ id: c.id, ...this.view.project([c.origin.x, c.origin.y, c.origin.z]), inside: this.view.project(c.origin.clone().addScaledVector(c.x, c.width / 4).addScaledVector(c.y, c.height / 4).toArray()), pictured: pictured.has(c.id), error: this.images?.failure(blobOf(c.id)) ?? null }))
  }

  private canvasFrames(): CanvasFrame[] {
    const previewed = new Set((this.built?.canvasesPreviewed ?? []).map((c) => c.id))
    return (this.built?.canvasesDrawn ?? []).map((c) => ({ id: c.id, preview: previewed.has(c.id), width: c.width, height: c.height, xdir: [c.x.x, c.x.y, c.x.z], at: (u, v) => endOnScreen(c, this.view, { u, v }) }))
  }

  /**
   * What the ruler of Calibrate (card I12.6) measures on and draws over. The canvas it works on is the one being edited: the
   * dialog's preview canvas (the one that differs from the committed model), else the drawn canvas of the feature being edited.
   */
  rulerHost(editing: string | null): RulerView | null {
    if (this.disposed) return null
    return {
      pointer: this.pointer,
      view: this.view,
      canvas: () => this.built?.canvasesPreviewed[0] ?? (editing === null ? null : (this.built?.canvasesDrawn.find((c) => c.id === editing) ?? null)),
      element: this.canvas.parentElement ?? document.body,
      surface: this.canvas,
      onFrame: (fn) => {
        this.frameListeners.add(fn)
        return () => this.frameListeners.delete(fn)
      },
      requestRender: () => this.requestRender(),
    }
  }

  /** Where a point of each drawn sketch curve is on screen; none while a sketch is open (they are not drawn then). */
  private sketchCurveScreens(): SketchCurveScreen[] {
    if (this.sketchMode) return []
    return (this.built?.sketchCurves ?? []).flatMap((c) => c.marks.map((m) => ({ sketch: c.sketch, id: m.id, construction: m.construction, ...this.view.project(m.at) })))
  }

  private connectorScreens(): ConnectorScreen[] {
    return (this.built?.triads ?? []).filter((t) => t.kind === 'connector').map((t) => ({ id: t.id, ...this.view.project(t.o) }))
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
    if (this.loadTimer) {
      clearTimeout(this.loadTimer)
      this.loadTimer = 0
    }
    const started = performance.now()
    this.view.apply()
    this.sketchMode?.update()
    // the eye sits 12 depth radii from the target and the slab starts 2 from the eye: 4 toward it is well inside
    this.built?.update(this.view.width, this.view.height, this.view.scale, { back: this.view.axes().back, reach: this.view.depthRadius * 4 })
    this.measure.update(this.view.width, this.view.height, this.view.scale)
    this.placed.update(this.view.width, this.view.height)
    this.contextParts.update(this.view.width, this.view.height)
    this.manipulators.update()
    this.renderer.render(this.scene, this.view.camera)
    const done = performance.now()
    this.nextLoadFrame = done + Math.max(LOAD_FRAME_GAP_MS, LOAD_FRAME_GAP_FACTOR * (done - started))
    this.frames++
    for (const fn of [...this.frameListeners]) fn()
    this.report()
  }

  private report(): void {
    window.__freeshapeViewport = {
      ...this.shown.stats,
      revision: this.shown.revision,
      camera: this.view.state(),
      frames: this.frames,
      highlightedPart: this.highlighted,
      emptyKind: this.emptyKind,
      preview: this.previewNumber,
      tintedFeature: this.tinted?.feature ?? null,
      tintedParts: this.tinted?.parts ?? 0,
      selection: {
        count: this.selection.getState().items.length,
        items: this.selection.getState().items.map(reportItem),
        multi: this.selection.getState().multi,
        aimed: this.selection.getAimed() ? reportItem(this.selection.getAimed()!) : null,
        looks: this.looks,
      },
      sketch: this.sketchMode?.report() ?? null,
      measureLine: this.measure.ends,
      pickAt: (x, y, pointer, filter) => this.pickAt(x, y, pointer, filter),
      connectorScreens: () => this.connectorScreens(),
      sketchCurveScreens: () => this.sketchCurveScreens(),
      canvasScreens: () => this.canvasScreens(),
      canvasFrames: () => this.canvasFrames(),
      boxHits: (x0, y0, x1, y1) => this.boxHits({ x0, y0, x1, y1 }, this.selection.pickFilter).map(reportItem),
      modelBounds: () => {
        const b = this.modelBounds()
        return b === null ? null : { lo: [...b.lo], hi: [...b.hi] }
      },
      sectionKept: this.section === null ? null : this.placed.keptBy(this.section),
      setSection: (plane) => this.setSection(plane),
    }
  }

  dispose(): void {
    this.disposed = true
    this.dropSnapshot()
    this.sketchMode?.dispose()
    this.sketchMode = null
    this.unsubscribe()
    this.pointer.dispose()
    this.manipulators.dispose()
    this.overlay.dispose()
    if (this.pending) cancelAnimationFrame(this.pending)
    if (this.loadTimer) clearTimeout(this.loadTimer)
    if (this.built) {
      this.scene.remove(this.built.root)
      this.built.dispose()
      this.built = null
    }
    this.dropMeshes()
    this.placed.dispose()
    this.contextParts.dispose()
    this.images?.dispose()
    this.measure.dispose()
    this.renderer.dispose()
    delete window.__freeshapeViewport
  }
}

/** A mesh source with nothing in it: what the placed layers read before the shell gives one. */
const NO_MESHES: MeshSource = { get: () => undefined, failed: () => false, subscribe: () => () => {} }

/** Whether `o` is a display manifest (card I2.4): its parts name their meshes by key. Full outputs carry the meshes. */
export function isDisplay(o: StudioOutputs | StudioDisplay): o is StudioDisplay {
  return o.parts.every((p) => typeof p.mesh === 'string') && o.context.every((p) => typeof p.mesh === 'string')
}
