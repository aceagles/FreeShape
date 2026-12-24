import { drawingToolState, DRAWING_STRIP, parseToolId } from './tools'
import { useDrawingTools } from './tools/store'
import type { DrawingTools } from './tools/store'
import { ToolStrip } from '../tools/ToolStrip'

/**
 * The Drawing tab's tool strip (card I4.5): the tools of ./tools in a ToolStrip. A tool that takes the pen is turned on
 * (and off by tapping it again); an action runs on the selection through `tools.action`, which the sheet view sets.
 */
export function DrawingStrip({ tools, width, disabled }: { tools: DrawingTools; width: number; disabled?: boolean }) {
  const { tool, selected, selectedView } = useDrawingTools(tools)
  return (
    <ToolStrip
      strip="drawing"
      defs={DRAWING_STRIP}
      disabled={disabled}
      width={width}
      active={tool}
      stateOf={(id) => drawingToolState(id, { selected, selectedView })}
      onStart={(id) => {
        const def = parseToolId(id)?.tool
        if (def?.run) tools.action?.(id)
        else tools.choose(id)
      }}
    />
  )
}
