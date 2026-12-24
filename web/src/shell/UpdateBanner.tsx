import { useEffect, useState, useSyncExternalStore } from 'react'
import type { BuildCheck } from '../net/buildCheck'
import { tokenVars } from './vars'
import './updateBanner.css'

/** True while a finger, pen or mouse button is down anywhere in the window (a drag, a sketch stroke, an orbit). */
function usePointerHeld(): boolean {
  const [held, setHeld] = useState(false)
  useEffect(() => {
    const down = new Set<number>()
    const press = (e: PointerEvent) => {
      down.add(e.pointerId)
      setHeld(true)
    }
    const release = (e: PointerEvent) => {
      down.delete(e.pointerId)
      setHeld(down.size > 0)
    }
    // a release the window never hears of (the page was hidden or lost focus mid-press) must not hold the banner back for ever
    const clear = () => {
      down.clear()
      setHeld(false)
    }
    window.addEventListener('pointerdown', press, true)
    window.addEventListener('pointerup', release, true)
    window.addEventListener('pointercancel', release, true)
    window.addEventListener('blur', clear)
    document.addEventListener('visibilitychange', clear)
    return () => {
      window.removeEventListener('pointerdown', press, true)
      window.removeEventListener('pointerup', release, true)
      window.removeEventListener('pointercancel', release, true)
      window.removeEventListener('blur', clear)
      document.removeEventListener('visibilitychange', clear)
    }
  }, [])
  return held
}

/**
 * "A new version is available", with Reload and Later: shown while the server serves a different client build from the
 * one this page runs (net/buildCheck.ts). It is a row of its own above the whole app, so it covers no dialog, sketch or
 * bar, and it takes no focus. It never reloads by itself. It first appears between presses, never during one, because
 * its row moves everything under it down. Later hides it until the next check finds the build still differs.
 */
export function UpdateBanner({ build, reload = () => window.location.reload() }: { build: BuildCheck; reload?: () => void }) {
  const { stale, dismissed } = useSyncExternalStore(build.subscribe, build.getState)
  const wanted = stale && !dismissed
  const held = usePointerHeld()
  const [shown, setShown] = useState(false)
  // on screen once wanted with no pointer down, and then until it is not wanted any more (a press on Reload must not hide it)
  if (shown !== wanted && (!wanted || !held)) setShown(wanted)
  if (!shown || !wanted) return null
  return (
    <div className="update-banner" role="status" data-testid="update-banner" style={tokenVars()}>
      <span className="update-text">A new version is available</span>
      <button type="button" className="update-button update-reload" onClick={reload}>
        Reload
      </button>
      <button type="button" className="update-button" onClick={() => build.dismiss()}>
        Later
      </button>
    </div>
  )
}
