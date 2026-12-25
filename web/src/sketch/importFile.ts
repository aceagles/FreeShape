import { tabPath } from '../net/api'
import { UploadTooLarge, uploadFile } from '../net/upload'

/** The most the server takes in one upload (freeshape/serve.py MAX_UPLOAD, 256 MiB); a larger file is refused here before any request. */
export const SKETCH_IMPORT_LIMIT = 256 * 1024 * 1024

/** What the device's picker offers for Insert DXF/SVG: the server reads the file by its extension. */
export const SKETCH_IMPORT_ACCEPT = '.dxf,.svg,image/svg+xml'

/** What the server answers (card I3.10): the sketch as every step answers it, and what was made. The same `sketch.changed` is pushed to the socket. */
export interface SketchImportReply {
  type: 'sketch.changed'
  made: { name: string; entities: string[]; skipped: Record<string, number> }
}

/** Sends a DXF or SVG to the client's open sketch on `tab` (`POST .../sketch/import`), as application/octet-stream with progress. A refusal is an ApiError with the server's text. */
export async function importSketchFile(
  doc: string,
  tab: string,
  file: File,
  client: string,
  o: { scale?: number; at?: [number, number]; onProgress?: (sent: number, total: number) => void; signal?: AbortSignal } = {},
): Promise<SketchImportReply> {
  const query: Record<string, string> = { name: file.name }
  if (o.scale !== undefined) query['scale'] = String(o.scale)
  if (o.at !== undefined) {
    query['x'] = String(o.at[0])
    query['y'] = String(o.at[1])
  }
  return (await uploadFile(file, { url: `${tabPath(doc, tab)}/sketch/import`, query, limit: SKETCH_IMPORT_LIMIT, headers: { 'X-Client-Id': client }, onProgress: o.onProgress, signal: o.signal })) as SketchImportReply
}

/** What to tell the person about a file that was not inserted: the server's own text, or the size. */
export function importFailure(e: unknown, file: string): string {
  if (e instanceof UploadTooLarge) return `${file} is ${(e.size / 1048576).toFixed(1)} MB; a file can be at most ${(e.limit / 1048576).toFixed(0)} MB.`
  return e instanceof Error ? e.message : `${file} could not be inserted.`
}
