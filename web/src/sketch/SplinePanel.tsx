import { useSyncExternalStore } from 'react'
import type { SketchStore } from './store'
import { SPLINE_MIN_POINTS } from './tools/shapes'
import '../dialog/dialog.css'
import './sketch.css'

/*
 * The Spline tool's panel (card I3.5), in the dialog area while the tool is on: how many points are placed, Finish (sends the
 * open spline through them) and Undo point (takes back the last one). A Commit on the last point also finishes, and a Commit on the
 * first point closes the loop, so a pen alone can do all of it.
 */
export function SplinePanel({ store }: { store: SketchStore }) {
  const { drawing } = useSyncExternalStore(store.subscribe, store.getState)
  return (
    <div className="dlg-form spline-panel" data-testid="spline-panel">
      <div className="dlg-row" data-testid="spline-row-points">
        <div className="dlg-label">Points</div>
        <div className="dlg-number">
          <span className="dlg-field" data-testid="spline-count">
            {drawing}
          </span>
        </div>
      </div>
      <div className="dlg-row">
        <button type="button" className="dlg-field" disabled={drawing < SPLINE_MIN_POINTS} onClick={() => store.finishShape()}>
          <span>Finish spline</span>
        </button>
      </div>
      <div className="dlg-row">
        <button type="button" className="dlg-field" disabled={drawing === 0} onClick={() => store.undo()}>
          <span>Undo point</span>
        </button>
      </div>
    </div>
  )
}
