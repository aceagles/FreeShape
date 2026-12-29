import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { MODE_KEY } from '../shell/mode'
import type { Mode } from '../shell/mode'
import { Shell } from '../shell/Shell'
import { holderOf, makeStore, stubFetch, tab } from '../test/fakes'
import { displayReply } from '../test/displayServer'
import type { Call } from '../test/fakes'
import { fixture } from '../test/fixtures'
import { keyOf } from '../test/keys'
import { installDropGuard, planDrop } from '../viewport/fileDrop'
import { Explorer } from './Explorer'
import type { ImportedTabs } from './filesApi'
import { FakeUploadServer } from '../test/fakeUploadServer'
import { UploadTooLarge } from '../net/upload'
import { importFailure, mibText, uploadLimitOf } from './filesApi'

// Card I11.8: From this device… in the explorer, and a file dropped on the view. The upload is a fake XMLHttpRequest the test drives.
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
  srv = new FakeUploadServer()
  srv.installXhr()
})
afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
  window.localStorage.clear()
})

const step = (name = 'box.step', size = 13) => new File(['x'.repeat(size)], name)
const ROOTS = { roots: [{ name: 'lib', files: 1, max_upload: 1000 }], export_roots: [] }
const key = (chord: string) => act(() => void window.dispatchEvent(new KeyboardEvent('keydown', { bubbles: true, cancelable: true, ...keyOf(chord) })))

let srv = new FakeUploadServer()
async function shell(mode: Mode, roots = ROOTS) {
  window.localStorage.setItem(MODE_KEY, mode)
  const { bytes } = fixture('bracket')
  const calls = stubFetch((c: Call) => {
    const up = srv.fetchAnswer(c)
    if (up) return up
    if (c.url === '/files') return { json: roots }
    if (c.url.startsWith('/files/lib')) return { json: { root: 'lib', dir: '', q: '', dirs: [], entries: [], total: 0, offset: 0, limit: 200 } }
    {
      const shown = displayReply(c, bytes, 'T1')
      if (shown) return shown
    }
    if (c.url.includes('/features/types')) return { json: { document: 'd', tab: 'T1', revision: 1, types: [] } }
    return undefined
  })
  const { store, sock } = makeStore()
  store.watch('d')
  render(<Shell store={store} documentId="d" onLeave={vi.fn()} />)
  sock.say({ type: 'hello', client: 'abcdefgh', document: { id: 'd', name: 'Bracket' }, tabs: [tab('T1', 'studio', 'Part Studio 1')], read_only: false, holder: holderOf('x') })
  await screen.findByRole('list', { name: 'Features' })
  await waitFor(() => expect(window.__freeshapeViewport?.revision).toBe(fixture('bracket').outputs.revision))
  return { store, sock, calls }
}

const input = () => screen.getByTestId('ex-device-input') as HTMLInputElement
const choose = (f: File) => fireEvent.change(input(), { target: { files: [f] } })
const drop = (target: Element, files: File[]) => fireEvent.drop(target, { dataTransfer: { types: ['Files'], files } })

const stubExplorerFetch = () => stubFetch((c) => srv.fetchAnswer(c) ?? (c.url === '/files' ? { json: ROOTS } : undefined))
const TARGET = { document: 'd', tab: 'T1', studio: true, readOnly: false }

describe('From this device…', () => {
  it('imports into the current Part Studio: chunked upload with a progress bar in bytes, then a queued job and the dialog closes', async () => {
    const onImported = vi.fn<(r: ImportedTabs, n: boolean) => void>()
    const onClose = vi.fn()
    srv.chunkMs = 60
    stubExplorerFetch()
    render(<Explorer mode="add" placement="float" uiMode="desktop" target={TARGET} onOpenDocument={vi.fn()} onImported={onImported} onClose={onClose} />)
    expect(input().accept).toBe('.step,.stp,.brep,.brp')
    fireEvent.click(screen.getByRole('button', { name: 'From this device…' }))
    choose(step('box.step', 200))
    // the bar is there before the progress event is applied: wait for the value, do not read it once (F43)
    await waitFor(() => expect(screen.getByRole('progressbar').getAttribute('aria-valuenow')).toBe('50'))
    expect(screen.getByTestId('upload-progress').textContent).toContain('box.step')
    await waitFor(() => expect(srv.jobs).toEqual([{ tab: 'T1', blob: 'blob-u1', name: 'box.step' }]))
    expect(srv.where('POST', /\/uploads$/)[0]!.body).toEqual({ name: 'box.step', size: 200 })
    expect(srv.chunkNumbers()).toEqual([0])
    await waitFor(() => expect(onImported).toHaveBeenCalledWith(expect.objectContaining({ tab: { id: 'T1' }, tabs: null }), false))
    expect(onClose).toHaveBeenCalled()
    expect(screen.queryByRole('progressbar')).toBeNull()
  })

  it('the second button and the new-tab mode make a Part Studio named after the file and queue the job on it', async () => {
    stubExplorerFetch()
    const onImported = vi.fn<(r: ImportedTabs, n: boolean) => void>()
    render(<Explorer mode="add" placement="float" uiMode="desktop" target={TARGET} onOpenDocument={vi.fn()} onImported={onImported} onClose={vi.fn()} />)
    fireEvent.click(screen.getByRole('button', { name: 'From this device into a new Part Studio…' }))
    choose(step())
    await waitFor(() => expect(onImported).toHaveBeenCalledWith(expect.objectContaining({ tab: expect.objectContaining({ id: 'T2' }) }), true))
    expect(srv.tabsAdded).toEqual(['box'])
    expect(srv.jobs).toEqual([{ tab: 'T2', blob: 'blob-u1', name: 'box.step' }])
  })

  it('Cancel stops the upload (DELETE) and says so; nothing is imported', async () => {
    srv.chunkMs = 200
    stubExplorerFetch()
    const onImported = vi.fn()
    render(<Explorer mode="add" placement="float" uiMode="tablet" target={TARGET} onOpenDocument={vi.fn()} onImported={onImported} onClose={vi.fn()} />)
    choose(step())
    await screen.findByRole('progressbar')
    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }))
    await screen.findByText('Cancelled box.step.')
    await waitFor(() => expect(srv.where('DELETE', /\/uploads\/u1$/).length).toBe(1))
    expect(srv.jobs).toEqual([])
    expect(onImported).not.toHaveBeenCalled()
  })

  it("shows the server's text for a refusal, and no file is turned away for its size in the browser", async () => {
    stubExplorerFetch()
    srv.fail = (r) => (r.url.endsWith('/complete') ? 415 : undefined)
    render(<Explorer mode="add" placement="float" uiMode="desktop" target={TARGET} onOpenDocument={vi.fn()} onImported={vi.fn()} onClose={vi.fn()} />)
    await within(screen.getByRole('navigation', { name: 'Roots' })).findByRole('button', { name: /^lib/ })
    choose(step('big.step', 1001))                             // over the old max_upload of 1000: it is sent all the same
    await screen.findByText('refused')
    expect(srv.chunks().length).toBe(1)
    expect(srv.jobs).toEqual([])
  })

  it("the limit is the reply's max_upload; an older server's is the smallest its roots list, and none when there are no roots", () => {
    const roots = [{ name: 'a', files: 1, max_upload: 9 }, { name: 'b', files: 1, max_upload: 5 }]
    expect(uploadLimitOf({ roots, max_upload: 268435456 })).toBe(268435456)
    expect(uploadLimitOf({ roots: [], max_upload: 268435456 })).toBe(268435456)
    expect(uploadLimitOf({ roots })).toBe(5)
    expect(uploadLimitOf({ roots: [] })).toBeNull()
  })

  it('a file over the limit is told both sizes in MiB and where a bigger file goes (FS-78)', () => {
    expect(mibText(268435456)).toBe('256 MiB')
    expect(importFailure(new UploadTooLarge(300 * 1048576, 268435456, 'trident.step'))).toBe(
      'trident.step is 300 MiB; an upload can be at most 256 MiB. A bigger file can be imported from a server folder (Component library).',
    )
    expect(importFailure(new UploadTooLarge(70_200_000 + 268435456, 268435456, 'a.step'))).toContain('a.step is 322.9 MiB; an upload')
  })

  it('is not offered on the home screen (no target), and is disabled in a read-only Document', () => {
    stubFetch(() => undefined)
    const { unmount } = render(<Explorer mode="browse" placement="page" uiMode="desktop" target={null} onOpenDocument={vi.fn()} onImported={vi.fn()} onClose={vi.fn()} />)
    expect(screen.queryByTestId('ex-device')).toBeNull()
    unmount()
    render(<Explorer mode="add" placement="float" uiMode="desktop" target={{ document: 'd', tab: 'T1', studio: true, readOnly: true }} onOpenDocument={vi.fn()} onImported={vi.fn()} onClose={vi.fn()} />)
    expect((screen.getByRole('button', { name: 'From this device…' }) as HTMLButtonElement).disabled).toBe(true)
  })
})

describe('a file dropped on the page', () => {
  it('Desktop mode: a .step on the view uploads in chunks into a new tab, with the progress over the view, then a note', async () => {
    srv.chunkMs = 60
    await shell('desktop')
    drop(screen.getByTestId('shell-viewport'), [step('box.step')])
    expect(within(await screen.findByTestId('drop-upload')).getByRole('progressbar').getAttribute('aria-valuenow')).toBeTruthy()
    await waitFor(() => expect(srv.jobs).toEqual([{ tab: 'T2', blob: 'blob-u1', name: 'box.step' }]))
    expect(srv.tabsAdded).toEqual(['box'])
    await screen.findByText('Importing box.step in the background.')
    expect(screen.queryByTestId('drop-upload')).toBeNull()
  })

  it('Desktop mode: a .png does nothing but say why, and a .step beside it still imports', async () => {
    await shell('desktop')
    drop(screen.getByTestId('shell-viewport'), [step('photo.png')])
    const dlg = await screen.findByRole('dialog', { name: 'Import' })
    expect(dlg.textContent).toContain('“photo.png” is not a STEP or BREP file')
    expect(srv.log.length).toBe(0)
    fireEvent.click(within(dlg).getAllByRole('button').at(-1)!)
    drop(screen.getByTestId('shell-viewport'), [step('a.stp'), step('b.txt')])
    await waitFor(() => expect(srv.jobs.map((j) => j.name)).toEqual(['a.stp']))
    await screen.findByText(/“b.txt” is not a STEP or BREP file/)
  })

  it('Desktop mode: a drop off the view imports nothing and says where to drop', async () => {
    await shell('desktop')
    drop(screen.getByRole('banner'), [step('box.step')])
    await screen.findByText(/Drop a STEP or BREP file on the view/)
    expect(srv.log.length).toBe(0)
  })

  it('Tablet mode: a drop imports nothing and points to From this device…', async () => {
    await shell('tablet')
    drop(screen.getByTestId('shell-viewport'), [step('box.step')])
    await screen.findByText(/Dropping files works in Desktop mode/)
    expect(srv.log.length).toBe(0)
  })

  it('a drop while the explorer is open still imports', async () => {
    await shell('desktop')
    key('Ctrl+Shift+L')
    await screen.findByTestId('explorer')
    drop(screen.getByTestId('shell-viewport'), [step('box.step')])
    await waitFor(() => expect(srv.jobs.length).toBe(1))
  })
})

describe('the drop guard and the plan', () => {
  it('keeps the browser from opening a dropped file, and leaves text drags and a file input alone', () => {
    const off = installDropGuard()
    const over = (types: string[], target: EventTarget = document.body) => {
      const e = new Event('dragover', { bubbles: true, cancelable: true }) as Event & { dataTransfer: unknown }
      e.dataTransfer = { types, dropEffect: 'none' }
      target.dispatchEvent(e)
      return e.defaultPrevented
    }
    expect(over(['Files'])).toBe(true)
    expect(over(['text/plain'])).toBe(false)
    const field = document.createElement('input')
    field.type = 'file'
    document.body.append(field)
    expect(over(['Files'], field)).toBe(false)
    field.remove()
    off()
    expect(over(['Files'])).toBe(false)
  })

  it('planDrop: by mode, place and extension', () => {
    const f = (n: string) => new File(['x'], n)
    const ctx = { desktop: true, onView: true, blocked: null }
    expect(planDrop([f('a.STEP'), f('b.brp')], ctx)).toEqual({ import: [expect.anything(), expect.anything()], say: null })
    expect(planDrop([f('a.png')], ctx).import).toEqual([])
    expect(planDrop([f('a.step')], { ...ctx, desktop: false }).import).toEqual([])
    expect(planDrop([f('a.step')], { ...ctx, onView: false }).import).toEqual([])
    expect(planDrop([f('a.step')], { ...ctx, blocked: 'why' })).toEqual({ import: [], say: 'why' })
    expect(planDrop([], ctx)).toEqual({ import: [], say: null })
  })
})
