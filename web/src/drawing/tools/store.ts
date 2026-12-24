import { useSyncExternalStore } from 'react'
import type { NumberRequest } from './types'

/** What the Drawing tab's strip and sheet share: the tool that is on (a strip id such as `base:front`), the selected owner, and the last refusal. */
export interface DrawingToolState {
  tool: string | null
  selected: string | null
  /** The selected owner is a view (not an annotation). */
  selectedView: boolean
  /** The message of the last edit the server refused; cleared by the next tool or edit. */
  error: string | null
  /** What the tool in progress asks for next, in place of its own hint; null for the tool's. */
  hint: string | null
}

/** Opens and closes the pad in the shell's dialog area; the shell sets it. */
export interface PadHost {
  open(req: NumberRequest): void
  close(): void
}

export class DrawingTools {
  private state: DrawingToolState = { tool: null, selected: null, selectedView: false, error: null, hint: null }
  private padHost: PadHost | null = null
  private padOpen = false
  /** What runs an action tool (a tool with `run`): the sheet view sets it, as only it has the session. */
  action: ((id: string) => void) | null = null
  setAction(fn: ((id: string) => void) | null): void {
    this.action = fn
  }
  private readonly listeners = new Set<() => void>()

  readonly subscribe = (l: () => void): (() => void) => {
    this.listeners.add(l)
    return () => this.listeners.delete(l)
  }
  readonly getState = (): DrawingToolState => this.state

  private set(patch: Partial<DrawingToolState>): void {
    const next = { ...this.state, ...patch }
    if (next.tool === this.state.tool && next.selected === this.state.selected && next.selectedView === this.state.selectedView && next.error === this.state.error && next.hint === this.state.hint) return
    this.state = next
    for (const l of this.listeners) l()
  }

  /** Turn a tool on; the one that is on, again, turns it off. */
  choose(tool: string | null): void {
    this.closePad()
    this.set({ tool: tool === this.state.tool ? null : tool, error: null, hint: null })
  }
  setHint(hint: string | null): void {
    this.set({ hint })
  }
  setPadHost(host: PadHost | null): void {
    this.padHost = host
  }
  openPad(req: NumberRequest): void {
    this.padOpen = true
    this.padHost?.open(req)
  }
  closePad(): void {
    if (!this.padOpen) return
    this.padOpen = false
    this.padHost?.close()
  }
  setSelected(selected: string | null, isView: boolean): void {
    this.set({ selected, selectedView: selected !== null && isView })
  }
  setError(error: string | null): void {
    this.set({ error })
  }
  /** Back to Select with nothing selected: another tab's sheet is on screen. */
  reset(): void {
    this.closePad()
    this.set({ tool: null, selected: null, selectedView: false, error: null, hint: null })
  }
}

export const useDrawingTools = (store: DrawingTools): DrawingToolState => useSyncExternalStore(store.subscribe, store.getState)
