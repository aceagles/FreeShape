import { NumberPad, PadField } from '../../pad/NumberPad'
import { usePadEditor } from '../../pad/usePadEditor'

/**
 * A selected dimension's value override on the pad (card I4.8), in the dialog area as the 3D dialogs' numbers are: the
 * field opens on the override, or on the value shown when there is none. Enter sends what was typed (an empty field shows
 * the value again); Cancel leaves it.
 */
export function DimensionValuePad({ value, label, onCommit, onCancel }: { value: string; label: string; onCommit: (text: string) => void; onCancel: () => void }) {
  const editor = usePadEditor({ value, onCommit, onCancel })
  return (
    <div className="sheet-dim-pad" data-testid="sheet-dim-pad">
      <PadField editor={editor} label={label} testId="sheet-dim-field" />
      <p className="sheet-dim-pad-note">The text shown instead of the measured value. Delete it all and press Enter for the value again.</p>
      <NumberPad editor={editor} />
    </div>
  )
}
