import { useState } from 'react'
import { NumberPad, PadField } from '../pad/NumberPad'
import { usePadEditor } from '../pad/usePadEditor'
import type { DrawingTools } from './tools/store'
import type { NumberRequest } from './tools/types'
import '../sketch/sketch.css'

/**
 * The content of the dialog area while a drawing tool asks for a number (the detail view's factor): the value on the pad,
 * docked at the foot of the column as for a feature's number. Enter hands the text to the tool, which may refuse it (the
 * words show above the pad); Cancel closes the pad and the tool carries on with the number it had.
 */
export function NumberAsk({ req, tools }: { req: NumberRequest; tools: DrawingTools }) {
  const [refusal, setRefusal] = useState<string | null>(null)
  const editor = usePadEditor({
    value: req.value,
    onCommit: (text) => setRefusal(req.commit(text)),
    onCancel: () => tools.closePad(),
  })
  return (
    <>
      <PadField editor={editor} label={req.label} />
      {refusal !== null && (
        <div className="dimension-refusal" role="alert" data-testid="number-ask-refusal">
          {refusal}
        </div>
      )}
      <NumberPad editor={editor} />
    </>
  )
}
