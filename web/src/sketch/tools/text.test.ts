import { expect, it, vi } from 'vitest'
import { chainEdges, drawSketch } from '../draw'
import { layoutSketch } from '../layout'
import { pickSketch } from '../pick'
import { SketchStore } from '../store'
import type { SketchTransport } from '../store'
import { openedMessage, rectAndCircle, statusOf } from '../testFixture'
import { parseOutlines } from '../wire'
import { TextTools } from './text'

// Text (card I3.9): the dialog's session, the letters drawn from the server's outlines, and the box that picks a text.

const withText = () => {
  const sk = rectAndCircle()
  sk.points['t1'] = [10, 10]
  sk.entities['tx'] = { type: 'text', p: 't1', text: 'FS', size: 10, font: 'Arial', bold: false, italic: true, angle: 15 }
  return sk
}
/** A box 8 wide and 10 high with a hole, as the server draws a letter: one polyline per edge, each ring's edges in order. */
const OUTLINES = {
  tx: [
    [[10, 10], [18, 10]], [[18, 10], [18, 20]], [[18, 20], [10, 20]], [[10, 20], [10, 10]],
    [[12, 12], [16, 12]], [[16, 12], [16, 18]], [[16, 18], [12, 18]], [[12, 18], [12, 12]],
  ],
}

function rig(sk = withText()) {
  const sent: Record<string, unknown>[] = []
  const listeners = new Set<(m: Record<string, unknown>) => void>()
  const transport: SketchTransport = { send: (m) => (sent.push(m), true), onSketch: (l) => (listeners.add(l), () => listeners.delete(l)), onHello: () => () => {} }
  const store = new SketchStore(transport)
  const dialog = { open: vi.fn(), close: vi.fn() }
  const tool = new TextTools({ sketch: store, transport, openDialog: dialog.open, closeDialog: dialog.close })
  tool.attach()
  const say = (m: Record<string, unknown>) => listeners.forEach((l) => l(m))
  say(openedMessage(sk, undefined, { outlines: OUTLINES }))
  store.chooseTool('text')
  return { sent, store, tool, say, dialog }
}

it('the outlines of a text are drawn as its letters and counted; a text without outlines is not drawn', () => {
  const sk = withText()
  const drawn = drawSketch(sk, statusOf(sk), parseOutlines(OUTLINES))
  expect(drawn.texts).toHaveLength(1)
  expect(drawn.texts[0]!.loops).toHaveLength(2)
  expect(drawn.stats.texts).toBe(1)
  expect(drawn.strokes.some((s) => s.id === 'tx')).toBe(false)
  expect(drawSketch(sk, statusOf(sk)).texts).toHaveLength(0)
  expect(parseOutlines({ a: [[[0, 0], [1, 'x'], [2, 2]]], b: 'no' })).toEqual({ a: [[[0, 0], [2, 2]]] })
})

it('the edges of a text are chained into the loops of its letters, an edge turned round included', () => {
  expect(chainEdges(OUTLINES.tx as [number, number][][])).toHaveLength(2)
  expect(chainEdges([[[0, 0], [1, 0]], [[1, 1], [1, 0]], [[1, 1], [0, 0]]])).toEqual([[[0, 0], [1, 0], [1, 1]]])
  expect(chainEdges([[[0, 0], [1, 0]], [[5, 5], [6, 5]]])).toHaveLength(2)
})

it('a text is picked by the box round its letters, a pen far from every box picks nothing', () => {
  const sk = withText()
  const layout = layoutSketch(drawSketch(sk, statusOf(sk), parseOutlines(OUTLINES)), ([u, v]) => ({ x: u * 10, y: -v * 10 }))
  // the middle of the hole of the letter is inside the box
  expect(pickSketch(layout, 140, -150, 'pen')).toEqual({ kind: 'entity', id: 'tx' })
  expect(pickSketch(layout, 300, -100, 'pen')).toBeNull()
})

it('a Commit on empty sketch opens the dialog on a new text; Accept sends sketch.text with the fields; the answer closes it', () => {
  const r = rig()
  r.store.commitTools(null, [20, 30], 'pen', 0.1)
  expect(r.dialog.open).toHaveBeenCalledTimes(1)
  const d = r.tool.getState().dialog!
  expect(d.entity).toBeNull()
  expect(d.at).toEqual([20, 30])
  expect(d.form).toMatchObject({ text: '', size: 10, font: 'Arial', bold: false, italic: false, angle: 0 })
  // nothing typed: it says so and sends nothing
  r.tool.accept()
  expect(r.tool.getState().dialog!.error).toMatch(/Type the text/)
  expect(r.sent).toEqual([])
  r.tool.setForm({ text: 'FS', size: 12, bold: true, angle: 30 })
  r.tool.accept()
  expect(r.sent).toEqual([{ type: 'sketch.text', at: [20, 30], text: 'FS', size: 12, font: 'Arial', bold: true, italic: false, angle: 30 }])
  r.say({ ...openedMessage(withText(), undefined, { outlines: OUTLINES }), type: 'sketch.changed', made: { entity: 'tx', point: 't1', font: 'Arial', used: 'DejaVu Sans', fallback: true } })
  expect(r.tool.getState().dialog).toBeNull()
  expect(r.dialog.close).toHaveBeenCalledTimes(1)
  expect(r.tool.getState().hint).toMatch(/Arial is not installed/)
  // the next text starts with the size and style of this one
  r.store.commitTools(null, [40, 30], 'pen', 0.1)
  expect(r.tool.getState().dialog!.form).toMatchObject({ text: '', size: 12, bold: true, angle: 30 })
})

it('a Commit on a text opens the dialog on its fields; Accept sends sketch.text.set; a refusal stays in the dialog', () => {
  const r = rig()
  r.store.commitTools({ kind: 'entity', id: 'tx' }, [14, 15], 'pen', 0.1)
  const d = r.tool.getState().dialog!
  expect(d.entity).toBe('tx')
  expect(d.form).toEqual({ text: 'FS', size: 10, font: 'Arial', bold: false, italic: true, angle: 15 })
  expect(r.store.getState().selected).toEqual([{ kind: 'entity', id: 'tx' }])
  r.tool.setForm({ size: 20 })
  r.tool.accept()
  expect(r.sent).toEqual([{ type: 'sketch.text.set', entity: 'tx', text: 'FS', size: 20, font: 'Arial', bold: false, italic: true, angle: 15 }])
  r.say({ type: 'error', for: 'sketch.text.set', message: 'set_text.size: must be a number above 0' })
  expect(r.tool.getState().dialog!.error).toBe('set_text.size: must be a number above 0')
  expect(r.tool.getState().dialog!.pending).toBe(false)
  r.tool.cancel()
  expect(r.tool.getState().dialog).toBeNull()
  expect(r.store.getState().selected).toEqual([])
})

it('a Commit on a point puts the corner on it; a second Commit moves the corner and keeps what was typed; another tool closes the dialog', () => {
  const r = rig()
  r.store.commitTools({ kind: 'point', id: 'p3' }, [59, 47], 'pen', 0.1)
  expect(r.tool.getState().dialog!.at).toEqual([60, 48])
  r.tool.setForm({ text: 'Hi' })
  r.store.commitTools(null, [5, 5], 'pen', 0.1)
  expect(r.tool.getState().dialog!.at).toEqual([5, 5])
  expect(r.tool.getState().dialog!.form.text).toBe('Hi')
  expect(r.dialog.open).toHaveBeenCalledTimes(1)
  r.store.chooseTool('line')
  expect(r.tool.getState().dialog).toBeNull()
  expect(r.dialog.close).toHaveBeenCalledTimes(1)
})
