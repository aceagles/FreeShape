import { ApiError } from '../net/api'
import type { Holder } from '../net/api'
import { WireError } from '../wire'
import { holderPlace } from './holder'

function holderOf(e: ApiError): Holder | null {
  const h = e.body.holder
  return typeof h === 'object' && h !== null && typeof (h as { program?: unknown }).program === 'string' ? (h as Holder) : null
}

/** A server error in plain words that say what to do. `name` is the Document's name. */
export function explainError(e: unknown, name: string): string {
  if (!(e instanceof ApiError)) return e instanceof Error ? e.message : 'Something went wrong.'
  if (e.status === 423) {
    return `"${name}" is being edited in ${holderPlace(holderOf(e))}, so nothing was changed. Use Take over in the banner to edit it here.`
  }
  if (e.status === 409 && e.linkedBy.length > 0) {
    const names = e.linkedBy.map((t) => `"${t.name}"`).join(', ')
    return `The tab cannot be deleted because ${names} uses it. Delete the link in ${e.linkedBy.length === 1 ? 'that tab' : 'those tabs'} first.`
  }
  return e.message
}

/**
 * Why a tab's model did not load, for the banner that says so (LoadErrorBanner). A payload the decoder cannot read is a
 * client older or newer than the server, or a fault in one of them: the decoder's own words go last, for a report.
 */
export function explainLoadError(e: unknown): string {
  if (e instanceof WireError) return `The server sent a model this page cannot read (${e.message}). Reload the page; if this stays, report it.`
  if (e instanceof Error) return e.message
  return 'Something went wrong.'
}
