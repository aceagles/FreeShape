import { useSyncExternalStore } from 'react'
import type { ExtendTools } from './tools/extend'
import './sketch.css'

/** What Extend wants next, over the view's top left under the chips. */
export function ExtendHint({ tool }: { tool: ExtendTools }) {
  const { hint } = useSyncExternalStore(tool.subscribe, tool.getState)
  if (hint === null) return null
  return (
    <div className="sketch-hint" role="status" data-testid="extend-hint">
      {hint}
    </div>
  )
}
