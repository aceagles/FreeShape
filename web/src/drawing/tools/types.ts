import type { DrawingOutputs } from '../../wire'
import type { PaperBox } from '../sheet'

/** A paper point: mm, y up (the engine's). */
export type Paper = readonly [number, number]

/** What the sheet view gives a tool: the drawing as it is now, the selection, and the one way to change it. Read through the getters, never kept. */
export interface ToolSession {
  outputs(): DrawingOutputs | null
  /** The selected view or annotation id, or null. */
  selected(): string | null
  select(owner: string | null): void
  /** The view (not an annotation) whose items are under paper point `p`, or null. */
  viewAt(p: Paper): string | null
  boxOf(owner: string): PaperBox | null
  /** Send one drawing edit. Resolves once the server has taken it; a refusal is shown to the person and rejects. */
  send(edit: Record<string, unknown>): Promise<void>
  /** Ask for a line of text in a dialog; null when it is cancelled. */
  ask(title: string, label: string): Promise<string | null>
  /** Leave the tool (back to Select). */
  done(): void
  /** The zoom, screen pixels per paper mm (a touch radius in pixels is this many times fewer mm). */
  scale(): number
  /** The paper distance (mm) of `px` screen pixels at the zoom now: how near the pen must be to snap. */
  near(px: number): number
  /** What the person is asked to do next, in place of the tool's own hint (null: back to it). */
  hint(text: string | null): void
  /** Open a number on the pad (the dialog area's): `commit` gets the text on Enter and returns a refusal to show, or null. Cancel closes it. */
  askNumber(req: NumberRequest): void
  closeNumber(): void
}

/** Something a tool lights up on the sheet (card I4.8): a picked end in the accent, the target under the pen in the hover colour. */
export type Mark = { state: 'picked' | 'aim' } & (
  | { kind: 'point'; at: Paper; centre: boolean }
  | { kind: 'line'; a: Paper; b: Paper }
  | { kind: 'circle'; c: Paper; r: number }
)

/** A choice a pen tool offers while it is on (a dimension's kind), shown over the hint; `current` is what a lift would make. */
export interface ToolOptions {
  label: string
  items: readonly ToolChoice[]
  current: string | null
  pick(id: string): void
  /** Drop what has been picked so far. */
  clear(): void
}

/** A number the person is asked for on the pad. */
export interface NumberRequest {
  title: string
  label: string
  value: string
  commit(text: string): string | null
}

/** The mark that follows the pen while a tool aims: a cross at `at`, a line to it from `from`, and what lifting here will do. */
export interface Ghost {
  at: Paper
  from?: Paper
  label: string
  /** Lines already committed (a section's cut line so far), drawn solid. */
  lines?: readonly (readonly [Paper, Paper])[]
  /** Circles already committed or being dragged (a detail's), drawn dashed. */
  circles?: readonly { c: Paper; r: number }[]
}

/**
 * A tool's reading of the pen (the pen model of the 3D sketch tools): it aims while it is down, and acts when it lifts
 * (Commit on release). Positions are paper points. A finger never reaches a PenTool: it pans.
 */
export interface PenTool {
  down(p: Paper): void
  move(p: Paper): void
  up(p: Paper): void
  /** The pen left the view or the tool was changed: drop what was aimed. */
  cancel(): void
  ghost(): Ghost | null
  /** A view being dragged and how far it has gone, so the sheet draws it there before the engine has moved it. */
  drag(): { owner: string; delta: Paper } | null
  /** What is lit up on the sheet now (card I4.8). */
  marks?(): readonly Mark[]
  /** What the person is asked next, when it depends on what the pen has done (it replaces the tool's hint); null for the tool's. */
  hint?(): string | null
  /** A choice to show over the hint, or null. */
  options?(): ToolOptions | null
}

/** One entry of a tool's list in the strip (a base view's orientations). */
export interface ToolChoice {
  id: string
  label: string
}

/** What the strip and the hint know of the drawing when they ask a tool. */
export interface ToolState {
  /** The chosen entry of the tool's list, or null. */
  choice: string | null
  selected: string | null
  /** The selected owner is a view. */
  selectedView: boolean
}

/**
 * A drawing tool, one module each. Either a pen tool (`pen`: it takes the pen while it is on) or an action (`run`: it
 * acts at once on the selection). `choices` makes the strip button a group whose rows start the tool with that choice.
 */
export interface DrawingToolDef {
  id: string
  label: string
  /** The icon's name (an exported file or a path in tools/inlinePaths.ts). */
  icon: string
  choices?: readonly ToolChoice[]
  /** Whether the strip button is usable now (an action that needs a selection is dimmed without one). */
  enabled?(s: ToolState): boolean
  /** What the person is asked to do next, shown at the foot of the view while the tool is on. */
  hint?(s: ToolState): string
  pen?(session: ToolSession, choice: string | null): PenTool
  run?(session: ToolSession): void
}
