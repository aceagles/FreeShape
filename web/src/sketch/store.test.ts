import { expect, it } from 'vitest'
import { samePlane } from './plane'
import { SketchStore, selectionText, statusText } from './store'
import type { SketchTransport } from './store'
import { openedMessage, rectAndCircle, statusOf, TILTED } from './testFixture'
import { parseSketchView } from './wire'

function rig() {
  const sent: Record<string, unknown>[] = []
  let sketch: (m: Record<string, unknown>) => void = () => {}
  let hello: () => void = () => {}
  let ok = true
  const transport: SketchTransport = {
    send: (m) => (ok ? (sent.push(m), true) : false),
    onSketch: (l) => ((sketch = l), () => {}),
    onHello: (l) => ((hello = l), () => {}),
  }
  const store = new SketchStore(transport)
  return { store, sent, say: (m: Record<string, unknown>) => sketch(m), hello: () => hello(), down: () => (ok = false) }
}

it('open sends sketch.open with the Document and the target; the answer opens the sketch in 2D', () => {
  const r = rig()
  r.store.open({ document: 'd1', tab: 't1', plane: { kind: 'std', name: 'Front' } })
  expect(r.sent).toEqual([{ type: 'sketch.open', document: 'd1', tab: 't1', plane: { kind: 'std', name: 'Front' } }])
  expect(r.store.getState().opening).toBe(true)
  r.say(openedMessage())
  const s = r.store.getState()
  expect(s.open).toBe(true)
  expect(s.opening).toBe(false)
  expect(s.nav).toBe('2d')
  expect(s.view?.name).toBe('Sketch 2')
  expect(Object.keys(s.view!.sketch.entities)).toHaveLength(6)
})

it('a changed message replaces the sketch and keeps the frame the open gave', () => {
  const r = rig()
  r.store.open({ document: 'd1', tab: 't1', feature: 'f1' })
  r.say(openedMessage(rectAndCircle(), TILTED))
  const data = rectAndCircle()
  delete data.entities['e5']
  r.say({ type: 'sketch.changed', document: 'd1', tab: 't1', feature: null, name: 'Sketch 2', plane: {}, sketch: data, status: statusOf(data), can_undo: true, can_redo: false })
  const v = r.store.getState().view!
  expect(v.frame).toEqual(TILTED)
  expect(v.canUndo).toBe(true)
  expect(v.sketch.entities['e5']).toBeUndefined()
})

it('an item a step removed is dropped from the selection', () => {
  const r = rig()
  r.store.open({ document: 'd1', tab: 't1', feature: 'f1' })
  r.say(openedMessage())
  r.store.setMulti(true)
  r.store.select({ kind: 'entity', id: 'e5' })
  r.store.select({ kind: 'point', id: 'p1' })
  const data = rectAndCircle()
  delete data.entities['e5']
  r.say({ type: 'sketch.changed', document: 'd1', tab: 't1', feature: null, name: 'S', plane: {}, sketch: data, status: statusOf(data), can_undo: true, can_redo: false })
  expect(r.store.getState().selected).toEqual([{ kind: 'point', id: 'p1' }])
})

it('selection: single mode replaces, Multi toggles, a tap on nothing clears in single mode only', () => {
  const r = rig()
  r.store.open({ document: 'd1', tab: 't1', feature: 'f1' })
  r.say(openedMessage())
  r.store.select({ kind: 'point', id: 'p1' })
  r.store.select({ kind: 'point', id: 'p2' })
  expect(r.store.getState().selected).toEqual([{ kind: 'point', id: 'p2' }])
  r.store.select(null)
  expect(r.store.getState().selected).toEqual([])
  r.store.setMulti(true)
  r.store.select({ kind: 'point', id: 'p1' })
  r.store.select({ kind: 'entity', id: 'e1' })
  r.store.select(null)
  expect(r.store.getState().selected).toHaveLength(2)
  r.store.select({ kind: 'point', id: 'p1' })
  expect(r.store.getState().selected).toEqual([{ kind: 'entity', id: 'e1' }])
})

it('commit and cancel close the sketch; an error is kept as a sentence and the sketch stays open', () => {
  const r = rig()
  r.store.open({ document: 'd1', tab: 't1', feature: 'f1' })
  r.say(openedMessage())
  r.store.commit()
  expect(r.sent.at(-1)).toEqual({ type: 'sketch.commit' })
  r.say({ type: 'error', for: 'sketch.commit', message: 'The Document is read-only.' })
  expect(r.store.getState().open).toBe(true)
  expect(r.store.getState().error).toBe('The Document is read-only.')
  r.say({ type: 'sketch.committed', document: 'd1', tab: 't1', feature: 'f9', rebuilt: [], revision: 4 })
  expect(r.store.getState().open).toBe(false)
  expect(r.store.getState().committed).toBe(4)
  r.store.open({ document: 'd1', tab: 't1', feature: 'f1' })
  r.say(openedMessage())
  r.store.cancel()
  expect(r.sent.at(-1)).toEqual({ type: 'sketch.cancel' })
  r.say({ type: 'sketch.cancelled', document: 'd1', tab: 't1', feature: null })
  expect(r.store.getState().open).toBe(false)
})

it('a reconnect asks for the sketch again, and the answer keeps the mode and the selection', () => {
  const r = rig()
  r.store.open({ document: 'd1', tab: 't1', feature: 'f1' })
  r.say(openedMessage())
  r.store.setNav('3d')
  r.store.select({ kind: 'point', id: 'p1' })
  r.hello()
  expect(r.sent.at(-1)).toEqual({ type: 'sketch.state' })
  const state: Record<string, unknown> = { ...openedMessage(), type: 'sketch.state' }
  delete state['revision']
  r.say(state)
  expect(r.store.getState().nav).toBe('3d')
  expect(r.store.getState().selected).toEqual([{ kind: 'point', id: 'p1' }])
})

it('with the connection down, opening says so', () => {
  const r = rig()
  r.down()
  r.store.open({ document: 'd1', tab: 't1', feature: 'f1' })
  expect(r.store.getState().opening).toBe(false)
  expect(r.store.getState().error).toMatch(/connection/)
})

it('words for the selection and the solve status', () => {
  expect(selectionText([])).toBe('Nothing selected')
  expect(selectionText([{ kind: 'point', id: 'a' }])).toBe('1 point')
  expect(selectionText([{ kind: 'point', id: 'a' }, { kind: 'point', id: 'b' }, { kind: 'entity', id: 'c' }])).toBe('2 points, 1 item')
  const data = rectAndCircle()
  const view = (st: ReturnType<typeof statusOf>) => parseSketchView(openedMessage(data, undefined, { status: st }))!
  expect(statusText(view(statusOf(data, 'free')))).toEqual({ text: '6 items free', tone: 'free' })
  expect(statusText(view(statusOf(data, 'defined')))).toEqual({ text: 'Fully defined', tone: 'defined' })
  expect(statusText(view(statusOf(data, 'free', { e1: 'conflicting' })))).toEqual({ text: '1 conflicting', tone: 'conflicting' })
  const bad = statusOf(data, 'defined', { e1: 'conflicting' })
  bad.constraints['k1'] = 'conflicting'
  expect(statusText(view(bad))).toEqual({ text: '2 conflicting', tone: 'conflicting' })
})

it('parseSketchView refuses a message without a sketch or a frame', () => {
  expect(parseSketchView({ type: 'sketch.opened', document: 'd', tab: 't' })).toBeNull()
  const m = openedMessage()
  delete m['frame']
  expect(parseSketchView(m)).toBeNull()
})

it('a frame message replaces the frame, the edges and the revision together and leaves the sketch, the selection and the tool (FS-78)', () => {
  const r = rig()
  r.store.open({ document: 'd1', tab: 't1', feature: 'f1' })
  const old = [{ pick: { part: 'P1', index: 7 }, points: [[0, 0], [5, 0]], height: 0 }]
  r.say(openedMessage(rectAndCircle(), undefined, { edges: old }))
  r.store.chooseTool('line')
  r.store.setDrawing(1)
  r.store.setSelection([{ kind: 'entity', id: 'e1' }])
  r.store.setPreview({ kind: 'trim', from: [0, 0], to: [1, 0] })
  const before = r.store.getState()
  const edges = [{ pick: { part: 'P1', index: 2 }, points: [[0, 0], [5, 0]], height: 0 }]
  r.say({ type: 'sketch.frame', document: 'd1', tab: 't1', feature: 'f1', frame: TILTED, edges, revision: 9 })
  const s = r.store.getState()
  expect(s.view?.edges).toEqual(edges)
  expect(s.view?.frame).toEqual(TILTED)
  expect(s.view?.revision).toBe(9)
  expect(s.view?.sketch).toBe(before.view?.sketch)
  expect(s.selected).toBe(before.selected)
  expect([s.tool, s.toolSeq, s.drawing, s.openSeq, s.faceSeq]).toEqual([before.tool, before.toolSeq, before.drawing, before.openSeq, before.faceSeq])
  expect(s.preview).toEqual({ kind: 'trim', from: [0, 0], to: [1, 0] }) // only a model edge's preview came from the old list
  // one for another tab, or one that is malformed, changes nothing
  r.say({ type: 'sketch.frame', document: 'd1', tab: 't2', feature: null, frame: TILTED, edges: [], revision: 10 })
  r.say({ type: 'sketch.frame', document: 'd1', tab: 't1', feature: null, edges: [], revision: 10 })
  expect(r.store.getState()).toBe(s)
  // a step's answer has no edges of its own: the refreshed ones stay
  r.say({ ...openedMessage(), type: 'sketch.changed', frame: undefined, edges: undefined, revision: undefined })
  expect(r.store.getState().view?.edges).toEqual(edges)
  expect(r.store.getState().view?.revision).toBe(9)
})

it('a frame message with no sketch open is ignored', () => {
  const r = rig()
  r.say({ type: 'sketch.frame', document: 'd1', tab: 't1', feature: null, frame: TILTED, edges: [], revision: 2 })
  expect(r.store.getState().open).toBe(false)
  expect(r.store.getState().view).toBeNull()
})

// FS-78: the plane change is a step of the session, so it also arrives through Undo and Redo, as a whole `sketch.state`
it('a plane change that arrives through undo is followed: the view faces the plane again, and what the undo removed is not selected', () => {
  const r = rig()
  r.store.open({ document: 'd1', tab: 't1', plane: { kind: 'std', name: 'Front' } })
  r.say(openedMessage())
  r.store.select({ kind: 'entity', id: 'e5' })
  const before = r.store.getState()
  const data = rectAndCircle()
  delete data.entities['e5']
  r.say({ ...openedMessage(data, TILTED), type: 'sketch.state', plane: { kind: 'std', name: 'Top' }, can_redo: true })
  const s = r.store.getState()
  expect(s.view!.plane).toEqual({ kind: 'std', name: 'Top' })
  expect(s.view!.frame).toEqual(TILTED)
  expect(s.openSeq).toBe(before.openSeq + 1)
  expect(s.faceSeq).toBe(before.faceSeq + 1)
  expect(s.selected).toEqual([])
  expect(s.view!.canRedo).toBe(true)
})

it('the same plane with its keys in another order is not a plane change', () => {
  expect(samePlane({ kind: 'std', name: 'Top' }, { name: 'Top', kind: 'std' })).toBe(true)
  expect(samePlane({ kind: 'std', name: 'Top' }, { kind: 'std', name: 'Front' })).toBe(false)
  expect(samePlane({ kind: 'face', face: { part: 'F2/1', name: 'Face4' }, origin: [1, 2, 3] }, { origin: [1, 2, 3], face: { name: 'Face4', part: 'F2/1' }, kind: 'face' })).toBe(true)
  expect(samePlane({ kind: 'face', origin: [1, 2, 3] }, { kind: 'face', origin: [1, 2, 4] })).toBe(false)
  expect(samePlane(null, { kind: 'std', name: 'Top' })).toBe(false)
  const r = rig()
  r.store.open({ document: 'd1', tab: 't1', plane: { kind: 'std', name: 'Front' } })
  r.say(openedMessage())
  const before = r.store.getState()
  r.say({ ...openedMessage(), type: 'sketch.state', plane: { name: 'Front', kind: 'std' } })
  expect(r.store.getState().openSeq).toBe(before.openSeq)
  expect(r.store.getState().faceSeq).toBe(before.faceSeq)
})
