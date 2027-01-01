import { ApiError, docPath, json, seg } from './api'
import { documentUrl } from './workspace'

/** What `uploadFile` needs. Nothing here is specific to one kind of file: the route, the query and the reply are the caller's. */
export interface UploadOptions {
  /** The route, without a query. */
  url: string
  /** Query values to add to the route (`name` is the file's name when the caller passes it). */
  query?: Record<string, string>
  /** The largest file the server takes, in bytes; a larger file is refused before any request. Null or absent: no check here, the server decides. */
  limit?: number | null
  /** Called as the body goes out, with the bytes sent so far and the total. */
  onProgress?: (sent: number, total: number) => void
  /** Aborting it cancels the request; the promise rejects with an AbortError. */
  signal?: AbortSignal
  headers?: Record<string, string>
  /** The HTTP method; POST when absent. A chunk of a chunked upload is a PUT. */
  method?: 'POST' | 'PUT'
}

/** A file over the limit the caller gave; no request was made. */
export class UploadTooLarge extends Error {
  constructor(
    readonly size: number,
    readonly limit: number,
    readonly fileName: string,
  ) {
    super(`${fileName} is ${size} bytes; the server takes at most ${limit}.`)
    this.name = 'UploadTooLarge'
  }
}

const abortError = (): DOMException => new DOMException('The upload was cancelled.', 'AbortError')

/** The route with its query string. */
export function uploadUrl(url: string, query: Record<string, string> = {}): string {
  const q = new URLSearchParams(query).toString()
  return q === '' ? url : `${url}${url.includes('?') ? '&' : '?'}${q}`
}

/**
 * POSTs `file` as application/octet-stream with progress (XMLHttpRequest: fetch reports no upload progress), and resolves with the
 * JSON reply. A refusal rejects with an ApiError carrying the server's own text (status 0 when the server did not answer); a file
 * over `limit` rejects with UploadTooLarge before a request is made; an aborted `signal` rejects with an AbortError.
 */
export function uploadFile(file: Blob, opts: UploadOptions): Promise<unknown> {
  if (opts.limit != null && file.size > opts.limit) return Promise.reject(new UploadTooLarge(file.size, opts.limit, (file as File).name ?? ''))
  if (opts.signal?.aborted) return Promise.reject(abortError())
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest()
    const stop = () => xhr.abort()
    opts.signal?.addEventListener('abort', stop, { once: true })
    const done = () => opts.signal?.removeEventListener('abort', stop)
    xhr.open(opts.method ?? 'POST', documentUrl(uploadUrl(opts.url, opts.query)))
    xhr.setRequestHeader('Content-Type', 'application/octet-stream')
    for (const [k, v] of Object.entries(opts.headers ?? {})) xhr.setRequestHeader(k, v)
    xhr.upload.onprogress = (e) => {
      if (e.lengthComputable) opts.onProgress?.(e.loaded, e.total)
    }
    xhr.onload = () => {
      done()
      let body: unknown = null
      try {
        body = JSON.parse(xhr.responseText)
      } catch {
        // not JSON: the status below has to do
      }
      if (xhr.status >= 200 && xhr.status < 300) return resolve(body)
      const obj = typeof body === 'object' && body !== null ? (body as Record<string, unknown>) : {}
      reject(new ApiError(xhr.status, typeof obj.error === 'string' ? obj.error : `The server answered ${xhr.status}.`, obj))
    }
    xhr.onerror = () => {
      done()
      reject(new ApiError(0, 'The server did not answer. Check the connection and try again.'))
    }
    xhr.onabort = () => {
      done()
      reject(abortError())
    }
    xhr.send(file)
  })
}

// ---------------------------------------------------------------------------------------------------------------------
// Chunked upload (Large Assembly Loading I4.5; routes of freeshape/uploads.py, ADR 0021). Every device import goes this way.

/** How a chunked upload is told to behave; the defaults are the ones the app uses, the tests change `retryDelay`. */
export interface ChunkedOptions {
  doc: string
  /** Called with the bytes the server holds (or has taken so far of a chunk in flight) and the file's size. */
  onProgress?: (sent: number, total: number) => void
  /** Cancel: the open requests stop, the upload is dropped on the server (DELETE) and the promise rejects with an AbortError. */
  signal?: AbortSignal
  /** Where the upload id is kept so a reload can resume; null keeps none. Defaults to localStorage. */
  storage?: Pick<Storage, 'getItem' | 'setItem' | 'removeItem'> | null
  /** Chunks in flight at once; 3 by default. */
  parallel?: number
  /** Resends of one chunk after a network error or a 5xx before giving up; 5 by default. */
  maxRetries?: number
  /** Milliseconds to wait before resend number `attempt` (0, 1, ...). */
  retryDelay?: (attempt: number) => number
}

export const UPLOAD_PARALLEL = 3
const defaultDelay = (attempt: number): number => Math.min(1000 * 2 ** attempt, 10_000)

interface UploadStatus {
  received: number[]
  size: number
  chunk_bytes: number
}

const safeStorage = (): ChunkedOptions['storage'] => {
  try {
    return typeof localStorage === 'undefined' ? null : localStorage
  } catch {
    return null
  }
}

/** The key one file of one Document is remembered under: the same name and size for the same Document is the same upload. */
export const uploadKey = (doc: string, file: Pick<File, 'name' | 'size'>): string => `freeshape.upload:${doc}:${file.size}:${file.name}`

/** A network error, a timeout or a server fault: worth another try. A refusal (4xx) is not. */
const retriable = (e: unknown): boolean => e instanceof ApiError && (e.status === 0 || e.status === 408 || e.status >= 500)
const isAbort = (e: unknown): boolean => e instanceof DOMException && e.name === 'AbortError'

function sleep(ms: number, signal: AbortSignal): Promise<void> {
  return new Promise((resolve, reject) => {
    if (signal.aborted) return reject(abortError())
    const t = setTimeout(() => {
      signal.removeEventListener('abort', stop)
      resolve()
    }, ms)
    const stop = () => {
      clearTimeout(t)
      reject(abortError())
    }
    signal.addEventListener('abort', stop, { once: true })
  })
}

/**
 * Sends `file` to the Document's upload routes and resolves with the blob key the server joined it into. Chunks are the size the
 * server names, `parallel` at a time, each a PUT of at most that many bytes. A chunk that fails on the network is resent alone
 * after asking the server what it holds. An upload that stops half way is remembered in `storage`; choosing the same file (name and
 * size) for the same Document again sends only the chunks the server lacks. Cancel drops the upload on the server.
 */
export async function uploadChunked(file: File, o: ChunkedOptions): Promise<string> {
  const outer = o.signal ?? new AbortController().signal
  if (outer.aborted) throw abortError()
  const store = o.storage === undefined ? safeStorage() : o.storage
  const key = uploadKey(o.doc, file)
  const base = `${docPath(o.doc)}/uploads`
  const inner = new AbortController()
  const link = () => inner.abort()
  outer.addEventListener('abort', link, { once: true })
  const forget = () => {
    try {
      store?.removeItem(key)
    } catch {
      // nothing was kept
    }
  }
  let upload: string | null = null
  try {
    const statusOf = (id: string) => json<UploadStatus>('GET', `${base}/${seg(id)}`, { signal: inner.signal })
    let st: UploadStatus | null = null
    let kept: string | null = null
    try {
      kept = store?.getItem(key) ?? null
    } catch {
      kept = null
    }
    if (kept !== null) {
      try {
        const s = await statusOf(kept)
        if (s.size === file.size) {
          st = s
          upload = kept
        } else forget()
      } catch (e) {
        if (!(e instanceof ApiError) || e.status === 0 || e.status >= 500) throw e
        forget()                                                  // gone (expired, completed or dropped): start again
      }
    }
    if (upload === null || st === null) {
      const r = await json<{ upload: string; chunk_bytes: number }>('POST', base, { body: { name: file.name, size: file.size }, signal: inner.signal })
      upload = r.upload
      st = { received: [], size: file.size, chunk_bytes: r.chunk_bytes }
      try {
        store?.setItem(key, upload)
      } catch {
        // no storage: the upload cannot resume after a reload, nothing else changes
      }
    }
    const id = upload
    const chunkBytes = st.chunk_bytes
    const count = Math.max(1, Math.ceil(file.size / chunkBytes))
    const length = (n: number): number => Math.min(chunkBytes, file.size - n * chunkBytes)
    const sent = new Array<number>(count).fill(0)
    for (const n of st.received) if (n >= 0 && n < count) sent[n] = length(n)
    const report = () => o.onProgress?.(sent.reduce((a, b) => a + b, 0), file.size)
    report()

    const sendChunk = async (n: number) => {
      const retries = o.maxRetries ?? 5
      for (let attempt = 0; ; attempt++) {
        try {
          await uploadFile(file.slice(n * chunkBytes, n * chunkBytes + length(n)), {
            url: `${base}/${seg(id)}/${n}`,
            method: 'PUT',
            signal: inner.signal,
            onProgress: (b) => {
              sent[n] = Math.min(b, length(n))
              report()
            },
          })
          sent[n] = length(n)
          report()
          return
        } catch (e) {
          sent[n] = 0
          report()
          if (inner.signal.aborted || !retriable(e) || attempt >= retries) throw e
        }
        await sleep((o.retryDelay ?? defaultDelay)(attempt), inner.signal)
        try {
          if ((await statusOf(id)).received.includes(n)) {
            sent[n] = length(n)
            report()
            return
          }
        } catch (e) {
          if (!retriable(e)) throw e                              // the server answered and refused: not a network fault
        }
      }
    }
    const pending = Array.from({ length: count }, (_, n) => n).filter((n) => !st.received.includes(n))
    const worker = async () => {
      for (let n = pending.shift(); n !== undefined; n = pending.shift()) {
        if (inner.signal.aborted) return
        await sendChunk(n)
      }
    }
    try {
      await Promise.all(Array.from({ length: Math.max(1, Math.min(o.parallel ?? UPLOAD_PARALLEL, count)) }, worker))
    } catch (e) {
      inner.abort()                                               // the other chunks stop; the upload stays for a resume
      throw e
    }
    if (inner.signal.aborted) throw abortError()
    const done = await json<{ blob: string }>('POST', `${base}/${seg(id)}/complete`, { body: {}, signal: inner.signal })
    forget()
    return done.blob
  } catch (e) {
    if (outer.aborted && upload !== null) {
      forget()
      try {
        await json('DELETE', `${base}/${seg(upload)}`)
      } catch {
        // the server sweeps an upload nobody writes to
      }
    } else if (e instanceof ApiError && (e.status === 404 || e.status === 415)) forget()
    throw outer.aborted && !isAbort(e) ? abortError() : e
  } finally {
    outer.removeEventListener('abort', link)
  }
}
