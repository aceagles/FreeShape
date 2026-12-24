import { useSyncExternalStore } from 'react'
import { NumberPad, PadField } from '../pad/NumberPad'
import { usePadEditor } from '../pad/usePadEditor'
import type { ShellApi } from '../shell/ShellContext'
import type { OffsetPadState, OffsetTools } from './tools/offset'
import './sketch.css'

/** The distance of Offset on the pad, with the Both sides toggle, in the dialog area as the corner Fillet's radius is (card I3.6). */
export function OffsetPad({ tool, variables }: { tool: OffsetTools; variables: readonly string[] }) {
  const { pad } = useSyncExternalStore(tool.subscribe, tool.getState)
  if (pad === null) return null
  return <PadSession key={pad.seq} pad={pad} tool={tool} variables={variables} />
}

function PadSession({ pad, tool, variables }: { pad: OffsetPadState; tool: OffsetTools; variables: readonly string[] }) {
  const editor = usePadEditor({ value: pad.value, variables, onCommit: tool.padCommit, onCancel: tool.padCancel, onChange: tool.padChange, active: !pad.pending })
  return (
    <>
      <PadField editor={editor} label="Distance" />
      <div className="dlg-segments offset-sides" data-testid="offset-sides">
        <button type="button" role="switch" aria-checked={pad.both} aria-label="Both sides" className="dlg-segment" onClick={() => tool.setBoth(!pad.both)}>
          Both sides
        </button>
      </div>
      {pad.error !== null && (
        <div className="dimension-refusal" role="alert" data-testid="offset-refusal">
          {pad.error}
        </div>
      )}
      <NumberPad editor={editor} />
    </>
  )
}

/** What Offset wants next, over the view's top left under the chips. */
export function OffsetHint({ tool }: { tool: OffsetTools }) {
  const { hint } = useSyncExternalStore(tool.subscribe, tool.getState)
  if (hint === null) return null
  return (
    <div className="sketch-hint" role="status" data-testid="offset-hint">
      {hint}
    </div>
  )
}

/** Opens and closes the distance pad in the shell's dialog area; the shell binds its current API and variables after each render. */
export class OffsetDock {
  private api: ShellApi | null = null
  private variables: readonly string[] = []

  bind(api: ShellApi, variables: readonly string[]): void {
    this.api = api
    this.variables = variables
  }
  readonly open = (tool: OffsetTools): void => this.api?.openDialog('Offset', <OffsetPad tool={tool} variables={this.variables} />)
  readonly close = (): void => this.api?.closeDialog()
}
