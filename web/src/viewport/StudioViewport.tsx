import type { ViewContextEvent } from '../selection/aimCommit'
import type { SelectionStore } from '../selection/store'
import type { SketchStore } from '../sketch/store'
import type { StudioModel } from '../wire'
import type { PreviewLook } from './controller'
import type { ImageFetcher } from './canvases'
import type { MeshSource } from './placedParts'
import type { OtherLook } from './looks'
import type { MeasureEnds } from './measureLine'
import { Viewport } from './Viewport'
import type { ViewState } from './visibility'
import type { SectionControl } from './ViewCube'

/**
 * The viewport for the shell's current tab: draws the outputs the shell loaded (see useStudioOutputs), and draws
 * again whenever they change. A tab that is not a Part Studio (an Assembly) draws nothing and says so. `selection` is the store the view draws and picks for (see `ShellApi.selection`).
 */
export function StudioViewport({
  outputs,
  meshes = null,
  selection,
  tabKind = 'studio',
  preview = null,
  sketch = null,
  visibility,
  images,
  measureLine,
  onContext,
  others,
  section,
}: {
  outputs: StudioModel | null
  /** Where a display manifest's meshes come from (card I2.4): each part is drawn when its mesh arrives. */
  meshes?: MeshSource | null
  selection?: SelectionStore
  tabKind?: string | null
  preview?: PreviewLook | null
  sketch?: SketchStore | null
  visibility?: ViewState
  /** Where the canvases' pictures come from (card I12.5). */
  images?: ImageFetcher | null
  /** The two measured points of the selection's distance (card F38). */
  measureLine?: MeasureEnds | null
  /** Desktop mode: a right click on the view (card I9.10). */
  onContext?: (e: ViewContextEvent) => void
  /** What other people have selected, in their colours (card I3.6). */
  others?: readonly OtherLook[]
  section?: SectionControl
}) {
  return <Viewport outputs={outputs} meshes={meshes} selection={selection} tabKind={tabKind} preview={preview} sketch={sketch} visibility={visibility} images={images} measureLine={measureLine} onContext={onContext} others={others} section={section} />
}
