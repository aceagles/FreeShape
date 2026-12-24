import { useEffect, useRef, useState } from 'react'
import type { DrawingOutputs } from '../wire'
import { ownerLabel } from './sheet'
import { SheetController } from './sheetController'
import './sheetView.css'

/**
 * The view of a Drawing tab (card I4.2): its sheet, drawn from the outputs' items. One finger pans, two fingers
 * pinch-zoom, a double tap fits the sheet; a tap selects the view or annotation under it, which the chip top left
 * names. The top right corner is left clear for the tab's menu button.
 */
export function SheetView({ outputs }: { outputs: DrawingOutputs | null }) {
  const host = useRef<HTMLDivElement>(null)
  const canvas = useRef<HTMLCanvasElement>(null)
  const controller = useRef<SheetController | null>(null)
  const [selected, setSelected] = useState<string | null>(null)
  const [failed, setFailed] = useState<string | null>(null)

  useEffect(() => {
    const el = host.current
    const cv = canvas.current
    if (!el || !cv) return
    let c: SheetController
    try {
      c = new SheetController(cv, setSelected)
    } catch (e) {
      // eslint-disable-next-line react-hooks/set-state-in-effect
      setFailed(e instanceof Error ? e.message : 'the 2D canvas is not available')
      return
    }
    controller.current = c
    const size = () => c.resize(el.clientWidth, el.clientHeight)
    size()
    const ro = new ResizeObserver(size)
    ro.observe(el)
    return () => {
      ro.disconnect()
      c.dispose()
      controller.current = null
    }
  }, [])

  useEffect(() => {
    controller.current?.setOutputs(outputs)
  }, [outputs, failed])

  const error = outputs?.errors[''] ?? null
  const label = selected !== null && outputs !== null ? ownerLabel(selected, outputs.views, outputs.annots) : null
  return (
    <div ref={host} className="sheet-view" data-testid="sheet-view">
      <canvas ref={canvas} className="sheet-view-canvas" data-testid="sheet-canvas" />
      {outputs !== null && (
        <div className="sheet-chip" data-testid="sheet-chip" data-empty={label === null || undefined}>
          <span className="sheet-chip-swatch" aria-hidden="true" />
          <span className="sheet-chip-text" data-testid="sheet-selection">
            {label ?? 'Nothing selected'}
          </span>
          <button type="button" className="sheet-chip-clear" data-testid="sheet-clear" disabled={label === null} onClick={() => controller.current?.select(null)}>
            Clear
          </button>
        </div>
      )}
      {error !== null && (
        <p className="sheet-view-error" data-testid="sheet-error">
          {error}
        </p>
      )}
      {failed && <p className="sheet-view-error">The sheet could not be drawn: {failed}</p>}
    </div>
  )
}
