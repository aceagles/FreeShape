import { useEffect, useRef, useState } from 'react'
import type { ViewContextEvent } from '../selection/aimCommit'
import { SelectionStore } from '../selection/store'
import { useMode } from '../shell/mode'
import type { SketchStore } from '../sketch/store'
import type { StudioModel } from '../wire'
import { ViewportController } from './controller'
import type { PreviewLook } from './controller'
import type { ImageFetcher } from './canvases'
import type { MeshSource } from './placedParts'
import type { OtherLook } from './looks'
import type { MeasureEnds } from './measureLine'
import { ViewCube } from './ViewCube'
import type { SectionControl } from './ViewCube'
import { registerView } from './viewCommands'
import { notDrawnText } from './notDrawn'
import type { ViewState } from './visibility'
import './viewport.css'

const NO_OTHERS: readonly OtherLook[] = []

/**
 * The 3D view of a Part Studio. Fills its parent; draws `outputs` and redraws when they change (a new revision
 * arrives as new outputs), with `selection` drawn on it. The controller's pointer module (src/input) navigates; the view cube is the control for standard views.
 */
export function Viewport({
  outputs,
  meshes = null,
  selection,
  tabKind = 'studio',
  preview = null,
  sketch = null,
  visibility,
  images = null,
  measureLine = null,
  onContext,
  others,
  section,
}: {
  outputs: StudioModel | null
  /** Where a display manifest's meshes come from (card I2.4); the view adds each part as its mesh arrives. */
  meshes?: MeshSource | null
  selection?: SelectionStore
  tabKind?: string | null
  preview?: PreviewLook | null
  /** The open sketch (I7.7), drawn over the model while it is open in this view. */
  sketch?: SketchStore | null
  /** The tab's visibility settings (P, Shift+P, Shift+I, Shift+T), card I9.8. */
  visibility?: ViewState
  /** Where the canvases' pictures come from (card I12.5): this tab's `GET .../images/<blob>`; null draws none. Keep it the same function while the tab is. */
  images?: ImageFetcher | null
  /** The two measured points of the selection's distance (card F38): a line is drawn between them. null draws none. */
  measureLine?: MeasureEnds | null
  /** Desktop mode: a right click on the view, or in the open sketch (card I9.10). */
  onContext?: (e: ViewContextEvent) => void
  /** What other people in the Workspace have selected, in their colours (card I3.6): drawn under one's own selection. */
  others?: readonly OtherLook[]
  /** Section view and Flip section on the view cube's menu (the tablet's way to them). */
  section?: SectionControl
}) {
  // a viewport mounted on its own keeps its own selection; the shell passes the one it shares with the chip and the Parts list
  const [own] = useState(() => new SelectionStore())
  const store = selection ?? own
  // a tab that is not a Part Studio draws nothing of its own and none of another tab's
  const message = tabKind !== null && tabKind !== 'studio' ? notDrawnText(tabKind) : null
  const host = useRef<HTMLDivElement>(null)
  const canvas = useRef<HTMLCanvasElement>(null)
  const controller = useRef<ViewportController | null>(null)
  const [failed, setFailed] = useState<string | null>(null)
  const previewNumber = preview?.number ?? null
  const previewFeature = preview?.feature ?? null
  const previewGhost = preview?.ghost ?? null

  useEffect(() => {
    const el = host.current
    const cv = canvas.current
    if (!el || !cv) return
    let c: ViewportController
    try {
      c = new ViewportController(cv, store)
    } catch (e) {
      // eslint-disable-next-line react-hooks/set-state-in-effect
      setFailed(e instanceof Error ? e.message : 'WebGL is not available')
      return
    }
    controller.current = c
    const unregister = registerView(c)
    const size = () => c.resize(el.clientWidth, el.clientHeight)
    size()
    const ro = new ResizeObserver(size)
    ro.observe(el)
    return () => {
      unregister()
      ro.disconnect()
      c.dispose()
      controller.current = null
    }
  }, [store])

  // before the outputs: the first model's canvases fetch their pictures from here
  useEffect(() => {
    controller.current?.setImages(images)
  }, [images, store, failed])

  // before the outputs: a manifest's parts are drawn from these meshes
  useEffect(() => {
    controller.current?.setMeshes(meshes)
  }, [meshes, store, failed])

  // before the outputs: the first model is drawn by these settings
  useEffect(() => {
    if (visibility) controller.current?.setVisibility(visibility)
  }, [visibility, store, failed])

  useEffect(() => {
    if (outputs) controller.current?.setOutputs(outputs, previewNumber === null ? null : { number: previewNumber, feature: previewFeature!, ghost: previewGhost })
    else controller.current?.clear(message === null ? null : tabKind)
  }, [outputs, previewNumber, previewFeature, previewGhost, message, tabKind, failed])

  useEffect(() => {
    controller.current?.setMeasureLine(measureLine)
  }, [measureLine, store, failed])

  // after the outputs: a rebuilt scene draws them too
  useEffect(() => {
    controller.current?.setOthers(others ?? NO_OTHERS)
  }, [others, store, failed])

  // Desktop mode (I9.9): the mouse selects as on the desktop (click toggles, box select, count badge)
  const desktop = useMode() === 'desktop'
  useEffect(() => {
    controller.current?.setDesktop(desktop)
  }, [desktop, store, failed])

  // the shell's menu for a right click: held in a ref, so the handler it reads is the latest without re-wiring the view
  const contextRef = useRef(onContext)
  useEffect(() => {
    contextRef.current = onContext
  })
  useEffect(() => {
    controller.current?.setContextHandler((e) => contextRef.current?.(e))
  }, [store, failed])

  // sketch mode follows the store that has the sketch open (after the controller exists: the effect above runs first)
  useEffect(() => {
    controller.current?.setSketch(sketch)
    // no cleanup that sets null: a re-run with the same sketch must not leave and re-enter sketch mode (the controller's own dispose ends it)
  }, [sketch, store, failed])

  return (
    <div ref={host} className="viewport" data-testid="viewport">
      <canvas ref={canvas} className="viewport-canvas" />
      {message === null && (
        <div className="viewport-cube-slot">
          <ViewCube onView={(n) => controller.current?.setStandardView(n)} onNormalTo={() => controller.current?.normalTo()} section={section} />
        </div>
      )}
      {message !== null && (
        <p className="viewport-empty" data-testid="viewport-empty">
          {message}
        </p>
      )}
      {failed && <p className="viewport-error">The 3D view could not start: {failed}</p>}
    </div>
  )
}
