import { useCallback, useContext, useEffect, useRef, useState } from 'react'
import { ShellContext } from '../shell/ShellContext'
import type { DrawingOutputs } from '../wire'
import { ownerLabel } from './sheet'
import { SheetController } from './sheetController'
import type { HandleSpot } from './sheetController'
import { parseToolId } from './tools'
import { dimensionTextEdit, dimensionValueEdit, DIM_TYPES } from './tools/dimension'
import { DimensionValuePad } from './tools/DimensionValuePad'
import { TextPrompt } from '../shell/TextPrompt'
import { DragHandle } from './tools/DragHandle'
import { moveViewEdit, MOVE_MIN } from './tools/move'
import { useDrawingTools } from './tools/store'
import type { DrawingTools } from './tools/store'
import { ToolOptionsBar } from './tools/ToolOptionsBar'
import type { Paper, PenTool, ToolOptions, ToolSession } from './tools/types'
import './sheetView.css'

/**
 * The view of a Drawing tab (card I4.2): its sheet, drawn from the outputs' items. One finger pans, two fingers
 * pinch-zoom, a double tap fits the sheet; a tap selects the view or annotation under it, which the chip top left
 * names. The top right corner is left clear for the tab's menu button. With a drawing tool on (card I4.5, `tools`) the
 * pen and mouse go to the tool, a hint at the foot says what it wants, and a selected view has a Drag handle for a finger.
 * `send` posts one drawing edit.
 */
export function SheetView({ outputs, tools, send }: { outputs: DrawingOutputs | null; tools: DrawingTools; send: (edit: Record<string, unknown>) => Promise<void> }) {
  const host = useRef<HTMLDivElement>(null)
  const canvas = useRef<HTMLCanvasElement>(null)
  const controller = useRef<SheetController | null>(null)
  const session = useRef<ToolSession | null>(null)
  const latest = useRef({ outputs, send })
  const [selected, setSelected] = useState<string | null>(null)
  const [failed, setFailed] = useState<string | null>(null)
  const [handle, setHandle] = useState<HandleSpot | null>(null)
  const [prompt, setPrompt] = useState<{ title: string; label: string; answer: (text: string | null) => void } | null>(null)
  const state = useDrawingTools(tools)
  // the pen tool that is on, read again after each thing the pen does (its hint and options follow its picks)
  const pen = useRef<PenTool | null>(null)
  const [penSays, setPenSays] = useState<{ hint: string | null; options: ToolOptions | null }>({ hint: null, options: null })
  const penChanged = useCallback(() => setPenSays({ hint: pen.current?.hint?.() ?? null, options: pen.current?.options?.() ?? null }), [])
  const shell = useContext(ShellContext)

  useEffect(() => {
    latest.current = { outputs, send }
  })

  useEffect(() => {
    const el = host.current
    const cv = canvas.current
    if (!el || !cv) return
    let c: SheetController
    try {
      c = new SheetController(
        cv,
        (owner) => {
          setSelected(owner)
          tools.setSelected(owner, owner !== null && (latest.current.outputs?.views.some((v) => v.id === owner) ?? false))
        },
        setHandle,
        penChanged,
      )
    } catch (e) {
      // eslint-disable-next-line react-hooks/set-state-in-effect
      setFailed(e instanceof Error ? e.message : 'the 2D canvas is not available')
      return
    }
    controller.current = c
    session.current = {
      outputs: () => latest.current.outputs,
      selected: () => tools.getState().selected,
      select: (owner) => c.select(owner),
      viewAt: (p) => c.viewAt(p),
      boxOf: (owner) => c.boxOf(owner),
      send: (edit) =>
        latest.current.send(edit).then(
          () => tools.setError(null),
          (e: unknown) => {
            tools.setError(e instanceof Error ? e.message : String(e))
            throw e
          },
        ),
      ask: (title, label) => new Promise((resolve) => setPrompt({ title, label, answer: resolve })),
      done: () => tools.choose(tools.getState().tool),
      scale: () => c.scale,
      near: (px) => px / c.scale,
      hint: (text) => tools.setHint(text),
      askNumber: (req) => tools.openPad(req),
      closeNumber: () => tools.closePad(),
    }
    tools.setAction((id) => {
      const def = parseToolId(id)?.tool
      if (def?.run && session.current) def.run(session.current)
    })
    const size = () => c.resize(el.clientWidth, el.clientHeight)
    size()
    const ro = new ResizeObserver(size)
    ro.observe(el)
    return () => {
      ro.disconnect()
      c.dispose()
      controller.current = null
      session.current = null
      tools.setAction(null)
    }
  }, [tools, penChanged])

  useEffect(() => {
    controller.current?.setOutputs(outputs)
  }, [outputs, failed])

  // another tab's sheet: back to Select with nothing selected
  const tab = outputs?.tab ?? null
  useEffect(() => {
    tools.reset()
  }, [tab, tools])

  // the tool that is on takes the pen
  useEffect(() => {
    const parsed = state.tool === null ? null : parseToolId(state.tool)
    const s = session.current
    pen.current = parsed?.tool.pen && s ? parsed.tool.pen(s, parsed.choice) : null
    controller.current?.setPenTool(pen.current, state.tool)
  }, [state.tool, failed])

  const error = outputs?.errors[''] ?? null
  const label = selected !== null && outputs !== null ? ownerLabel(selected, outputs.views, outputs.annots) : null
  const parsed = state.tool === null ? null : parseToolId(state.tool)
  const hint = state.hint ?? penSays.hint ?? parsed?.tool.hint?.({ choice: parsed.choice, selected: state.selected, selectedView: state.selectedView }) ?? null
  const options = penSays.options
  const dimension = selected !== null ? (outputs?.annots.find((a) => a.id === selected && DIM_TYPES.includes(a.type)) ?? null) : null
  const openValuePad = () => {
    if (dimension === null || shell === null || window.__freeshapeSheet === undefined) return
    const shown = dimension.text ?? window.__freeshapeSheet.texts(dimension.id)[0] ?? ''
    const id = dimension.id
    shell.openDialog(
      'Dimension value',
      <DimensionValuePad
        value={shown}
        label={`Dimension ${id}`}
        onCommit={(text) => {
          shell.closeDialog()
          // the value as shown, untouched, is no override
          if (dimension.text === undefined && text === shown) return
          session.current?.send(dimensionValueEdit(id, text.trim())).catch(() => undefined)
        }}
        onCancel={() => shell.closeDialog()}
      />,
    )
  }
  const dragBy = (dx: number, dy: number): Paper => {
    const k = controller.current?.scale ?? 1
    return [dx / k, -dy / k]
  }
  return (
    <div ref={host} className="sheet-view" data-testid="sheet-view">
      <canvas ref={canvas} className="sheet-view-canvas" data-testid="sheet-canvas" />
      {outputs !== null && (
        <div className="sheet-chip" data-testid="sheet-chip" data-empty={label === null || undefined}>
          <span className="sheet-chip-swatch" aria-hidden="true" />
          <span className="sheet-chip-text" data-testid="sheet-selection">
            {label ?? 'Nothing selected'}
          </span>
          {dimension !== null && shell !== null && (
            <button type="button" className="sheet-chip-clear" data-testid="sheet-dim-value" onClick={openValuePad}>
              Value
            </button>
          )}
          <button type="button" className="sheet-chip-clear" data-testid="sheet-clear" disabled={label === null} onClick={() => controller.current?.select(null)}>
            Clear
          </button>
        </div>
      )}
      {handle !== null && (
        <DragHandle
          x={handle.x}
          y={handle.y}
          label={handle.kind === 'text' ? 'Drag to move the dimension text' : undefined}
          onDrag={(dx, dy) => controller.current?.setHandleDrag({ owner: handle.owner, delta: dragBy(dx, dy), textOnly: handle.kind === 'text' })}
          onEnd={(dx, dy, cancelled) => {
            controller.current?.setHandleDrag(null)
            const delta = dragBy(dx, dy)
            if (cancelled || Math.hypot(delta[0], delta[1]) < MOVE_MIN) return
            if (handle.kind === 'view') {
              session.current?.send(moveViewEdit(handle.owner, delta)).catch(() => undefined)
              return
            }
            // a dimension's text: its stored position moves by the drag
            const pos = latest.current.outputs?.annots.find((a) => a.id === handle.owner)?.pos
            if (pos) session.current?.send(dimensionTextEdit(handle.owner, [pos[0] + delta[0], pos[1] + delta[1]])).catch(() => undefined)
          }}
        />
      )}
      {prompt !== null && (
        <TextPrompt
          title={prompt.title}
          label={prompt.label}
          confirmLabel="Place"
          maxLength={200}
          onSubmit={(text) => {
            prompt.answer(text)
            setPrompt(null)
          }}
          onCancel={() => {
            prompt.answer(null)
            setPrompt(null)
          }}
        />
      )}
      <div className="sheet-bottom">
        {options !== null && (
          <ToolOptionsBar
            options={options}
            onChange={() => {
              penChanged()
              controller.current?.redraw()
            }}
          />
        )}
        {hint !== null && (
          <p className="sheet-hint" data-testid="sheet-hint">
            {hint}
          </p>
        )}
        {state.error !== null && (
          <p className="sheet-view-error" data-testid="sheet-edit-error">
            {state.error}
          </p>
        )}
        {error !== null && (
          <p className="sheet-view-error" data-testid="sheet-error">
            {error}
          </p>
        )}
        {failed && <p className="sheet-view-error">The sheet could not be drawn: {failed}</p>}
      </div>
    </div>
  )
}
