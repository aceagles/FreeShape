import { act, cleanup, render, screen } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { attachKeys } from './keys'
import { Modal } from '../shell/Modal'
import { usePadEditor } from '../pad/usePadEditor'

/*
 * Keys typed in someone else's field (FS-78): a feedback widget the proxy injects keeps its comment box in a shadow root on a
 * host <div> beside the app's root. Its keydowns reach window retargeted to the host, and the pad and the keymap took them.
 */

let root: HTMLElement
let off: (() => void) | null = null
const extra: Element[] = []

beforeEach(() => {
  root = document.createElement('div')
  root.id = 'root'
  document.body.append(root)
})
afterEach(() => {
  off?.()
  off = null
  cleanup()
  root.remove()
  for (const el of extra.splice(0)) el.remove()
})

/** A keydown as the browser sends one: from the element, bubbling, crossing shadow roots. */
const press = (from: EventTarget, key: string, init: KeyboardEventInit = {}): KeyboardEvent => {
  const e = new KeyboardEvent('keydown', { key, bubbles: true, cancelable: true, composed: true, ...init })
  act(() => void from.dispatchEvent(e))
  return e
}

/** The widget: a host beside the app's root, a focused textarea in its shadow root. */
function widget(mode: ShadowRootMode, tag = 'div'): { host: HTMLElement; box: HTMLTextAreaElement } {
  const host = document.createElement(tag)
  document.body.append(host)
  extra.push(host)
  const box = document.createElement('textarea')
  host.attachShadow({ mode }).append(box)
  box.focus()
  return { host, box }
}

function outsideInput(): HTMLInputElement {
  const el = document.createElement('input')
  document.body.append(el)
  extra.push(el)
  el.focus()
  return el
}

function Pad({ onCommit, onCancel }: { onCommit: (t: string) => void; onCancel: () => void }) {
  const editor = usePadEditor({ value: '25 mm', onCommit, onCancel })
  return (
    <div>
      <output data-testid="value">{editor.text}</output>
      <canvas data-testid="canvas" tabIndex={0} />
      <input data-testid="own" />
    </div>
  )
}

function pad() {
  const onCommit = vi.fn()
  const onCancel = vi.fn()
  render(<Pad onCommit={onCommit} onCancel={onCancel} />, { container: root })
  return { onCommit, onCancel, text: () => screen.getByTestId('value').textContent }
}

describe('the number pad and keys typed in a field that is not the app’s', () => {
  it('leaves keys from a textarea in an open shadow root alone', () => {
    const { onCommit, onCancel, text } = pad()
    const { box } = widget('open')
    for (const k of ['7', 'a', ' ', 'Backspace']) expect(press(box, k).defaultPrevented).toBe(false)
    press(box, 'Enter')
    press(box, 'Escape')
    expect(text()).toBe('25 mm')
    expect(onCommit).not.toHaveBeenCalled()
    expect(onCancel).not.toHaveBeenCalled()
  })

  it('leaves keys from a closed shadow root alone, where only the host is visible', () => {
    const { text } = pad()
    const { box } = widget('closed')
    expect(press(box, '7').defaultPrevented).toBe(false)
    expect(text()).toBe('25 mm')
  })

  it('leaves keys from a plain input outside the app’s root alone', () => {
    const { onCommit, text } = pad()
    const el = outsideInput()
    for (const k of ['7', 'Backspace']) expect(press(el, k).defaultPrevented).toBe(false)
    press(el, 'Enter')
    expect(text()).toBe('25 mm')
    expect(onCommit).not.toHaveBeenCalled()
  })

  it('leaves keys alone when the event is sent to window while a field outside the root has the focus', () => {
    const { text } = pad()
    widget('closed')
    press(window, '7')
    expect(text()).toBe('25 mm')
  })

  it('still takes keys with the focus on the body, the canvas, or a field of the app', () => {
    const { onCommit, text } = pad()
    expect(press(document.body, '1').defaultPrevented).toBe(true)
    expect(text()).toBe('1')
    const canvas = screen.getByTestId('canvas')
    canvas.focus()
    expect(press(canvas, '2').defaultPrevented).toBe(true)
    expect(text()).toBe('12')
    press(window, '3')
    expect(text()).toBe('123')
    const own = screen.getByTestId('own')
    own.focus()
    press(own, '4')
    expect(text()).toBe('1234')
    press(canvas, 'Enter')
    expect(onCommit).toHaveBeenCalledWith('1234')
  })

  it('still takes a key whose element left the page on the way (a field of the app that closed itself)', () => {
    const { text } = pad()
    const own = screen.getByTestId('own')
    own.addEventListener('keydown', () => own.remove())
    expect(press(own, '5').defaultPrevented).toBe(true)
    expect(text()).toBe('5')
  })

  it('takes keys again once the focus is back in the app', () => {
    const { text } = pad()
    const { box } = widget('open')
    press(box, '7')
    box.blur()
    press(document.body, '8')
    expect(text()).toBe('8')
  })
})

describe('the keymap and keys typed in a field that is not the app’s', () => {
  const keys = () => {
    const cancel = vi.fn()
    const del = vi.fn()
    const extrude = vi.fn()
    off = attachKeys({ cancel, delete: del, extrude }, { Escape: 'cancel', Backspace: 'delete', 'Shift+E': 'extrude' })
    return { cancel, del, extrude }
  }

  it('runs nothing for keys from a textarea in an open or a closed shadow root', () => {
    const { cancel, del, extrude } = keys()
    for (const mode of ['open', 'closed'] as const) {
      const { box } = widget(mode)
      expect(press(box, 'Backspace').defaultPrevented).toBe(false)
      expect(press(box, 'Escape').defaultPrevented).toBe(false)
      expect(press(box, 'E', { shiftKey: true, code: 'KeyE' }).defaultPrevented).toBe(false)
    }
    expect(cancel).not.toHaveBeenCalled()
    expect(del).not.toHaveBeenCalled()
    expect(extrude).not.toHaveBeenCalled()
  })

  it('runs nothing for keys from an input outside the app’s root, or from a custom element inside it', () => {
    const { del } = keys()
    press(outsideInput(), 'Backspace')
    const host = document.createElement('feedback-widget')
    root.append(host)
    host.attachShadow({ mode: 'closed' }).append(document.createElement('textarea'))
    press(host, 'Backspace')
    expect(del).not.toHaveBeenCalled()
  })

  it('still runs shortcuts from the body, the window, and a canvas or a button of the app', () => {
    const { cancel, del, extrude } = keys()
    const canvas = document.createElement('canvas')
    const button = document.createElement('button')
    root.append(canvas, button)
    expect(press(document.body, 'Escape').defaultPrevented).toBe(true)
    expect(press(window, 'Backspace').defaultPrevented).toBe(true)
    expect(press(canvas, 'E', { shiftKey: true, code: 'KeyE' }).defaultPrevented).toBe(true)
    press(button, 'Escape')
    expect(cancel).toHaveBeenCalledTimes(2)
    expect(del).toHaveBeenCalledTimes(1)
    expect(extrude).toHaveBeenCalledTimes(1)
  })

  it('still stands aside for a field of the app', () => {
    const { del } = keys()
    const own = document.createElement('input')
    root.append(own)
    press(own, 'Backspace')
    expect(del).not.toHaveBeenCalled()
  })
})

describe('Escape in a field that is not the app’s', () => {
  it('does not close a modal; Escape in the modal’s own field does', () => {
    const onClose = vi.fn()
    render(
      <Modal title="Rename" onClose={onClose}>
        <input data-testid="name" />
      </Modal>,
      { container: root },
    )
    press(widget('open').box, 'Escape')
    press(widget('closed').box, 'Escape')
    press(outsideInput(), 'Escape')
    expect(onClose).not.toHaveBeenCalled()
    const name = screen.getByTestId('name')
    name.focus()
    press(name, 'Escape')
    expect(onClose).toHaveBeenCalledTimes(1)
  })
})
