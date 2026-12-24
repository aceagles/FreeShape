import type { SheetGroup, SheetItem, SheetPoint } from '../wire'

/**
 * The sheet viewer's camera and hit boxes (card I4.2), apart from the canvas so they can be tested alone. Paper
 * coordinates are mm with y up (the engine's); screen coordinates are CSS pixels from the view's top left, y down.
 */

/** Where the view looks: the paper point at the view's middle and the zoom in pixels per mm. */
export interface SheetCamera {
  cx: number
  cy: number
  k: number
}

/** Space left round the sheet when it is fitted, pixels. */
export const FIT_MARGIN = 16
/** How far out (a fraction of the fitted zoom) and in (a multiple of it) the zoom may go. */
export const ZOOM_OUT = 0.5
export const ZOOM_IN = 40

/** The band (pixels) along the top of the view that the selection chip covers: a fitted sheet starts below it. */
export const FIT_TOP = 64

/** The whole sheet in a view of `w` x `h` pixels, centred below a band `top` pixels tall, FIT_MARGIN clear of every edge and of the band. */
export function fitCamera(paper: SheetPoint, w: number, h: number, top = 0): SheetCamera {
  const [W, H] = paper
  const k = Math.max(1e-3, Math.min((w - 2 * FIT_MARGIN) / W, (h - top - 2 * FIT_MARGIN) / H))
  return { cx: W / 2, cy: H / 2 + top / (2 * k), k }
}

export function toScreen(cam: SheetCamera, w: number, h: number, p: SheetPoint): [number, number] {
  return [w / 2 + (p[0] - cam.cx) * cam.k, h / 2 - (p[1] - cam.cy) * cam.k]
}

export function toPaper(cam: SheetCamera, w: number, h: number, x: number, y: number): [number, number] {
  return [cam.cx + (x - w / 2) / cam.k, cam.cy - (y - h / 2) / cam.k]
}

/** The camera moved by a drag of (`dx`, `dy`) pixels: the paper follows the finger. */
export function panCamera(cam: SheetCamera, dx: number, dy: number): SheetCamera {
  return { cx: cam.cx - dx / cam.k, cy: cam.cy + dy / cam.k, k: cam.k }
}

/** The camera zoomed by `factor` about the screen point (`x`, `y`), which stays over the same paper point; the zoom is kept between `kMin` and `kMax`. */
export function zoomCamera(cam: SheetCamera, w: number, h: number, x: number, y: number, factor: number, kMin: number, kMax: number): SheetCamera {
  const [px, py] = toPaper(cam, w, h, x, y)
  const k = Math.min(kMax, Math.max(kMin, cam.k * factor))
  return { cx: px - (x - w / 2) / k, cy: py + (y - h / 2) / k, k }
}

/** A box on the paper: [x0, y0, x1, y1], mm. */
export type PaperBox = readonly [number, number, number, number]

/** Text is this wide per character, a fraction of its height (the desktop's estimate, freeshape/ui/drawing_ui.py). */
const CHAR_W = 0.62

function itemPoints(it: SheetItem): SheetPoint[] {
  switch (it.kind) {
    case 'line':
      return [it.p0, it.p1]
    case 'arc':
      return [
        [it.c[0] - it.r, it.c[1] - it.r],
        [it.c[0] + it.r, it.c[1] + it.r],
      ]
    case 'poly':
    case 'tri':
      return [...it.pts]
    case 'text': {
      const w = Math.max(it.text.length, 1) * it.height * CHAR_W
      return [
        [it.at[0] - w, it.at[1] - it.height * 1.4],
        [it.at[0] + w, it.at[1] + it.height * 1.4],
      ]
    }
  }
}

/** The paper box of each owner's items (views and annotations; not the border, owner null), as the desktop picks by. */
export function ownerBoxes(groups: readonly SheetGroup[]): Map<string, PaperBox> {
  const out = new Map<string, PaperBox>()
  for (const g of groups) {
    if (g.owner === null) continue
    let x0 = Infinity
    let y0 = Infinity
    let x1 = -Infinity
    let y1 = -Infinity
    for (const it of g.items) {
      for (const [x, y] of itemPoints(it)) {
        x0 = Math.min(x0, x)
        y0 = Math.min(y0, y)
        x1 = Math.max(x1, x)
        y1 = Math.max(y1, y)
      }
    }
    if (x0 <= x1) out.set(g.owner, [x0, y0, x1, y1])
  }
  return out
}

/** The owner under paper point `p`: of the boxes within `tol` mm of it, the smallest (a dimension inside a view wins over the view); null for none. */
export function ownerAt(boxes: ReadonlyMap<string, PaperBox>, p: SheetPoint, tol: number): string | null {
  let best: string | null = null
  let bestArea = Infinity
  for (const [owner, [x0, y0, x1, y1]] of boxes) {
    if (p[0] < x0 - tol || p[0] > x1 + tol || p[1] < y0 - tol || p[1] > y1 + tol) continue
    const area = (x1 - x0 + 2 * tol) * (y1 - y0 + 2 * tol)
    if (area < bestArea) {
      best = owner
      bestArea = area
    }
  }
  return best
}

/** Each layer's pen: width in mm and dash pattern in mm (LAYER_STYLE in freeshape/drawing.py). */
export const LAYER_PEN: Readonly<Record<string, { width: number; dash: readonly number[] | null }>> = {
  TRIM: { width: 0.1, dash: null },
  BORDER: { width: 0.7, dash: null },
  BORDER_THIN: { width: 0.35, dash: null },
  BORDER_TEXT: { width: 0.25, dash: null },
  TITLE: { width: 0.5, dash: null },
  TITLE_THIN: { width: 0.25, dash: null },
  TITLE_LABEL: { width: 0.18, dash: null },
  TITLE_TEXT: { width: 0.25, dash: null },
  VISIBLE: { width: 0.5, dash: null },
  HIDDEN: { width: 0.25, dash: [3.0, 1.5] },
  TANGENT: { width: 0.18, dash: null },
  CENTER: { width: 0.18, dash: [8.0, 1.5, 1.5, 1.5] },
  DIM: { width: 0.18, dash: null },
  DIM_LOST: { width: 0.18, dash: null },
  NOTE: { width: 0.25, dash: null },
  BEND: { width: 0.18, dash: [6.0, 1.5, 1.5, 1.5] },
  HATCH: { width: 0.18, dash: null },
  CUT: { width: 0.25, dash: [8.0, 1.5, 1.5, 1.5] },
  CUT_THICK: { width: 0.7, dash: null },
  DETAIL: { width: 0.25, dash: null },
  BOM: { width: 0.25, dash: null },
  BOM_THICK: { width: 0.5, dash: null },
  BALLOON: { width: 0.25, dash: null },
}

/** Each layer's colour on screen (LAYER_COLOR in freeshape/ui/drawing_ui.py). */
export const LAYER_COLOUR: Readonly<Record<string, string>> = {
  TRIM: 'rgb(190,194,200)',
  BORDER: 'rgb(20,22,26)',
  BORDER_THIN: 'rgb(20,22,26)',
  BORDER_TEXT: 'rgb(40,44,50)',
  TITLE: 'rgb(20,22,26)',
  TITLE_THIN: 'rgb(40,44,50)',
  TITLE_LABEL: 'rgb(120,126,134)',
  TITLE_TEXT: 'rgb(20,22,26)',
  VISIBLE: 'rgb(14,16,20)',
  HIDDEN: 'rgb(70,76,86)',
  TANGENT: 'rgb(140,146,154)',
  CENTER: 'rgb(70,76,86)',
  DIM: 'rgb(14,16,20)',
  DIM_LOST: 'rgb(217,48,37)',
  NOTE: 'rgb(14,16,20)',
  BEND: 'rgb(200,40,40)',
  HATCH: 'rgb(70,76,86)',
  CUT: 'rgb(14,16,20)',
  CUT_THICK: 'rgb(14,16,20)',
  DETAIL: 'rgb(14,16,20)',
  BOM: 'rgb(14,16,20)',
  BOM_THICK: 'rgb(14,16,20)',
  BALLOON: 'rgb(14,16,20)',
}

/** The selected owner is drawn in the desktop's accent. */
export const SELECTED_COLOUR = 'rgb(31,111,209)'

/** What a tapped owner is called in the viewer's caption: "View V2", "Dimension A4", "Note A1" ... */
export function ownerLabel(owner: string, views: readonly { id: string }[], annots: readonly { id: string; type: string }[]): string {
  if (views.some((v) => v.id === owner)) return `View ${owner}`
  const a = annots.find((x) => x.id === owner)
  const kind = a === undefined ? 'Item' : ({ note: 'Note', bom: 'Parts list', balloon: 'Balloon' } as Record<string, string>)[a.type] ?? 'Dimension'
  return `${kind} ${owner}`
}
