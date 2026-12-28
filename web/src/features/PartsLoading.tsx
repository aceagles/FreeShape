import { useSyncExternalStore } from 'react'
import { partsCountText } from './studioOutputs'
import type { PartsFeed } from './studioOutputs'
import './partsLoading.css'

/**
 * The quiet count over the view while a Part Studio's meshes load (card I2.4): "412 of 1,223 parts", gone once every
 * part is drawn. When some meshes did not load (after their retries), a line says how many parts are missing, with Retry.
 * It reads the feed itself, so a mesh arriving re-renders this line and not the shell.
 */
export function PartsLoading({ feed }: { feed: PartsFeed }) {
  const p = useSyncExternalStore(feed.subscribeProgress, feed.getProgress)
  const loading = p.loaded + p.failed < p.total
  if (!loading && p.failed === 0) return null
  return (
    <div className="parts-loading" data-testid="parts-loading">
      {loading && (
        <p className="parts-loading-count" role="status" data-testid="parts-count">
          {partsCountText(p)}
        </p>
      )}
      {p.failed > 0 && (
        <p className="parts-loading-failed" role="alert">
          {p.failed === 1 ? '1 part did not load.' : `${p.failed.toLocaleString('en-US')} parts did not load.`}{' '}
          <button type="button" className="parts-loading-retry" onClick={feed.retry} aria-label="Retry the parts">
            Retry
          </button>
        </p>
      )}
    </div>
  )
}
