import type { DrawingOutputs, SheetItem, SheetPoint } from '../wire'
import { FIT_TOP, fitCamera, LAYER_COLOUR, LAYER_PEN, ownerAt, ownerBoxes, panCamera, SELECTED_COLOUR, toPaper, toScreen, ZOOM_IN, ZOOM_OUT, zoomCamera } from './sheet'
import type { PaperBox, SheetCamera } from './sheet'
import { SheetGestures } from './sheetGestures'
import { DIM_TYPES } from './tools/dimension'
import type { Ghost, Mark, Paper, PenTool } from './tools/types'

/** What `window.__freeshapeSheet` reports, for tests that look at the page from outside. */
export interface SheetReport {
  tab: string | null
  /** Revision of the outputs on screen; null before the first. */
  revision: number | null
  /** [width, height] of the sheet, mm. */
  paper: SheetPoint | null
  /** Each owner's item count, in drawing order; owner null is the border and title block. */
  counts: { owner: string | null; items: number }[]
  camera: SheetCamera
  /** The zoom (pixels per mm) that fits the whole sheet. */
  fitK: number
  selected: string | null
  /** The drawing tool that is on (a strip id such as `base:front`), or null. */
  tool: string | null
  /** What the pen is aiming at, or null: where a lift would act and what it would do. */
  ghost: Ghost | null
  /** A view being dragged and how far (mm), or null. */
  dragging: { owner: string; delta: Paper } | null
  frames: number
  /** The middle of an owner's items on screen (CSS pixels from the view's top left), or null when it has none. */
  screenOf(owner: string): { x: number; y: number } | null
  /** What the tool that is on lights up (card I4.8). */
  marks: readonly Mark[]
  /** A view's snap data on screen (card I4.8): its corners and hole centres, and its circles (centre and radius in pixels); null for no such view. */
  snapOf(view: string): { points: { x: number; y: number; centre: boolean }[]; circles: { x: number; y: number; r: number }[] } | null
  /** The texts of an owner's items, in order (card I4.8). */
  texts(owner: string): string[]
  /** The corners of an owner's items on screen (CSS pixels from the view's top left; y down), or null when it has none. */
  screenBox(owner: string): { x0: number; y0: number; x1: number; y1: number } | null
}

declare global {
  interface Window {
    __freeshapeSheet?: SheetReport
  }
}

/** A tap within this many pixels of an owner's items picks it. */
const PICK_PX = 10
const BACKGROUND = 'rgb(236,238,241)'
/** Where a Drag handle sits from the top right corner of its view's box, pixels (right and up), kept this far inside the sheet view. */
const HANDLE_OFFSET = 30
const HANDLE_EDGE = 28
/** Where a dimension's text handle sits from the right end of its text, pixels (right and down). */
const TEXT_HANDLE = [20, 36] as const
export interface HandleSpot {
  owner: string
  x: number
  y: number
  /** What the handle moves: a view, or a dimension's text (card I4.8). */
  kind: 'view' | 'text'
}
/** A drag in progress: the owner, how far (mm) and whether only its text moves (a dimension's, card I4.8). */
type Drag = { owner: string; delta: Paper; textOnly?: boolean }
/** The desktop's hover colour (drawing_ui HOVER): what a lift of the pen would pick. */
const HOVER_COLOUR = 'rgb(240,138,36)'
/** Text is about this wide per character, a fraction of its height (as sheet.ts estimates it). */
const TEXT_CHAR_W = 0.62
/** Cap height and descent of the sans-serif face as a fraction of its em (Arial's), to put text where the desktop does. */
const CAP_EM = 0.716
const DESCENT_EM = 0.212

/**
 * The 2D sheet viewer of a Drawing tab (card I4.2): paints the outputs' items on a canvas, pans and zooms by
 * SheetGestures, and picks an owner on a tap. The React component (SheetView) owns one and hands it outputs.
 */
export class SheetController {
  private outputs: DrawingOutputs | null = null
  private boxes = new Map<string, PaperBox>()
  private camera: SheetCamera = { cx: 0, cy: 0, k: 1 }
  /** True until the user pans or zooms: a resize then fits the sheet again. */
  private fitted = true
  private selected: string | null = null
  private width = 1
  private height = 1
  private frames = 0
  private pending = 0
  private readonly gestures: SheetGestures
  private readonly ctx: CanvasRenderingContext2D
  private pen: PenTool | null = null
  private toolId: string | null = null
  /** A view dragged by its handle (a finger), drawn where it is going before the engine has moved it. */
  private handleDrag: Drag | null = null
  private spot: HandleSpot | null = null

  constructor(
    private readonly canvas: HTMLCanvasElement,
    private readonly onSelect: (owner: string | null) => void,
    private readonly onHandle: (spot: HandleSpot | null) => void = () => undefined,
    /** Called after the pen has done something with the tool that is on, so the host can read its hint and options again. */
    private readonly onPen: () => void = () => undefined,
  ) {
    const ctx = canvas.getContext('2d')
    if (!ctx) throw new Error('the 2D canvas is not available')
    this.ctx = ctx
    this.gestures = new SheetGestures(canvas, {
      pan: (dx, dy) => this.move(panCamera(this.camera, dx, dy)),
      zoom: (f, x, y) => this.move(zoomCamera(this.camera, this.width, this.height, x, y, f, this.fitK() * ZOOM_OUT, this.fitK() * ZOOM_IN)),
      tap: (x, y) => this.tap(x, y),
      doubleTap: () => this.fit(),
      pen: {
        active: () => this.pen !== null,
        down: (x, y) => this.penDo('down', x, y),
        move: (x, y) => this.penDo('move', x, y),
        up: (x, y) => this.penDo('up', x, y),
        cancel: () => {
          this.pen?.cancel()
          this.request()
          this.onPen()
        },
      },
    })
    this.report()
  }

  resize(w: number, h: number): void {
    this.width = Math.max(1, w)
    this.height = Math.max(1, h)
    if (this.fitted && this.outputs) this.camera = fitCamera(this.outputs.paper, this.width, this.height, FIT_TOP)
    this.request()
  }

  /** New outputs: another tab's are fitted afresh, the same tab's keep the camera. A selected owner that is gone is let go. */
  setOutputs(out: DrawingOutputs | null): void {
    const fresh = out === null || this.outputs === null || out.tab !== this.outputs.tab
    this.outputs = out
    this.boxes = out ? ownerBoxes(out.groups) : new Map()
    if (out && fresh) {
      this.fitted = true
      this.camera = fitCamera(out.paper, this.width, this.height, FIT_TOP)
    }
    if (this.selected !== null && !this.boxes.has(this.selected)) this.select(null)
    this.request()
  }

  /** The drawing tool that takes the pen, or null for none (Select). `id` is its strip id, for the test report. */
  setPenTool(tool: PenTool | null, id: string | null): void {
    this.pen?.cancel()
    this.pen = tool
    this.toolId = id
    this.request()
    this.onPen()
  }

  /** Paint again: the tool that is on changed outside the pen (a choice tapped). */
  redraw(): void {
    this.request()
  }

  /** The paper box of an owner's items, or null. */
  boxOf(owner: string): PaperBox | null {
    return this.boxes.get(owner) ?? null
  }

  /** The view (not an annotation) under paper point `p`, within the pick distance, or null. */
  viewAt(p: Paper): string | null {
    const views = new Map<string, PaperBox>()
    for (const v of this.outputs?.views ?? []) {
      const b = this.boxes.get(v.id)
      if (b) views.set(v.id, b)
    }
    return ownerAt(views, p, PICK_PX / this.camera.k)
  }

  /** The zoom, pixels per mm. */
  get scale(): number {
    return this.camera.k
  }

  /** Draw a view as if it were moved by `delta` mm (a handle drag in progress); null for none. */
  setHandleDrag(drag: Drag | null): void {
    this.handleDrag = drag
    this.request()
  }

  private penDo(phase: 'down' | 'move' | 'up', x: number, y: number): void {
    const p = toPaper(this.camera, this.width, this.height, x, y)
    this.pen?.[phase](p)
    this.request()
    this.onPen()
  }

  /** Select an owner (null: none), as a tap does. */
  select(owner: string | null): void {
    if (owner === this.selected) return
    this.selected = owner
    this.onSelect(owner)
    this.request()
  }

  fit(): void {
    if (!this.outputs) return
    this.fitted = true
    this.camera = fitCamera(this.outputs.paper, this.width, this.height, FIT_TOP)
    this.request()
  }

  dispose(): void {
    this.gestures.dispose()
    if (this.pending) cancelAnimationFrame(this.pending)
    this.pending = 0
    delete window.__freeshapeSheet
  }

  private fitK(): number {
    return this.outputs ? fitCamera(this.outputs.paper, this.width, this.height, FIT_TOP).k : 1
  }

  private move(cam: SheetCamera): void {
    this.fitted = false
    this.camera = cam
    this.request()
  }

  private tap(x: number, y: number): void {
    const p = toPaper(this.camera, this.width, this.height, x, y)
    this.select(ownerAt(this.boxes, p, PICK_PX / this.camera.k))
  }

  private request(): void {
    if (this.pending) return
    this.pending = requestAnimationFrame(() => {
      this.pending = 0
      this.paint()
    })
  }

  private paint(): void {
    const dpr = window.devicePixelRatio || 1
    const W = Math.round(this.width * dpr)
    const H = Math.round(this.height * dpr)
    if (this.canvas.width !== W || this.canvas.height !== H) {
      this.canvas.width = W
      this.canvas.height = H
    }
    const c = this.ctx
    c.setTransform(dpr, 0, 0, dpr, 0, 0)
    c.fillStyle = BACKGROUND
    c.fillRect(0, 0, this.width, this.height)
    const out = this.outputs
    if (out) {
      const [x0, y0] = toScreen(this.camera, this.width, this.height, [0, out.paper[1]])
      c.fillStyle = 'white'
      c.fillRect(x0, y0, out.paper[0] * this.camera.k, out.paper[1] * this.camera.k)
      const drag: Drag | null = this.pen?.drag() ?? this.handleDrag
      for (const g of out.groups) {
        const sel = g.owner !== null && g.owner === this.selected
        const moved = drag !== null && g.owner === drag.owner
        for (const it of g.items) {
          this.shift = moved && (drag.textOnly !== true || it.kind === 'text') ? drag.delta : [0, 0]
          this.item(it, sel)
        }
      }
      this.shift = [0, 0]
      const ghost = this.pen?.ghost()
      if (ghost) this.paintGhost(ghost)
      // over the ghost's cross, so the target under the pen shows in the hover colour
      for (const m of this.pen?.marks?.() ?? []) this.paintMark(m)
    }
    this.placeHandle()
    this.frames++
    this.report()
  }

  /** The offset (mm) the item being drawn is shifted by: a view that is being dragged. */
  private shift: Paper = [0, 0]

  private paintGhost(g: Ghost): void {
    const c = this.ctx
    const S = (p: Paper) => toScreen(this.camera, this.width, this.height, [p[0], p[1]])
    const [x, y] = S(g.at)
    c.save()
    c.strokeStyle = SELECTED_COLOUR
    c.fillStyle = SELECTED_COLOUR
    c.lineWidth = 2
    c.setLineDash([])
    if (g.from) {
      const [fx, fy] = S(g.from)
      c.setLineDash([6, 5])
      c.beginPath()
      c.moveTo(fx, fy)
      c.lineTo(x, y)
      c.stroke()
      c.setLineDash([])
    }
    for (const [a, b] of g.lines ?? []) {
      const [ax, ay] = S(a)
      const [bx, by] = S(b)
      c.beginPath()
      c.moveTo(ax, ay)
      c.lineTo(bx, by)
      c.stroke()
    }
    for (const ring of g.circles ?? []) {
      const [cx, cy] = S(ring.c)
      c.setLineDash([6, 5])
      c.beginPath()
      c.arc(cx, cy, ring.r * this.camera.k, 0, Math.PI * 2)
      c.stroke()
      c.setLineDash([])
    }
    c.beginPath()
    c.moveTo(x - 14, y)
    c.lineTo(x + 14, y)
    c.moveTo(x, y - 14)
    c.lineTo(x, y + 14)
    c.stroke()
    c.beginPath()
    c.arc(x, y, 7, 0, Math.PI * 2)
    c.stroke()
    if (g.label === '') {
      c.restore()
      return
    }
    c.font = '600 13px system-ui, sans-serif'
    const w = c.measureText(g.label).width + 16
    // the label sits right of the mark, or left of it at the view's right edge
    const lx = x + 18 + w > this.width ? x - 18 - w : x + 18
    const ly = Math.max(4, Math.min(this.height - 28, y - 14))
    c.fillStyle = 'white'
    c.fillRect(lx, ly, w, 24)
    c.strokeRect(lx, ly, w, 24)
    c.fillStyle = SELECTED_COLOUR
    c.textBaseline = 'middle'
    c.fillText(g.label, lx + 8, ly + 12)
    c.restore()
  }

  /** Light up a picked end (accent) or the target under the pen (the desktop's hover orange), drawing_ui `_draw_pick`. */
  private paintMark(m: Mark): void {
    const c = this.ctx
    const S = (p: Paper) => toScreen(this.camera, this.width, this.height, [p[0], p[1]])
    const colour = m.state === 'picked' ? SELECTED_COLOUR : HOVER_COLOUR
    c.save()
    c.strokeStyle = colour
    c.setLineDash([])
    c.lineCap = 'round'
    if (m.kind === 'point') {
      const [x, y] = S(m.at)
      const r = 7
      c.lineWidth = 2
      c.fillStyle = m.state === 'picked' ? 'rgba(31,111,209,0.25)' : 'rgba(240,138,36,0.25)'
      c.beginPath()
      if (m.centre) {
        c.arc(x, y, r, 0, Math.PI * 2)
        c.moveTo(x - r * 1.6, y)
        c.lineTo(x + r * 1.6, y)
        c.moveTo(x, y - r * 1.6)
        c.lineTo(x, y + r * 1.6)
      } else c.rect(x - r, y - r, 2 * r, 2 * r)
      c.fill()
      c.stroke()
    } else if (m.kind === 'line') {
      const [a, b] = [S(m.a), S(m.b)]
      c.lineWidth = 4
      c.beginPath()
      c.moveTo(a[0], a[1])
      c.lineTo(b[0], b[1])
      c.stroke()
    } else {
      const [x, y] = S(m.c)
      c.lineWidth = 4
      c.beginPath()
      c.arc(x, y, Math.max(m.r * this.camera.k, 2), 0, Math.PI * 2)
      c.stroke()
    }
    c.restore()
  }

  /** The selected dimension, when it is one, and the paper point its text is drawn at (the first text item). */
  private selectedDimension(): { owner: string; at: Paper; width: number } | null {
    const sel = this.selected
    const out = this.outputs
    if (sel === null || out === null || !out.annots.some((a) => a.id === sel && DIM_TYPES.includes(a.type))) return null
    const text = out.groups.find((g) => g.owner === sel)?.items.find((it) => it.kind === 'text')
    if (text?.kind !== 'text') return null
    return { owner: sel, at: text.at, width: Math.max(text.text.length, 1) * text.height * TEXT_CHAR_W }
  }

  /** Tell the host where the selected view's Drag handle goes (when a view is selected and no placing tool is on), if that changed. */
  private placeHandle(): void {
    let spot: HandleSpot | null = null
    const sel = this.selected
    const box = sel !== null && (this.toolId === null || this.toolId === 'move') && this.outputs?.views.some((v) => v.id === sel) ? this.boxes.get(sel) : undefined
    const clamp = (owner: string, x: number, y: number, kind: HandleSpot['kind']): HandleSpot => ({
      owner,
      kind,
      x: Math.round(Math.max(HANDLE_EDGE, Math.min(this.width - HANDLE_EDGE, x + HANDLE_OFFSET))),
      y: Math.round(Math.max(HANDLE_EDGE + 60, Math.min(this.height - HANDLE_EDGE, y - HANDLE_OFFSET))),
    })
    if (sel !== null && box) {
      const d = this.pen?.drag() ?? this.handleDrag
      const sh = d !== null && d.owner === sel ? d.delta : ([0, 0] as const)
      const [x, y] = toScreen(this.camera, this.width, this.height, [box[2] + sh[0], box[3] + sh[1]])
      spot = clamp(sel, x, y, 'view')
    }
    // a selected dimension's text has a handle just right of it, with Select or the Dimension tool on (card I4.8)
    const dim = this.toolId === null || this.toolId === 'dimension' ? this.selectedDimension() : null
    if (dim !== null) {
      const sh = this.handleDrag !== null && this.handleDrag.owner === dim.owner ? this.handleDrag.delta : ([0, 0] as const)
      const [x, y] = toScreen(this.camera, this.width, this.height, [dim.at[0] + sh[0] + dim.width / 2, dim.at[1] + sh[1]])
      // below and right of the text, clear of the dimension line above it and of the view it measures
      spot = clamp(dim.owner, x + TEXT_HANDLE[0] - HANDLE_OFFSET, y + TEXT_HANDLE[1] + HANDLE_OFFSET, 'text')
    }
    if (spot?.owner !== this.spot?.owner || spot?.x !== this.spot?.x || spot?.y !== this.spot?.y || spot?.kind !== this.spot?.kind) {
      this.spot = spot
      this.onHandle(spot)
    }
  }

  private item(it: SheetItem, selected: boolean): void {
    const c = this.ctx
    const k = this.camera.k
    const S = (p: SheetPoint) => toScreen(this.camera, this.width, this.height, [p[0] + this.shift[0], p[1] + this.shift[1]])
    const colour = selected ? SELECTED_COLOUR : (LAYER_COLOUR[it.layer] ?? 'black')
    if (it.kind === 'text') {
      if (!it.text) return
      const cap = it.height * k
      if (cap < 0.5) return
      const px = cap / CAP_EM
      const [x, y] = S(it.at)
      const dy = { bottom: -DESCENT_EM * px, middle: cap / 2, center: cap / 2, top: cap }[it.valign] ?? 0
      c.save()
      c.translate(x, y)
      c.rotate((-it.angle * Math.PI) / 180)
      c.font = `${px}px Arial, Helvetica, sans-serif`
      c.textAlign = it.halign === 'center' ? 'center' : it.halign === 'right' ? 'right' : 'left'
      c.textBaseline = 'alphabetic'
      c.fillStyle = colour
      c.fillText(it.text, 0, dy)
      c.restore()
      return
    }
    if (it.kind === 'tri') {
      const [a, b, d] = it.pts.map(S)
      c.beginPath()
      c.moveTo(a![0], a![1])
      c.lineTo(b![0], b![1])
      c.lineTo(d![0], d![1])
      c.closePath()
      c.fillStyle = colour
      c.fill()
      return
    }
    const pen = LAYER_PEN[it.layer] ?? { width: 0.25, dash: null }
    const w = Math.max(pen.width * k, 1) + (selected ? 1.6 : 0)
    c.lineWidth = w
    c.strokeStyle = colour
    c.lineCap = pen.dash ? 'butt' : 'round'
    c.lineJoin = 'round'
    c.setLineDash(pen.dash ? pen.dash.map((d) => Math.max(d * k, 0.5 * w)) : [])
    c.beginPath()
    if (it.kind === 'line') {
      const [a, b] = [S(it.p0), S(it.p1)]
      c.moveTo(a[0], a[1])
      c.lineTo(b[0], b[1])
    } else if (it.kind === 'arc') {
      const [x, y] = S(it.c)
      let a1 = it.a1
      if (a1 < it.a0) a1 += 360
      // y is down on screen: an anticlockwise arc on the paper is a clockwise one here
      c.arc(x, y, it.r * k, (-it.a0 * Math.PI) / 180, (-a1 * Math.PI) / 180, true)
    } else {
      const pts = it.pts.map(S)
      if (pts.length === 0) return
      c.moveTo(pts[0]![0], pts[0]![1])
      for (const p of pts.slice(1)) c.lineTo(p[0], p[1])
    }
    c.stroke()
  }

  private report(): void {
    const out = this.outputs
    window.__freeshapeSheet = {
      tab: out?.tab ?? null,
      revision: out?.revision ?? null,
      paper: out?.paper ?? null,
      counts: (out?.groups ?? []).map((g) => ({ owner: g.owner, items: g.items.length })),
      camera: { ...this.camera },
      fitK: this.fitK(),
      selected: this.selected,
      tool: this.toolId,
      ghost: this.pen?.ghost() ?? null,
      dragging: this.pen?.drag() ?? this.handleDrag,
      frames: this.frames,
      screenOf: (owner) => {
        const b = this.boxes.get(owner)
        if (!b) return null
        const [x, y] = toScreen(this.camera, this.width, this.height, [(b[0] + b[2]) / 2, (b[1] + b[3]) / 2])
        return { x, y }
      },
      marks: this.pen?.marks?.() ?? [],
      snapOf: (view) => {
        const s = this.outputs?.snap[view]
        if (!s) return null
        const S = (p: Paper) => toScreen(this.camera, this.width, this.height, p)
        return {
          points: s.points.map((p, k) => {
            const [x, y] = S(p)
            return { x, y, centre: s.centre[k] === true }
          }),
          circles: s.circles.map(([cx, cy, r]) => {
            const [x, y] = S([cx, cy])
            return { x, y, r: r * this.camera.k }
          }),
        }
      },
      texts: (owner) => (this.outputs?.groups ?? []).filter((g) => g.owner === owner).flatMap((g) => g.items.flatMap((it) => (it.kind === 'text' ? [it.text] : []))),
      screenBox: (owner) => {
        const b = this.boxes.get(owner)
        if (!b) return null
        const [x0, y1] = toScreen(this.camera, this.width, this.height, [b[0], b[1]])
        const [x1, y0] = toScreen(this.camera, this.width, this.height, [b[2], b[3]])
        return { x0, y0, x1, y1 }
      },
    }
  }
}
