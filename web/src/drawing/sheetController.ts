import type { DrawingOutputs, SheetItem, SheetPoint } from '../wire'
import { FIT_TOP, fitCamera, LAYER_COLOUR, LAYER_PEN, ownerAt, ownerBoxes, panCamera, SELECTED_COLOUR, toPaper, toScreen, ZOOM_IN, ZOOM_OUT, zoomCamera } from './sheet'
import type { PaperBox, SheetCamera } from './sheet'
import { SheetGestures } from './sheetGestures'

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
  frames: number
  /** The middle of an owner's items on screen (CSS pixels from the view's top left), or null when it has none. */
  screenOf(owner: string): { x: number; y: number } | null
}

declare global {
  interface Window {
    __freeshapeSheet?: SheetReport
  }
}

/** A tap within this many pixels of an owner's items picks it. */
const PICK_PX = 10
const BACKGROUND = 'rgb(236,238,241)'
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

  constructor(
    private readonly canvas: HTMLCanvasElement,
    private readonly onSelect: (owner: string | null) => void,
  ) {
    const ctx = canvas.getContext('2d')
    if (!ctx) throw new Error('the 2D canvas is not available')
    this.ctx = ctx
    this.gestures = new SheetGestures(canvas, {
      pan: (dx, dy) => this.move(panCamera(this.camera, dx, dy)),
      zoom: (f, x, y) => this.move(zoomCamera(this.camera, this.width, this.height, x, y, f, this.fitK() * ZOOM_OUT, this.fitK() * ZOOM_IN)),
      tap: (x, y) => this.tap(x, y),
      doubleTap: () => this.fit(),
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
      for (const g of out.groups) {
        const sel = g.owner !== null && g.owner === this.selected
        for (const it of g.items) this.item(it, sel)
      }
    }
    this.frames++
    this.report()
  }

  private item(it: SheetItem, selected: boolean): void {
    const c = this.ctx
    const k = this.camera.k
    const S = (p: SheetPoint) => toScreen(this.camera, this.width, this.height, p)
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
      frames: this.frames,
      screenOf: (owner) => {
        const b = this.boxes.get(owner)
        if (!b) return null
        const [x, y] = toScreen(this.camera, this.width, this.height, [(b[0] + b[2]) / 2, (b[1] + b[3]) / 2])
        return { x, y }
      },
    }
  }
}
