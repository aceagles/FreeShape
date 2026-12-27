/**
 * A small picture of the 3D view that is on screen, for the Document's card on the home page (FS-78).
 *
 * The view that is showing (a Part Studio or an Assembly) names itself as the source; a tab with no 3D view leaves
 * none, and no picture is taken. The WebGL canvas does not keep its drawing, so the source draws a frame and the
 * picture is copied in the same task, before the browser clears it.
 */
export const SNAPSHOT_WIDTH = 288
export const SNAPSHOT_HEIGHT = 216

/** Draws a frame now and gives the canvas it is on, or null when there is nothing to show. */
export type SnapshotSource = () => HTMLCanvasElement | null

let source: SnapshotSource | null = null

/** Name the view that pictures come from; the answer takes it away again (only if it is still the one). */
export function setSnapshotSource(next: SnapshotSource): () => void {
  source = next
  return () => {
    if (source === next) source = null
  }
}

/** The part of a `w` x `h` view that fills a picture of the snapshot's shape, taken about the centre. */
export function coverCrop(w: number, h: number): { x: number; y: number; w: number; h: number } {
  const shape = SNAPSHOT_WIDTH / SNAPSHOT_HEIGHT
  const cw = Math.min(w, h * shape)
  const ch = Math.min(h, w / shape)
  return { x: (w - cw) / 2, y: (h - ch) / 2, w: cw, h: ch }
}

/** A PNG of the view on screen, or null when there is no 3D view or the browser cannot make one. Never throws. */
export async function snapshot(): Promise<Blob | null> {
  try {
    const from = source?.()
    if (!from || from.width < 2 || from.height < 2) return null
    const small = document.createElement('canvas')
    small.width = SNAPSHOT_WIDTH
    small.height = SNAPSHOT_HEIGHT
    const ctx = small.getContext('2d')
    if (!ctx) return null
    const c = coverCrop(from.width, from.height)
    ctx.imageSmoothingQuality = 'high'
    ctx.drawImage(from, c.x, c.y, c.w, c.h, 0, 0, SNAPSHOT_WIDTH, SNAPSHOT_HEIGHT)
    return await new Promise<Blob | null>((done) => small.toBlob(done, 'image/png'))
  } catch {
    return null
  }
}
