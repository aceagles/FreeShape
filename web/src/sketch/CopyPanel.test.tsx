import { act, cleanup, fireEvent, render, screen, within } from '@testing-library/react'
import { afterEach, expect, it } from 'vitest'
import { MODE_KEY, ModeProvider } from '../shell/mode'
import type { SketchHit } from './pick'
import { SketchStore } from './store'
import type { SketchTransport } from './store'
import { openedMessage, rectAndCircle } from './testFixture'
import { CopyActions, CopyPanel } from './CopyPanel'
import { CopyTools } from './tools/copy'

// The pattern panel (card I14.3) in each mode: Tablet mode takes the numbers on the pad and has no native input; Desktop
// mode types them in I9.16's fields, Enter in Instances moves to Spacing, Enter there accepts, Tab moves between them, and
// a pen opens the pad. Above the numbers are the two selection boxes of FS-78: the entities and the centre or direction.

afterEach(() => {
  cleanup()
  window.localStorage.removeItem(MODE_KEY)
})

const E = (id: string): SketchHit => ({ kind: 'entity', id })

function open(mode: 'tablet' | 'desktop', opts: { answerFirst?: boolean } = {}) {
  window.localStorage.setItem(MODE_KEY, mode)
  const sent: Record<string, unknown>[] = []
  const listeners = new Set<(m: Record<string, unknown>) => void>()
  const transport: SketchTransport = {
    send: (m) => (sent.push(m), true),
    onSketch: (l) => (listeners.add(l), () => listeners.delete(l)),
    onHello: () => () => {},
  }
  const store = new SketchStore(transport)
  const tool = new CopyTools({ sketch: store, transport, variables: () => [] })
  tool.attach()
  const say = (m: Record<string, unknown>) => act(() => listeners.forEach((l) => l(m)))
  say(openedMessage(rectAndCircle()))
  act(() => store.setSelection([E('e5')]))
  act(() => store.chooseTool('sk_lpattern'))
  act(() => void store.commitTools(E('e1'), [70, -2], mode === 'desktop' ? 'mouse' : 'pen', 0.1))
  render(
    <ModeProvider>
      <CopyActions tool={tool} />
      <CopyPanel tool={tool} variables={[]} />
    </ModeProvider>,
  )
  // the server's opening spacing
  const answer = (made: Record<string, unknown>) => {
    const last = sent.filter((m) => m['preview'] === true).at(-1)!
    say({ type: 'sketch.previewed', for: last['type'], id: last['id'], made, outlines: [] })
  }
  if (opts.answerFirst !== false) answer({ entities: ['e8'], spacing: 25 })
  const previews = () => sent.filter((m) => m['preview'] === true)
  const accepted = () => sent.filter((m) => m['type'] === 'sketch.linear_pattern' && m['preview'] !== true)
  return { tool, store, sent, previews, accepted, answer }
}

const panel = () => screen.getByTestId('copy-panel')
const key = (name: string) => fireEvent.click(within(screen.getByTestId('pad')).getByRole('button', { name }))

it('Tablet mode: no pad until a number is tapped; a tap on Instances opens it, a tap on Spacing moves the pad to it, every key previews, and no native input is in the panel', () => {
  const r = open('tablet')
  expect(panel().querySelector('input, textarea, [contenteditable]')).toBeNull()
  // the picks come first: the pad does not cover the boxes when the panel opens
  expect(screen.queryByTestId('pad')).toBeNull()
  fireEvent.click(within(panel()).getByRole('button', { name: /^Instances, 3/ }))
  expect(screen.getByRole('textbox', { name: 'Instances, editing on the pad' })).toBeTruthy()
  key('4')
  expect(r.previews().at(-1)).toMatchObject({ count: 4, spacing: 25 })
  key('Enter')
  expect(screen.queryByTestId('pad')).toBeNull()
  // Spacing shows the server's value with its unit; a tap opens the pad on it
  const spacing = within(panel()).getByRole('button', { name: /^Spacing, 25 mm/ })
  fireEvent.click(spacing)
  expect(screen.getByRole('textbox', { name: 'Spacing (mm), editing on the pad' })).toBeTruthy()
  r.answer({ entities: ['e8'], spacing: 25 })
  key('1')
  key('2')
  r.answer({ entities: ['e8'], spacing: 1 })
  expect(r.previews().at(-1)).toMatchObject({ count: 4, spacing: 12 })
  expect(panel().querySelector('input, textarea, [contenteditable]')).toBeNull()
  key('Enter')
  fireEvent.click(screen.getByRole('button', { name: 'Accept' }))
  expect(r.accepted()).toHaveLength(1)
  expect(r.accepted()[0]).toMatchObject({ count: 4, spacing: 12 })
})

it('Tablet mode: Cancel on the pad puts the opening text back; Instances of 1 is marked and Accept is off', () => {
  const r = open('tablet')
  fireEvent.click(within(panel()).getByRole('button', { name: /^Instances, 3/ }))
  key('7')
  expect(r.tool.getState().panel!.count.text).toBe('7')
  key('Cancel')
  expect(r.tool.getState().panel!.count.text).toBe('3')
  fireEvent.click(within(panel()).getByRole('button', { name: /^Instances, 3/ }))
  r.answer({ entities: ['e8'] })
  const before = r.sent.length
  key('1')
  expect(r.sent).toHaveLength(before)
  expect(within(panel()).getByRole('alert').textContent).toBe('A whole number, 2 or more.')
  expect((screen.getByRole('button', { name: 'Accept' }) as HTMLButtonElement).disabled).toBe(true)
  // the header's Cancel (the first; the pad has its own) closes the panel with nothing sent
  fireEvent.click(screen.getAllByRole('button', { name: 'Cancel' })[0]!)
  expect(r.tool.getState().panel).toBeNull()
  expect(r.sent).toHaveLength(before)
})

function typeInto(input: HTMLInputElement, text: string) {
  fireEvent.pointerDown(input, { pointerId: 1, pointerType: 'mouse', button: 0 })
  act(() => input.focus())
  fireEvent.change(input, { target: { value: text } })
}

it('Desktop mode: Instances has the focus, a mouse click types in place, Enter in Instances moves to Spacing, Enter there accepts', () => {
  const r = open('desktop')
  expect(screen.queryByTestId('pad')).toBeNull()
  const count = within(panel()).getByRole('textbox', { name: 'Instances' }) as HTMLInputElement
  const spacing = within(panel()).getByRole('textbox', { name: 'Spacing' }) as HTMLInputElement
  expect(document.activeElement).toBe(count)
  expect(spacing.value).toBe('25')
  typeInto(count, '4')
  fireEvent.keyDown(count, { key: 'Enter' })
  expect(r.previews().at(-1)).toMatchObject({ count: 4, spacing: 25 })
  expect(document.activeElement).toBe(spacing)
  r.answer({ entities: ['e8'], spacing: 25 })
  fireEvent.change(spacing, { target: { value: '12' } })
  fireEvent.keyDown(spacing, { key: 'Enter' })
  expect(r.accepted()).toHaveLength(1)
  expect(r.accepted()[0]).toMatchObject({ count: 4, spacing: 12 })
})

it('Desktop mode: an opening spacing that arrives after Enter has moved the focus to Spacing is selected, so the typed spacing replaces it; text being typed is left alone', () => {
  // FS-78: a live pattern's preview goes through the solver, so its answer can be later than the keystrokes
  const r = open('desktop', { answerFirst: false })
  const count = within(panel()).getByRole('textbox', { name: 'Instances' }) as HTMLInputElement
  const spacing = within(panel()).getByRole('textbox', { name: 'Spacing' }) as HTMLInputElement
  expect(spacing.value).toBe('')
  typeInto(count, '2')
  fireEvent.keyDown(count, { key: 'Enter' })
  expect(document.activeElement).toBe(spacing)
  r.answer({ entities: ['e8'], spacing: 25 })
  expect(spacing.value).toBe('25')
  expect([spacing.selectionStart, spacing.selectionEnd]).toEqual([0, 2])
  cleanup()

  // the user was quicker than the answer: what they typed stays as typed, unselected, and is what is sent
  const q = open('desktop', { answerFirst: false })
  const count2 = within(panel()).getByRole('textbox', { name: 'Instances' }) as HTMLInputElement
  const spacing2 = within(panel()).getByRole('textbox', { name: 'Spacing' }) as HTMLInputElement
  typeInto(count2, '2')
  fireEvent.keyDown(count2, { key: 'Enter' })
  fireEvent.change(spacing2, { target: { value: '4' } })
  spacing2.setSelectionRange(1, 1)
  q.answer({ entities: ['e8'], spacing: 25 })
  expect(spacing2.value).toBe('4')
  expect([spacing2.selectionStart, spacing2.selectionEnd]).toEqual([1, 1])
  fireEvent.change(spacing2, { target: { value: '40' } })
  fireEvent.keyDown(spacing2, { key: 'Enter' })
  expect(q.accepted()[0]).toMatchObject({ count: 2, spacing: 40 })
})

it('Desktop mode: Enter on an invalid Instances stays; Tab moves between the rows; a pen tap opens the pad', () => {
  const r = open('desktop')
  const count = () => within(panel()).getByRole('textbox', { name: 'Instances' }) as HTMLInputElement
  const spacing = () => within(panel()).getByRole('textbox', { name: 'Spacing' }) as HTMLInputElement
  typeInto(count(), '2.5')
  fireEvent.keyDown(count(), { key: 'Enter' })
  expect(document.activeElement).toBe(count())
  expect(r.tool.getState().panel!.count.error).not.toBeNull()
  typeInto(count(), '5')
  fireEvent.keyDown(count(), { key: 'Tab' })
  expect(document.activeElement).toBe(spacing())
  fireEvent.keyDown(spacing(), { key: 'Tab' })
  expect(document.activeElement).toBe(count())
  expect(r.accepted()).toHaveLength(0)
  act(() => count().blur())
  fireEvent.pointerDown(spacing(), { pointerId: 2, pointerType: 'pen', button: 0 })
  expect(screen.getByTestId('pad')).toBeTruthy()
  expect(screen.getByRole('textbox', { name: 'Spacing (mm), editing on the pad' })).toBeTruthy()
  // Esc in a field is Cancel: nothing sent, the panel gone
  key('Enter')
  fireEvent.keyDown(count(), { key: 'Escape' })
  expect(r.tool.getState().panel).toBeNull()
  expect(r.accepted()).toHaveLength(0)
})

// ------------------------------------------------------------------------------------ the selection boxes (FS-78 item 21)

/** Circular pattern chosen with nothing selected, in the mode given; `tap` is a Commit in the sketch. */
function circular(mode: 'tablet' | 'desktop') {
  window.localStorage.setItem(MODE_KEY, mode)
  const sent: Record<string, unknown>[] = []
  const listeners = new Set<(m: Record<string, unknown>) => void>()
  const transport: SketchTransport = {
    send: (m) => (sent.push(m), true),
    onSketch: (l) => (listeners.add(l), () => listeners.delete(l)),
    onHello: () => () => {},
  }
  const store = new SketchStore(transport)
  const tool = new CopyTools({ sketch: store, transport, variables: () => [] })
  tool.attach()
  act(() => listeners.forEach((l) => l(openedMessage(rectAndCircle()))))
  act(() => store.chooseTool('sk_cpattern'))
  render(
    <ModeProvider>
      <CopyActions tool={tool} />
      <CopyPanel tool={tool} variables={[]} />
    </ModeProvider>,
  )
  const tap = (hit: SketchHit | null, uv: [number, number]) => act(() => void store.commitTools(hit, uv, mode === 'desktop' ? 'mouse' : 'pen', 0.1))
  const of = (preview: boolean) => sent.filter((m) => m['type'] === 'sketch.circular_pattern' && (m['preview'] === true) === preview)
  return { tool, store, sent, tap, of }
}
const entities = () => screen.getByTestId('sel-ids')
const centre = () => screen.getByTestId('sel-target')
const chips = (el: HTMLElement) => within(el).queryAllByTestId('sel-chip').map((c) => c.textContent)
const boxButton = (el: HTMLElement) => el.querySelector<HTMLButtonElement>('.dlg-sel-tap')!

for (const mode of ['tablet', 'desktop'] as const) {
  it(`${mode}: the panel has an Entities to pattern box and a Centre point box, drawn as a feature dialog's; several entities go into the first, one can be crossed out, the centre takes one point, and Accept sends them all`, () => {
    const r = circular(mode)
    expect(within(panel()).getByRole('group', { name: 'Entities to pattern' })).toBe(entities())
    expect(within(panel()).getByRole('group', { name: 'Centre point' })).toBe(centre())
    expect(entities().hasAttribute('data-active')).toBe(true)
    expect(centre().hasAttribute('data-active')).toBe(false)
    expect(screen.getByTestId('copy-need').textContent).toBe('Tap the entities to pattern in the sketch.')
    expect((screen.getByRole('button', { name: 'Accept' }) as HTMLButtonElement).disabled).toBe(true)
    r.tap(E('e1'), [30, 0])
    r.tap(E('e2'), [60, 20])
    r.tap(E('e5'), [40, 24])
    expect(chips(entities())).toEqual(['Line 1', 'Line 2', 'Circle 1'])
    expect(chips(centre())).toEqual([])
    expect(screen.getByTestId('copy-need').textContent).toBe('Still needed: the centre point. Tap Centre point, then pick it in the sketch.')
    // one is crossed out
    fireEvent.click(within(entities()).getByRole('button', { name: 'Remove Line 2' }))
    expect(chips(entities())).toEqual(['Line 1', 'Circle 1'])
    // the centre box tapped is the active one; the next taps go into it, and it holds one
    fireEvent.click(boxButton(centre()))
    expect(centre().hasAttribute('data-active')).toBe(true)
    expect(entities().hasAttribute('data-active')).toBe(false)
    // a click in the sketch takes the focus off the fields
    act(() => (document.activeElement as HTMLElement | null)?.blur())
    r.tap({ kind: 'point', id: 'p2' }, [60, 0])
    // Desktop mode: with both boxes filled the focus is on Instances, for count, Enter, angle, Enter
    if (mode === 'desktop') expect(document.activeElement).toBe(within(panel()).getByRole('textbox', { name: 'Instances' }))
    r.tap({ kind: 'point', id: 'p3' }, [60, 48])
    expect(chips(centre())).toEqual(['Point (60, 48)'])
    expect(chips(entities())).toEqual(['Line 1', 'Circle 1'])
    expect(screen.queryByTestId('copy-need')).toBeNull()
    fireEvent.click(screen.getByRole('button', { name: 'Accept' }))
    expect(r.of(false)).toHaveLength(1)
    expect(r.of(false)[0]).toMatchObject({ type: 'sketch.circular_pattern', ids: ['e1', 'e5'], centre: { at: [60, 48], point: 'p3' }, count: 6, angle: 360 })
    expect(r.of(false)[0]).not.toHaveProperty('preview')
  })
}

it('Tablet mode: with the pad open on a number, a tap in the sketch still goes into the active box, and a tap on a box puts the pad away and makes it the active one', () => {
  const r = circular('tablet')
  r.tap(E('e1'), [30, 0])
  fireEvent.click(within(panel()).getByRole('button', { name: /^Instances, 6/ }))
  expect(screen.getByTestId('pad')).toBeTruthy()
  // the pad has the number, the entities box still has the sketch
  r.tap(E('e2'), [60, 20])
  expect(chips(entities())).toEqual(['Line 1', 'Line 2'])
  key('8')
  expect(r.tool.getState().panel!.count.text).toBe('8')
  fireEvent.click(boxButton(centre()))
  expect(screen.queryByTestId('pad')).toBeNull()
  expect(r.tool.getState().panel!.count.text).toBe('8')
  expect(centre().hasAttribute('data-active')).toBe(true)
  r.tap({ kind: 'point', id: 'p2' }, [60, 0])
  expect(chips(centre())).toEqual(['Point (60, 0)'])
  expect(r.of(true).at(-1)).toMatchObject({ ids: ['e1', 'e2'], centre: { at: [60, 0], point: 'p2' }, count: 8 })
})

it('the click that follows the tap which chose the tool (no press on the panel before it) does nothing: no pad, no box change, no Cancel; after a press the panel takes clicks', () => {
  const r = circular('tablet')
  // the browser's click for the tap on the Draw list's row, landing on what the panel put under the finger
  fireEvent.click(within(panel()).getByRole('button', { name: /^Instances, 6/ }), { detail: 1 })
  expect(screen.queryByTestId('pad')).toBeNull()
  fireEvent.click(boxButton(centre()), { detail: 1 })
  expect(r.tool.getState().panel!.active).toBe('ids')
  fireEvent.click(screen.getByRole('button', { name: 'Cancel' }), { detail: 1 })
  expect(r.tool.getState().panel).not.toBeNull()
  // a real tap: the press, then its click
  fireEvent.pointerDown(boxButton(centre()))
  fireEvent.click(boxButton(centre()), { detail: 1 })
  expect(r.tool.getState().panel!.active).toBe('target')
  fireEvent.pointerDown(screen.getByRole('button', { name: 'Cancel' }))
  fireEvent.click(screen.getByRole('button', { name: 'Cancel' }), { detail: 1 })
  expect(r.tool.getState().panel).toBeNull()
})
