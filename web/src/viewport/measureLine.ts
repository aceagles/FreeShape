import { BufferGeometry, Float32BufferAttribute, Group, Points, PointsMaterial } from 'three'
import { LineMaterial } from 'three/addons/lines/LineMaterial.js'
import { LineSegments2 } from 'three/addons/lines/LineSegments2.js'
import { LineSegmentsGeometry } from 'three/addons/lines/LineSegmentsGeometry.js'
import { sceneColor, sceneDraw } from '../theme/tokens'
import { rgb } from './colors'

type Point3 = readonly [number, number, number]
/** The two measured points of a distance, in model mm. */
export type MeasureEnds = readonly [Point3, Point3]

/**
 * The desktop's colour as these materials need it. Both encode their output to sRGB, which would lighten a value that is
 * already sRGB (measured on a screenshot: 237, 115, 26 came out as 247, 179, 89), so it goes in as linear.
 */
const MEASURE_COLOUR = () => rgb(sceneColor.measure).convertSRGBToLinear()

/**
 * The line of a measured distance (card F38), as the desktop draws it (freeshape/ui/viewport.py, "measured distance"):
 * orange, dashed, over everything, with a square dot at each end. One object for the life of a view; `set` moves or hides
 * it. The dashes keep their length on screen: `update` is called before each frame with the view's size and scale.
 */
export class MeasureLine {
  readonly group = new Group()
  private readonly lineGeo = new LineSegmentsGeometry()
  private readonly lineMat = new LineMaterial({ linewidth: sceneDraw.measureWidth, dashed: true, dashSize: sceneDraw.measureDash, gapSize: sceneDraw.measureDash, depthTest: false, depthWrite: false })
  private readonly line: LineSegments2
  private readonly dotGeo = new BufferGeometry()
  private readonly dotMat = new PointsMaterial({ color: MEASURE_COLOUR(), size: sceneDraw.measureDot, sizeAttenuation: false, depthTest: false, depthWrite: false })
  private current: MeasureEnds | null = null

  constructor() {
    this.group.name = 'measure-line'
    this.group.visible = false
    this.lineMat.color.copy(MEASURE_COLOUR())
    this.line = new LineSegments2(this.lineGeo, this.lineMat)
    this.line.frustumCulled = false
    this.line.renderOrder = 10
    const dots = new Points(this.dotGeo, this.dotMat)
    dots.frustumCulled = false
    dots.renderOrder = 11
    this.group.add(this.line, dots)
  }

  /** The ends drawn now, or null. */
  get ends(): MeasureEnds | null {
    return this.current
  }

  /** Draw the line between `ends`, or nothing for null. */
  set(ends: MeasureEnds | null): void {
    this.current = ends === null ? null : [[...ends[0]], [...ends[1]]] as unknown as MeasureEnds
    this.group.visible = ends !== null
    if (ends === null) return
    const flat = [...ends[0], ...ends[1]]
    this.lineGeo.setPositions(flat)
    this.line.computeLineDistances()
    this.dotGeo.setAttribute('position', new Float32BufferAttribute(flat, 3))
  }

  /** Before a frame: the view's size in CSS pixels and its scale in mm per pixel. */
  update(width: number, height: number, scale: number): void {
    this.lineMat.resolution.set(width, height)
    this.lineMat.dashScale = scale > 0 ? 1 / scale : 1
  }

  dispose(): void {
    this.lineGeo.dispose()
    this.lineMat.dispose()
    this.dotGeo.dispose()
    this.dotMat.dispose()
  }
}
