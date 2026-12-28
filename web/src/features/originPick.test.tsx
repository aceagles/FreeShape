import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { SelectionStore, planeItem } from '../selection/store'
import { sketchSite } from '../sketch/start'
import { MODE_KEY } from '../shell/mode'
import { Shell } from '../shell/Shell'
import { holderOf, makeStore, stubFetch, tab } from '../test/fakes'
import { displayReply } from '../test/displayServer'
import { fixture } from '../test/fixtures'
import { keyOf } from '../test/keys'

// FS-78 defect 1: in Desktop mode the Origin rows (Top, Front, Right) of the feature list could not be selected. A click on
// one acts as a click on the plane in the view (the desktop's `_tree_plane_clicked`).
vi.mock('three', async (orig) => {
  const three = await orig<typeof import('three')>()
  class FakeRenderer {
    setClearColor() {}
    setPixelRatio() {}
    setSize() {}
    render() {}
    dispose() {}
  }
  return { ...three, WebGLRenderer: FakeRenderer }
})

beforeEach(() => {
  window.localStorage.clear()
  vi.stubGlobal('ResizeObserver', class { observe() {} disconnect() {} })
})
afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
  window.localStorage.clear()
})

async function shell(mode: 'desktop' | 'tablet') {
  window.localStorage.setItem(MODE_KEY, mode)
  const { bytes } = fixture('bracket')
  stubFetch((c) => (displayReply(c, bytes, 'T1') ?? (undefined)))
  const { store, sock } = makeStore()
  store.watch('d')
  render(<Shell store={store} documentId="d" onLeave={() => {}} />)
  sock.say({ type: 'hello', client: 'abcdefgh', document: { id: 'd', name: 'Bracket' }, tabs: [tab('T1', 'studio', 'Part Studio 1')], read_only: false, holder: holderOf('x') })
  await screen.findByRole('list', { name: 'Features' })
  await waitFor(() => expect(window.__freeshapeViewport?.revision).toBe(fixture('bracket').outputs.revision))
  return { store, sock }
}

const key = (chord: string) => act(() => void window.dispatchEvent(new KeyboardEvent('keydown', { bubbles: true, cancelable: true, ...keyOf(chord) })))
const selected = () => window.__freeshape!.shell.selection.getState().items.map((i) => i.id)
const originRow = (name: string) => document.querySelector<HTMLElement>(`[data-origin="${name}"]`)!

describe('the Origin rows in Desktop mode', () => {
  it('a click on Top selects the Top plane, marks its row, and Shift+S then opens a sketch on Top', async () => {
    const { store, sock } = await shell('desktop')
    expect(originRow('Top').tagName).toBe('BUTTON')
    fireEvent.click(originRow('Top'))
    expect(selected()).toEqual(['plane|Top'])
    expect(originRow('Top').getAttribute('aria-current')).toBe('true')
    expect(originRow('Front').getAttribute('aria-current')).toBeNull()
    key('Shift+S')
    expect(sock.sent.at(-1)).toEqual({ type: 'sketch.open', document: 'd', tab: 'T1', plane: { kind: 'std', name: 'Top' } })
    store.stop()
  })

  it('a click on another Origin row replaces the selection, as the desktop list does', async () => {
    const { store } = await shell('desktop')
    fireEvent.click(originRow('Top'))
    fireEvent.click(originRow('Right'))
    expect(selected()).toEqual(['plane|Right'])
    expect(originRow('Top').getAttribute('aria-current')).toBeNull()
    expect(originRow('Right').getAttribute('aria-current')).toBe('true')
    store.stop()
  })

  it('Tablet mode has the Origin rows too, and an eye hides its plane (FS-78: no way to hide the origin by touch)', async () => {
    const { store } = await shell('tablet')
    for (const name of ['Top', 'Front', 'Right']) expect(originRow(name)).not.toBeNull()
    // a tap on a row selects its plane, as in Desktop mode
    fireEvent.click(originRow('Right'))
    await waitFor(() => expect(selected()).toEqual(['plane|Right']))
    expect(originRow('Right').getAttribute('aria-current')).toBe('true')
    // the row is named for what it is: the Sketch tool's plane prompt has buttons named Top, Front and Right
    expect(screen.getByRole('button', { name: 'Right plane' })).toBe(originRow('Right'))
    expect(screen.queryByRole('button', { name: 'Right' })).toBeNull()
    const eye = (name: string) => document.querySelector<HTMLElement>(`[data-origin-eye="${name}"]`)!
    const row = (name: string) => document.querySelector<HTMLElement>(`[data-origin-row="${name}"]`)!
    expect(row('Front').hasAttribute('data-hidden')).toBe(false)
    expect(eye('Front').getAttribute('aria-label')).toBe('Hide Front plane')
    fireEvent.click(eye('Front'))
    await waitFor(() => expect(row('Front').hasAttribute('data-hidden')).toBe(true))
    expect(eye('Front').getAttribute('aria-label')).toBe('Show Front plane')
    expect(row('Top').hasAttribute('data-hidden')).toBe(false)
    fireEvent.click(eye('Front'))
    await waitFor(() => expect(row('Front').hasAttribute('data-hidden')).toBe(false))
    store.stop()
  })
})

describe('SelectionStore.listPick', () => {
  it('with no dialog the plane becomes the selection, and the sketch site is that plane', () => {
    const s = new SelectionStore()
    s.set([planeItem('Front'), planeItem('Right')])
    s.listPick(planeItem('Top'))
    expect(s.getState().items.map((i) => i.id)).toEqual(['plane|Top'])
    expect(sketchSite(s.getState().items)).toEqual({ plane: { kind: 'std', name: 'Top' } })
  })

  it("while a dialog has the view the plane goes to the active field when the field takes planes, and nowhere when it does not", () => {
    const s = new SelectionStore()
    s.enterDialog()
    const picker = vi.fn()
    s.setFieldPicker(picker)
    s.setPickFilter(['plane', 'face'])
    s.listPick(planeItem('Front'))
    expect(picker).toHaveBeenCalledWith(planeItem('Front'))
    picker.mockClear()
    s.setPickFilter(['edge'])
    s.listPick(planeItem('Front'))
    expect(picker).not.toHaveBeenCalled()
    expect(s.getState().items).toEqual([])
  })
})
