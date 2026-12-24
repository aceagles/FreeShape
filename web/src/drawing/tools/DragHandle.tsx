import { useRef } from 'react'
import type { PointerEvent } from 'react'
import { Icon } from '../../shell/icons'

/**
 * The Drag handle of the selected view (the CONTEXT.md term): a round button beside it that a finger presses and drags to
 * move the view; the pen can also drag the view itself with Move. `onDrag` gets the travel in pixels as it grows and `onEnd`
 * the last of it (or null when the touch was cancelled).
 */
export function DragHandle({
  x,
  y,
  onDrag,
  onEnd,
  label = 'Drag to move the view',
}: {
  x: number
  y: number
  onDrag: (dx: number, dy: number) => void
  onEnd: (dx: number, dy: number, cancelled: boolean) => void
  /** What it moves, for a screen reader: a dimension's handle moves its text (card I4.8). */
  label?: string
}) {
  const from = useRef<{ id: number; x: number; y: number } | null>(null)
  const travel = (e: PointerEvent): [number, number] => [e.clientX - (from.current?.x ?? 0), e.clientY - (from.current?.y ?? 0)]
  return (
    <button
      type="button"
      className="drag-handle"
      data-testid="drag-handle"
      aria-label={label}
      style={{ left: x, top: y }}
      onPointerDown={(e) => {
        if (from.current !== null || (e.pointerType === 'mouse' && e.button !== 0)) return
        e.preventDefault()
        e.stopPropagation()
        try {
          e.currentTarget.setPointerCapture(e.pointerId)
        } catch {
          // a pointer the browser does not know (a test's) still sends its events here
        }
        from.current = { id: e.pointerId, x: e.clientX, y: e.clientY }
      }}
      onPointerMove={(e) => {
        if (from.current?.id === e.pointerId) onDrag(...travel(e))
      }}
      onPointerUp={(e) => {
        if (from.current?.id !== e.pointerId) return
        const [dx, dy] = travel(e)
        from.current = null
        onEnd(dx, dy, false)
      }}
      onPointerCancel={(e) => {
        if (from.current?.id !== e.pointerId) return
        from.current = null
        onEnd(0, 0, true)
      }}
    >
      <Icon d="M12 3v18 M3 12h18 M9 6l3-3 3 3 M9 18l3 3 3-3 M6 9l-3 3 3 3 M18 9l3 3-3 3" px={22} />
    </button>
  )
}
