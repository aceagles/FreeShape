/**
 * Shown under the top bar when the model of the tab on screen did not load: the fetch failed, or the page could not read
 * what the server sent. Without it the view stayed blank and the panel said it was loading, for ever (FS-78). `stale`: an
 * earlier model of this tab is still drawn. It goes when a load succeeds; Try again asks now.
 */
export function LoadErrorBanner({ what, stale, text, onRetry }: { what: string; stale: boolean; text: string; onRetry: () => void }) {
  return (
    <div className="read-only-banner load-error-banner" role="alert" data-testid="load-error-banner">
      <span className="banner-text">
        {stale ? `The latest change to this ${what} could not be loaded, so the view may be out of date.` : `This ${what} could not be loaded.`} {text}
      </span>
      <button type="button" className="banner-button" onClick={onRetry}>
        Try again
      </button>
    </div>
  )
}
