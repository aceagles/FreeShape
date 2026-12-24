import { act, cleanup, fireEvent, render, screen, within } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import { ConnectionStore, type SocketLike } from '../net/connection'
import { Shell } from '../shell/Shell'
import { NumberPad, PAD_KEYS, PadField } from './NumberPad'
import { openText, reduce } from './editor'
import { usePadEditor } from './usePadEditor'
import type { PadOptions } from './usePadEditor'

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
})

function Harness(opts: PadOptions) {
  const editor = usePadEditor(opts)
  return (
    <>
      <PadField editor={editor} label="Depth" />
      <NumberPad editor={editor} />
    </>
  )
}

function setup(over: Partial<PadOptions> = {}) {
  const onCommit = vi.fn()
  const onCancel = vi.fn()
  render(<Harness value="" variables={['depth', 'width']} onCommit={onCommit} onCancel={onCancel} {...over} />)
  const tap = (...names: string[]) => names.forEach((n) => act(() => screen.getByRole('button', { name: n }).click()))
  const text = () => screen.getByTestId('pad-text').textContent + (screen.getByTestId('pad-field').lastElementChild?.textContent ?? '')
  return { onCommit, onCancel, tap, text }
}

it('1 2 . 5 mm Enter gives the text 12.5 mm and one commit', () => {
  const { onCommit, tap, text } = setup()
  tap('1', '2', 'Decimal point', '5', 'mm')
  expect(text()).toBe('12.5 mm')
  tap('Enter')
  expect(onCommit).toHaveBeenCalledTimes(1)
  expect(onCommit).toHaveBeenCalledWith('12.5 mm')
})

it('Enter twice in a row commits once', () => {
  const { onCommit, tap } = setup()
  tap('4', 'Enter', 'Enter')
  expect(onCommit).toHaveBeenCalledTimes(1)
})

it('Cancel restores the value the field had when the pad opened', () => {
  const { onCancel, onCommit, tap, text } = setup({ value: '25 mm' })
  expect(text()).toBe('25 mm')
  tap('7', 'Plus', '8')
  expect(text()).toBe('7+8')
  tap('Cancel')
  expect(text()).toBe('25 mm')
  expect(onCancel).toHaveBeenCalledTimes(1)
  expect(onCommit).not.toHaveBeenCalled()
})

it('the opening value is replaced by a digit, and carried on by an operator', () => {
  const a = setup({ value: '25 mm' })
  a.tap('3')
  expect(a.text()).toBe('3')
  cleanup()
  const b = setup({ value: '25' })
  b.tap('Multiply', '2')
  expect(b.text()).toBe('25*2')
})

it('the # key lists the variables passed in and inserts the chosen one', () => {
  const { tap, text } = setup({ value: '25 mm', variables: ['depth', 'wall_thickness'] })
  expect(screen.queryByTestId('pad-variables')).toBeNull()
  tap('Variables')
  const list = within(screen.getByTestId('pad-variables'))
  expect(list.getAllByRole('option').map((o) => o.textContent)).toEqual(['#depth', '#wall_thickness'])
  act(() => list.getByRole('option', { name: '#wall_thickness' }).click())
  expect(text()).toBe('#wall_thickness')
  expect(screen.queryByTestId('pad-variables')).toBeNull()
  tap('Multiply', '2')
  expect(text()).toBe('#wall_thickness*2')
})

it('says so when no variable is in scope', () => {
  const { tap } = setup({ variables: [] })
  tap('Variables')
  expect(screen.getByText('No variables in scope')).toBeTruthy()
})

it('the field contains no input, textarea or contenteditable element', () => {
  const { tap } = setup({ value: '25 mm' })
  tap('Variables')
  expect(document.body.querySelectorAll('input, textarea, select, [contenteditable]').length).toBe(0)
  expect(screen.getByTestId('pad-field').tagName).toBe('DIV')
})

it('has the 25 keys of the layout, each named', () => {
  setup()
  expect(PAD_KEYS.length).toBe(25)
  expect(screen.getByTestId('pad').querySelectorAll('.pad-key').length).toBe(25)
  for (const n of ['Backspace', 'Change sign', 'Variables', 'mm', 'deg', 'in', 'Cancel', 'Enter', 'Open bracket', 'Close bracket']) {
    expect(screen.getByRole('button', { name: n })).toBeTruthy()
  }
})

it('a hardware keyboard types into the same field', () => {
  const { onCommit, text } = setup({ value: '25 mm' })
  const key = (k: string) => act(() => void fireEvent.keyDown(window, { key: k }))
  for (const k of ['1', '2', '.', '5', ' ', 'm', 'm']) key(k)
  expect(text()).toBe('12.5 mm')
  key('Backspace')
  expect(text()).toBe('12.5 m')
  key('ArrowLeft')
  key('9')
  expect(text()).toBe('12.5 9m')
  key('Enter')
  expect(onCommit).toHaveBeenCalledWith('12.5 9m')
})

it('Escape on a hardware keyboard cancels', () => {
  const { onCancel } = setup({ value: '5' })
  act(() => void fireEvent.keyDown(window, { key: 'Escape' }))
  expect(onCancel).toHaveBeenCalledTimes(1)
})

it('stops listening to the keyboard once unmounted', () => {
  const { onCommit } = setup({ value: '5' })
  cleanup()
  fireEvent.keyDown(window, { key: 'Enter' })
  expect(onCommit).not.toHaveBeenCalled()
})

it('a unit replaces a unit, and sign flips a number or wraps an expression', () => {
  let s = openText('')
  const run = (...a: Parameters<typeof reduce>[1][]) => a.forEach((x) => (s = reduce(s, x)))
  run({ kind: 'insert', text: '5' }, { kind: 'unit', unit: 'mm' }, { kind: 'unit', unit: 'in' })
  expect(s.text).toBe('5 in')
  run({ kind: 'sign' })
  expect(s.text).toBe('-5 in')
  run({ kind: 'sign' })
  expect(s.text).toBe('5 in')
  s = openText('')
  run({ kind: 'variable', name: 'mm' }, { kind: 'unit', unit: 'mm' })
  expect(s.text).toBe('#mm mm')
  s = openText('')
  run({ kind: 'insert', text: '2' }, { kind: 'insert', text: '+' }, { kind: 'insert', text: '3' }, { kind: 'sign' })
  expect(s.text).toBe('-(2+3)')
  run({ kind: 'sign' })
  expect(s.text).toBe('2+3')
})

// ---- one press, one key: the event sequences a finger, a mouse and the keyboard give (press.ts) ----

/** Lay the key out at (100, 100), 50 x 46, as jsdom lays nothing out. */
function keyAt(name: string) {
  const key = screen.getByRole('button', { name })
  key.getBoundingClientRect = () => new DOMRect(100, 100, 50, 46)
  return key
}
const at = (x: number, y: number, pointerId = 1) => ({ pointerType: 'touch', pointerId, clientX: x, clientY: y })

it('a touch that gives pointerdown and pointerup but no click presses the key once', () => {
  const { text } = setup()
  const key = keyAt('7')
  fireEvent.pointerDown(key, at(120, 120))
  fireEvent.pointerUp(key, at(124, 117)) // the finger slid a few pixels: iPadOS sends no click
  expect(text()).toBe('7')
})

it('a tap that also gives a click presses the key once, and the click reaches nothing else', () => {
  const { text } = setup()
  const key = keyAt('7')
  const seen = vi.fn()
  document.body.addEventListener('click', seen)
  fireEvent.pointerDown(key, at(120, 120))
  fireEvent.pointerUp(key, at(120, 120))
  fireEvent.click(key, { detail: 1, clientX: 120, clientY: 120 })
  document.body.removeEventListener('click', seen)
  expect(text()).toBe('7')
  expect(seen).not.toHaveBeenCalled()
})

it('a mouse press and click presses the key once, and only the left button does', () => {
  const { text } = setup()
  const key = keyAt('7')
  const mouse = { pointerType: 'mouse', pointerId: 1, clientX: 120, clientY: 120 }
  fireEvent.pointerDown(key, { ...mouse, button: 0 })
  fireEvent.pointerUp(key, { ...mouse, button: 0 })
  fireEvent.click(key, { detail: 1, clientX: 120, clientY: 120 })
  expect(text()).toBe('7')
  fireEvent.pointerDown(key, { ...mouse, button: 2 })
  fireEvent.pointerUp(key, { ...mouse, button: 2 })
  expect(text()).toBe('7')
})

it('Enter or Space on a focused key (a click with no pointer) presses it once', () => {
  const { text } = setup()
  fireEvent.click(keyAt('7'), { detail: 0 })
  expect(text()).toBe('7')
})

it('the keyboard presses a key straight after a tap on it', () => {
  const { text } = setup()
  const key = keyAt('7')
  fireEvent.pointerDown(key, at(120, 120))
  fireEvent.pointerUp(key, at(120, 120))
  fireEvent.click(key, { detail: 0 })
  expect(text()).toBe('77')
})

it('a press let go clearly outside the key does not press it, nor does a cancelled one', () => {
  const { text } = setup()
  const key = keyAt('7')
  fireEvent.pointerDown(key, at(120, 120))
  fireEvent.pointerUp(key, at(120, 200)) // a touch's lift comes to the key it went down on
  expect(text()).toBe('')
  fireEvent.pointerDown(key, at(120, 120))
  fireEvent.pointerCancel(key, at(120, 120))
  fireEvent.pointerUp(key, at(120, 120))
  expect(text()).toBe('')
})

it('a mouse pressed elsewhere and let go on a key does not press it', () => {
  const { text } = setup()
  const mouse = { pointerType: 'mouse', pointerId: 1, button: 0, clientX: 120, clientY: 120 }
  fireEvent.pointerDown(keyAt('7'), mouse)
  fireEvent.pointerUp(document.body, mouse) // let go off the key: the press is over
  fireEvent.pointerUp(keyAt('7'), mouse) // a later press that began somewhere else ends here
  expect(text()).toBe('')
})

it('two fast taps on one key press it twice, whether or not their clicks come', () => {
  const { text } = setup()
  const key = keyAt('7')
  for (let i = 0; i < 2; i++) {
    fireEvent.pointerDown(key, at(120, 120))
    fireEvent.pointerUp(key, at(120, 120))
  }
  expect(text()).toBe('77')
  for (let i = 0; i < 2; i++) {
    fireEvent.pointerDown(key, at(120, 120))
    fireEvent.pointerUp(key, at(120, 120))
    fireEvent.click(key, { detail: 1, clientX: 120, clientY: 120 })
  }
  expect(text()).toBe('7777')
})

it('two fingers that overlap (the second down before the first lifts) press both keys, in the order they lift', () => {
  const { text } = setup()
  const one = keyAt('1')
  const two = keyAt('2')
  fireEvent.pointerDown(one, at(120, 120, 1))
  fireEvent.pointerDown(two, at(120, 120, 2))
  fireEvent.pointerUp(one, at(120, 120, 1))
  fireEvent.pointerUp(two, at(120, 120, 2))
  expect(text()).toBe('12')
})

it('a variable chip takes a tap that gives no click, once', () => {
  const { tap, text } = setup({ variables: ['depth'] })
  tap('Variables')
  const chip = screen.getByRole('option', { name: '#depth' })
  fireEvent.pointerDown(chip, at(0, 0))
  fireEvent.pointerUp(chip, at(0, 0))
  expect(text()).toBe('#depth')
})

it('Enter pressed by a tap commits once, and the tap\'s click does not reach what is under the closed pad', () => {
  const { onCommit, tap } = setup()
  tap('4')
  const seen = vi.fn()
  document.body.addEventListener('click', seen)
  const enter = keyAt('Enter')
  fireEvent.pointerDown(enter, at(120, 120))
  fireEvent.pointerUp(enter, at(120, 120))
  fireEvent.click(document.body, { detail: 1, clientX: 121, clientY: 119 })
  document.body.removeEventListener('click', seen)
  expect(onCommit).toHaveBeenCalledTimes(1)
  expect(seen).not.toHaveBeenCalled()
})

// ---- in the shell: docked in the dialog area, and a tap on it never reaches the viewport ----

class Sock implements SocketLike {
  readyState = 1
  onopen: SocketLike['onopen'] = null
  onmessage: SocketLike['onmessage'] = null
  onclose: SocketLike['onclose'] = null
  onerror: SocketLike['onerror'] = null
  send() {}
  close() {}
}

it('the pad docks at the foot of the dialog area, and its taps reach neither the viewport nor the selection', () => {
  vi.stubGlobal('fetch', async () => new Response('', { status: 404 }))
  const store = new ConnectionStore({ clientId: 'abcdefgh', url: 'ws://t/ws', createSocket: () => new Sock(), visible: () => true, pingMs: 3_600_000, backoff: () => 3_600_000 })
  store.start()
  render(<Shell store={store} documentId="d" onLeave={() => {}} />)
  act(() => window.__freeshape?.openPadDemo({ value: '25 mm' }))
  const dialog = screen.getByRole('dialog')
  const pad = screen.getByTestId('pad')
  expect(dialog.lastElementChild?.contains(pad)).toBe(true)
  expect(screen.getByTestId('left-column').contains(pad)).toBe(true)

  const viewport = screen.getByTestId('shell-viewport')
  const seen = vi.fn()
  for (const t of ['pointerdown', 'pointerup', 'pointermove', 'click']) viewport.addEventListener(t, seen)
  const rev = window.__freeshape!.shell.selection.getState().revision
  const key = screen.getByRole('button', { name: '5' })
  fireEvent.pointerDown(key, { pointerType: 'touch', pointerId: 1 })
  fireEvent.pointerUp(key, { pointerType: 'touch', pointerId: 1 })
  fireEvent.click(key, { detail: 1 })
  expect(seen).not.toHaveBeenCalled()
  expect(window.__freeshape!.shell.selection.getState().revision).toBe(rev)
  expect(screen.getByTestId('pad-text').textContent).toBe('5')

  act(() => screen.getByRole('button', { name: 'Enter' }).click())
  expect(screen.queryByRole('dialog')).toBeNull()
  expect(window.__freeshape?.padResult()).toEqual({ committed: true, text: '5' })
  store.stop()
})
