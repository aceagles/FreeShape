import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { StepInsertReply } from '../files/filesApi'
import { MODE_KEY } from '../shell/mode'
import type { Mode } from '../shell/mode'
import { Shell } from '../shell/Shell'
import { holderOf, makeStore, stubFetch, tab } from '../test/fakes'
import { displayReply } from '../test/displayServer'
import type { Call } from '../test/fakes'
import { FakeXhr, installFakeXhr } from '../test/fakeXhr'
import { registerView, viewOnScreen } from '../viewport/viewCommands'
import type { AssemblyController } from './controller'

// FS-78 defect 2: a STEP inserted into an Assembly could land outside the view, and the view was not refitted. The desktop fits
// after every insert (assembly_ui.py `insert_step`: `vp.fit()`); the client fits once the new instances are drawn.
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
  installFakeXhr()
})
afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
  window.localStorage.clear()
})

const fixture = (name: string): ArrayBuffer => {
  const b = readFileSync(resolve(process.cwd(), 'fixtures', name))
  return b.buffer.slice(b.byteOffset, b.byteOffset + b.byteLength) as ArrayBuffer
}
const TABS = [tab('T1', 'studio', 'hinge_parts'), tab('T2', 'assembly', 'hinge')]
const REPLY = (ids: string[]): StepInsertReply => ({ document: 'd', tab: { id: 'T2' }, rebuilt: ['T2'], tabs: TABS, instances: ids.map((id) => ({ id, name: id })) })
const ROOTS = { roots: [{ name: 'lib', files: 1, max_upload: 1000 }], export_roots: [] }
const ENTRY = { id: 'e1', name: 'Bolt', file: 'bolt.step', path: 'bolt.step', size: 100, description: '', tags: [], licence: null, authors: null, url: null }
const step = (name: string) => new File(['x'.repeat(13)], name)

async function shell(mode: Mode) {
  window.localStorage.setItem(MODE_KEY, mode)
  stubFetch((c: Call) => {
    if (c.url === '/files') return { json: ROOTS }
    if (c.url.startsWith('/files/lib')) return { json: { root: 'lib', dir: '', q: '', dirs: [], entries: [ENTRY], total: 1, offset: 0, limit: 200 } }
    {
      const shown = displayReply(c, fixture('hinge.studio.fsw'), 'T1')
      if (shown) return shown
    }
    {
      const shown = displayReply(c, fixture('hinge.assembly.fsw'))
      if (shown) return shown
    }
    if (c.method === 'POST' && c.url === '/documents/d/tabs/T2/import') return { json: REPLY(['L1']) }
    if (c.url.endsWith('/assembly/types')) return { json: { document: 'd', tab: 'T2', mates: [{ id: 'fastened', label: 'Fastened', help: 'h', freedoms: [] }], relations: [{ id: 'linear', label: 'Linear', help: 'h' }] } }
    return undefined
  })
  const { store, sock } = makeStore()
  store.watch('d')
  render(<Shell store={store} documentId="d" onLeave={() => {}} />)
  sock.say({ type: 'hello', client: 'abcdefgh', document: { id: 'd', name: 'Hinge' }, tabs: TABS, read_only: false, holder: holderOf('x') })
  fireEvent.click(await screen.findByRole('button', { name: 'hinge' }))
  await screen.findByTestId('instance-list')
  await waitFor(() => expect(Object.keys(window.__freeshapeAssembly?.placements ?? {}).length).toBeGreaterThan(0))
  return { store }
}

/** Stand in for the view on screen, to see what the shell asks of it. */
function spyView() {
  const fitWhenShown = vi.fn()
  const release = registerView({ setStandardView: () => {}, fit: () => {}, fitWhenShown })
  return { fitWhenShown, release }
}
const openPanel = async () => {
  fireEvent.click((document.querySelector('.desktop-toolbar [data-tool="insert"]') ?? document.querySelector('.tool-strip > [data-tool="insert"]')) as HTMLButtonElement)
  return screen.findByTestId('insert-panel')
}

describe('AssemblyController.fitWhenShown', () => {
  it('fits at once when the instances are drawn, and waits while one of them is not', async () => {
    const { store } = await shell('desktop')
    const c = viewOnScreen() as AssemblyController
    const drawn = Object.keys(window.__freeshapeAssembly!.placements)
    const fit = vi.spyOn(c, 'fit')
    c.fitWhenShown([drawn[0]!, 'not-yet'])
    expect(fit).not.toHaveBeenCalled()
    c.fitWhenShown(drawn)
    expect(fit).toHaveBeenCalledTimes(1)
    store.stop()
  })

  it('an insert still fits after the person has moved the view (the automatic fits keep a moved view, eb5ff2b; an insert is asked for)', async () => {
    const { store } = await shell('desktop')
    const c = viewOnScreen() as AssemblyController
    const fitted = JSON.stringify(c.view.state())
    act(() => void c.panStep(0.3, 0.2))
    const moved = JSON.stringify(c.view.state())
    expect(moved).not.toBe(fitted)
    c.fitWhenShown(Object.keys(window.__freeshapeAssembly!.placements))
    expect(JSON.stringify(c.view.state())).not.toBe(moved)
    store.stop()
  })
})

describe('every insert into an Assembly asks the view to fit what it made', () => {
  it('From file… in the Insert panel', async () => {
    const { store } = await shell('tablet')
    const p = await openPanel()
    const { fitWhenShown, release } = spyView()
    fireEvent.click(within(p).getByRole('button', { name: 'From file…' }))
    const input = document.querySelector<HTMLInputElement>('input[type="file"]')!
    Object.defineProperty(input, 'files', { value: [step('pair.step')] })
    fireEvent.change(input)
    await waitFor(() => expect(FakeXhr.all.length).toBe(1))
    act(() => FakeXhr.all[0]!.reply(200, REPLY(['N1', 'N2'])))
    await waitFor(() => expect(fitWhenShown).toHaveBeenCalledWith(['N1', 'N2']))
    release()
    store.stop()
  })

  it('Component library…', async () => {
    const { store } = await shell('tablet')
    const p = await openPanel()
    const { fitWhenShown, release } = spyView()
    fireEvent.click(within(p).getByRole('button', { name: 'Component library…' }))
    fireEvent.click(await screen.findByRole('button', { name: /Bolt/ }))
    fireEvent.click(screen.getByRole('button', { name: 'Insert into this Assembly' }))
    await waitFor(() => expect(fitWhenShown).toHaveBeenCalledWith(['L1']))
    release()
    store.stop()
  })

  it('a STEP dropped on the view (Desktop mode)', async () => {
    const { store } = await shell('desktop')
    const { fitWhenShown, release } = spyView()
    fireEvent.drop(screen.getByTestId('shell-viewport'), { dataTransfer: { types: ['Files'], files: [step('box.step')] } })
    await waitFor(() => expect(FakeXhr.all.length).toBe(1))
    act(() => FakeXhr.all[0]!.reply(200, REPLY(['D1'])))
    await waitFor(() => expect(fitWhenShown).toHaveBeenCalledWith(['D1']))
    release()
    store.stop()
  })
})
