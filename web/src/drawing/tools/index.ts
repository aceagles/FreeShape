import type { StripDef } from '../../tools/defs'
import { balloonTool, bomTool, noteTool } from './annotate'
import { baseTool } from './base'
import { deleteTool } from './delete'
import { detailTool } from './detail'
import { dimensionTool } from './dimension'
import { moveTool } from './move'
import { projectedTool } from './projected'
import { sectionTool } from './section'
import type { DrawingToolDef, ToolState } from './types'

/**
 * The drawing tools, in the order of the strip. A card that adds a tool (section and detail views, dimension, note,
 * balloon, parts list) writes one module in this folder that exports a DrawingToolDef and adds it to this array: the
 * strip, the hint and the pen routing read nothing else.
 *
 * A tool with `pen` takes the pen while it is on (aim while down, act on lifting); one with `run` acts at once on the
 * selection; one with `choices` is a group in the strip and is on as `<id>:<choice>`.
 */
export const DRAWING_TOOLS: readonly DrawingToolDef[] = [baseTool, projectedTool, sectionTool, detailTool, moveTool, deleteTool, dimensionTool, noteTool, balloonTool, bomTool]

/** The tool a strip id (`base:front`, `move`) belongs to, and its choice. */
export function parseToolId(id: string): { tool: DrawingToolDef; choice: string | null } | null {
  const [name, choice] = id.split(':')
  const tool = DRAWING_TOOLS.find((t) => t.id === name)
  return tool ? { tool, choice: choice ?? null } : null
}

/** The strip's layout: a tool with choices is a group of them, any other a button. */
export const DRAWING_STRIP: readonly StripDef[] = DRAWING_TOOLS.map((t): StripDef =>
  t.choices
    ? { kind: 'group', key: t.id, name: t.label, tools: t.choices.map((c) => ({ id: `${t.id}:${c.id}`, label: c.label, icon: t.icon })) }
    : { kind: 'tool', tool: { id: t.id, label: t.label, icon: t.icon } },
)

/** Whether the strip button `id` can be used with this state of the drawing. */
export function drawingToolState(id: string, s: Omit<ToolState, 'choice'>): 'ok' | 'dimmed' {
  const p = parseToolId(id)
  if (!p) return 'dimmed'
  return p.tool.enabled?.({ ...s, choice: p.choice }) === false ? 'dimmed' : 'ok'
}
