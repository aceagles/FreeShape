import { act, cleanup, renderHook, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import { Shell } from '../shell/Shell'
import { LONG_PRESS_MS } from '../shell/longPress'
import { bracketWithPart, fixture } from '../test/fixtures'
import { holderOf, makeStore, stubFetch, tab } from '../test/fakes'
import { displayReply } from '../test/displayServer'
import type { Call } from '../test/fakes'
import { PART_PALETTE } from './partPalette'
import { useFeatureEdits } from './useFeatureEdits'
import type { ConnectionStore } from '../net/connection'
import { PartsList } from './PartsList'
import type { FeatureEdits } from './useFeatureEdits'
import type { StudioModel } from '../wire'

afterEach(() => {
  cleanup()
  vi.useRealTimers()
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
})

const hello = (extra: object = {}) => ({
  type: 'hello',
  client: 'abcdefgh',
  document: { id: 'd', name: 'Bracket' },
  tabs: [tab('T1', 'studio', 'Part Studio 1')],
  read_only: false,
  holder: null,
  ...extra,
})

/** The Shell on the bracket (one part, "Bracket", F2/1). `outputs` is what the NEXT fetches of the outputs return. */
async function open(extra: object = {}) {
  let bytes = fixture('bracket').bytes
  const calls = stubFetch((c) => (displayReply(c, bytes) ?? (c.url.endsWith('/edit') ? { json: { rebuilt: ['T1'] } } : undefined)))
  const { store, sock } = makeStore()
  store.watch('d')
  render(<Shell store={store} documentId="d" onLeave={() => {}} />)
  sock.say(hello(extra))
  await screen.findByRole('list', { name: 'Parts (1)' })
  const edits = () => calls.filter((c: Call) => c.url.endsWith('/edit'))
  /** The server applied an edit: the tab's next revision carries `next`. */
  const nextRevision = async (next: ArrayBuffer) => {
    bytes = next
    act(() => sock.say({ type: 'changed', client: 'other', rebuilt: ['T1'], revisions: { T1: 5 } }))
  }
  return { store, sock, calls, edits, nextRevision }
}

const partRow = (name: string | RegExp) => screen.getByRole('button', { name, description: undefined }) as HTMLElement

function longPress(el: HTMLElement) {
  vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
  const at = { pointerId: 1, pointerType: 'touch', button: 0, clientX: 10, clientY: 10 }
  fireEvent.pointerDown(el, at)
  act(() => {
    vi.advanceTimersByTime(LONG_PRESS_MS)
  })
  fireEvent.pointerUp(el, at)
  fireEvent.click(el)
  vi.useRealTimers()
}

it('lists the studio parts under the features: a heading with the count and a row with the part name, colour and eye', async () => {
  await open()
  expect(screen.getByText('Parts (1)')).toBeTruthy()
  const slot = screen.getByTestId('parts-slot')
  const row = slot.querySelector<HTMLElement>('[data-part="F2/1"]')!
  expect(row.textContent).toContain('Bracket')
  expect((within(slot).getByTestId('part-swatch') as HTMLElement).style.background).toBe('rgb(153, 189, 217)')
  expect(within(slot).getByRole('button', { name: 'Hide Bracket' })).toBeTruthy()
  // under the feature list, in the same scrolling body
  expect(screen.getByTestId('panel-body').contains(slot)).toBe(true)
})

it('the eye sends set_part_override with the hidden flag, and shows the part as hidden from the next outputs', async () => {
  const { edits, nextRevision } = await open()
  fireEvent.click(screen.getByRole('button', { name: 'Hide Bracket' }))
  await waitFor(() => expect(edits().length).toBe(1))
  expect(edits()[0]).toMatchObject({ method: 'POST', url: '/documents/d/tabs/T1/edit', body: { op: 'set_part_override', part: 'F2/1', hidden: true } })
  expect(edits()[0]?.headers['X-Client-Id']).toBe('abcdefgh')
  await nextRevision(bracketWithPart({ hidden: true }))
  const show = await screen.findByRole('button', { name: 'Show Bracket' })
  expect(show.closest('li')?.hasAttribute('data-hidden')).toBe(true)
  fireEvent.click(show)
  await waitFor(() => expect(edits().length).toBe(2))
  expect(edits()[1]?.body).toEqual({ op: 'set_part_override', part: 'F2/1', hidden: false })
})

it('Rename in the part menu sends the new name, and the list shows it from the next outputs', async () => {
  const { edits, nextRevision } = await open()
  longPress(partRow(/^Bracket$/))
  fireEvent.click(screen.getByRole('menuitem', { name: 'Rename' }))
  const field = screen.getByRole('textbox', { name: 'Name' }) as HTMLInputElement
  expect(field.value).toBe('Bracket')
  fireEvent.change(field, { target: { value: 'Base plate' } })
  fireEvent.submit(field.closest('form')!)
  await waitFor(() => expect(edits().length).toBe(1))
  expect(edits()[0]?.body).toEqual({ op: 'set_part_override', part: 'F2/1', name: 'Base plate' })
  await nextRevision(bracketWithPart({ name: 'Base plate' }))
  await screen.findByRole('button', { name: /^Base plate$/ })
  expect(screen.queryByRole('button', { name: /^Bracket$/ })).toBeNull()
  expect(screen.getByRole('button', { name: 'Hide Base plate' })).toBeTruthy()
})

it('the colour choice offers the desktop palette, sends the chosen colour, and Default colour sends null', async () => {
  const { edits, nextRevision } = await open()
  longPress(partRow(/^Bracket$/))
  fireEvent.click(screen.getByRole('menuitem', { name: 'Colour' }))
  const group = screen.getByRole('group', { name: 'Colours' })
  expect(within(group).getAllByRole('button').map((b) => b.getAttribute('aria-label'))).toEqual(PART_PALETTE.map((c) => c.name))
  // the part's own colour is the first palette entry, marked as the current one
  expect(within(group).getByRole('button', { name: 'Steel blue' }).getAttribute('aria-pressed')).toBe('true')
  fireEvent.click(within(group).getByRole('button', { name: 'Apricot' }))
  await waitFor(() => expect(edits().length).toBe(1))
  expect(edits()[0]?.body).toEqual({ op: 'set_part_override', part: 'F2/1', color: [0.93, 0.66, 0.45] })
  expect(screen.queryByRole('dialog')).toBeNull()
  await nextRevision(bracketWithPart({ color: [0.93, 0.66, 0.45] }))
  await waitFor(() => expect((screen.getByTestId('part-swatch') as HTMLElement).style.background).toBe('rgb(237, 168, 115)'))
  longPress(partRow(/^Bracket$/))
  fireEvent.click(screen.getByRole('menuitem', { name: 'Colour' }))
  expect(screen.getByRole('button', { name: 'Apricot' }).getAttribute('aria-pressed')).toBe('true')
  fireEvent.click(screen.getByRole('button', { name: 'Default colour' }))
  await waitFor(() => expect(edits().length).toBe(2))
  expect(edits()[1]?.body).toEqual({ op: 'set_part_override', part: 'F2/1', color: null })
})

it('the menu offers Hide, or Show for a hidden part', async () => {
  const { edits } = await open()
  longPress(partRow(/^Bracket$/))
  fireEvent.click(screen.getByRole('menuitem', { name: 'Hide' }))
  await waitFor(() => expect(edits().length).toBe(1))
  expect(edits()[0]?.body).toEqual({ op: 'set_part_override', part: 'F2/1', hidden: true })
})

it('a tap selects the part, and one thing is selected at a time: a part clears the feature and the reverse', async () => {
  await open()
  const shell = () => window.__freeshape!.shell
  fireEvent.click(screen.getByRole('button', { name: 'Extrude 1' }))
  expect(shell().selectedFeature).toBe('F2')
  fireEvent.click(partRow(/^Bracket$/))
  expect(shell().selectedPart).toBe('F2/1')
  expect(shell().selectedFeature).toBeNull()
  expect(partRow(/^Bracket$/).getAttribute('aria-current')).toBe('true')
  expect(screen.getByRole('button', { name: 'Extrude 1' }).getAttribute('aria-current')).toBeNull()
  expect(screen.getByTestId('feature-panel').dataset.selectedPart).toBe('F2/1')
  fireEvent.click(screen.getByRole('button', { name: 'Extrude 1' }))
  expect(shell().selectedPart).toBeNull()
  expect(shell().selectedFeature).toBe('F2')
  expect(partRow(/^Bracket$/).getAttribute('aria-current')).toBeNull()
  act(() => shell().selectPart('F2/1'))
  expect(shell().selectedFeature).toBeNull()
  act(() => shell().selectPart(null))
  expect(shell().selectedPart).toBeNull()
})

it('with the Document read-only the eye is off and the menu does not open, but a part can still be selected', async () => {
  const { edits } = await open({ read_only: true, holder: holderOf('desktop') })
  expect((screen.getByRole('button', { name: 'Hide Bracket' }) as HTMLButtonElement).disabled).toBe(true)
  longPress(partRow(/^Bracket$/))
  expect(screen.queryByRole('menu')).toBeNull()
  fireEvent.click(partRow(/^Bracket$/))
  expect(partRow(/^Bracket$/).getAttribute('aria-current')).toBe('true')
  expect(edits().length).toBe(0)
})

it('a refusal of the eye is said in plain words', async () => {
  const calls = stubFetch((c) => (displayReply(c, fixture('bracket').bytes) ?? (c.url.endsWith('/edit') ? { status: 400, json: { error: 'no part F2/1 in the Part Studio' } } : undefined)))
  const { store, sock } = makeStore()
  store.watch('d')
  render(<Shell store={store} documentId="d" onLeave={() => {}} />)
  sock.say(hello())
  fireEvent.click(await screen.findByRole('button', { name: 'Hide Bracket' }))
  const dialog = await screen.findByRole('dialog', { name: 'Could not hide the part' })
  expect(dialog.textContent).toContain('no part F2/1 in the Part Studio')
  expect(calls.length).toBeGreaterThan(0)
})


// Repeated parts: the list groups copies of one geometry (card I5.1). The list is rendered alone, from a manifest-shaped model.
const NO_EDITS = { disabled: false, busy: false, setPartHidden: () => {}, renamePart: async () => {}, setPartColor: async () => true } as unknown as FeatureEdits
const copy = (group: number, n: number, name = `Part ${group}`) => ({
  id: `g${group}/${n}`, name, color: [0.6, 0.7, 0.8], hidden: false, group: `geom-${group}`,
})
const model = (parts: object[]) => ({ parts }) as unknown as StudioModel
/** 12 groups of 20 copies: the 240-part fixture's shape. */
const fixture240 = () => Array.from({ length: 12 }, (_, g) => Array.from({ length: 20 }, (_, n) => copy(g, n))).flat()
const rowsIn = () => document.querySelectorAll('[data-testid="parts-list"] > li')

it('240 parts in 12 groups show 12 rows with x20; opening one lists its 20 copies; the header counts parts', () => {
  render(<PartsList outputs={model(fixture240())} selected={null} edits={NO_EDITS} onSelect={() => {}} />)
  expect(rowsIn().length).toBe(12)
  expect(screen.getByText('Parts (240)')).toBeTruthy()
  expect(rowsIn()[0]!.textContent).toContain('Part 0 ×20')
  fireEvent.click(screen.getAllByRole('button', { name: /^Expand Part 3 group$/ })[0]!)
  expect(rowsIn().length).toBe(32)
  expect(document.querySelectorAll('[data-part-row]').length).toBe(20)
  fireEvent.click(screen.getByRole('button', { name: 'Collapse Part 3 group' }))
  expect(rowsIn().length).toBe(12)
})

it('a part renamed by the user stays in its group, and the row shows the first name', () => {
  const parts = fixture240()
  const { rerender } = render(<PartsList outputs={model(parts)} selected={null} edits={NO_EDITS} onSelect={() => {}} />)
  rerender(<PartsList outputs={model(parts.map((p) => (p.id === 'g0/5' ? { ...p, name: 'Renamed' } : p)))} selected={null} edits={NO_EDITS} onSelect={() => {}} />)
  expect(rowsIn().length).toBe(12)
  expect(rowsIn()[0]!.textContent).toContain('Part 0 ×20')
  rerender(<PartsList outputs={model(parts.map((p) => (p.id === 'g0/0' ? { ...p, name: 'Renamed' } : p)))} selected={null} edits={NO_EDITS} onSelect={() => {}} />)
  expect(rowsIn()[0]!.textContent).toContain('Renamed ×20')
})

it('a group of one is an ordinary row, with no count and no disclosure', () => {
  render(<PartsList outputs={model([copy(0, 0), copy(1, 0), copy(1, 1)])} selected={null} edits={NO_EDITS} onSelect={() => {}} />)
  expect(rowsIn().length).toBe(2)
  expect(rowsIn()[0]!.textContent).toBe('Part 0')
  expect(screen.getAllByRole('button', { name: /^(Expand|Collapse) .* group$/ }).length).toBe(1)
})

it('a group row selects all its part ids in one change', () => {
  const onSelectMany = vi.fn()
  render(<PartsList outputs={model(fixture240())} selected={null} edits={NO_EDITS} onSelect={() => {}} onSelectMany={onSelectMany} />)
  fireEvent.click(rowsIn()[2]!.querySelector('.part-select')!)
  expect(onSelectMany).toHaveBeenCalledTimes(1)
  const ids = onSelectMany.mock.calls[0]![0] as string[]
  expect(ids.length).toBe(20)
  expect(new Set(ids.map((i) => i.split('/')[0]))).toEqual(new Set(['g2']))
})

it('a viewport pick of copy 7 opens its group and marks row 7', () => {
  const { rerender } = render(<PartsList outputs={model(fixture240())} selected={null} edits={NO_EDITS} onSelect={() => {}} />)
  expect(rowsIn().length).toBe(12)
  rerender(<PartsList outputs={model(fixture240())} selected="g4/7" edits={NO_EDITS} onSelect={() => {}} />)
  expect(document.querySelectorAll('[data-part-row]').length).toBe(20)
  const row = document.querySelector('[data-part-row="g4/7"]')!
  expect(row.hasAttribute('data-selected')).toBe(true)
  expect(document.querySelectorAll('[data-part-row][data-selected]').length).toBe(1)
})

it('5,000 parts in 5,000 groups mount fewer than 100 row elements, and the header says 5000', () => {
  const parts = Array.from({ length: 5000 }, (_, i) => copy(i, 0))
  render(<PartsList outputs={model(parts)} selected={null} edits={NO_EDITS} onSelect={() => {}} />)
  expect(rowsIn().length).toBeLessThan(100)
  expect(rowsIn().length).toBeGreaterThan(0)
  expect(screen.getByText('Parts (5000)')).toBeTruthy()
})

// I5.2: the group row's eye and colour control are one request each
const GROUP_EDITS = (over: object = {}) => ({ ...NO_EDITS, setPartsHidden: vi.fn(), setPartsColor: vi.fn(async () => true), ...over }) as unknown as FeatureEdits
const ids0 = Array.from({ length: 20 }, (_, n) => `g0/${n}`)

it('the eye on a group row hides its 20 parts in one call, and shows them when all are hidden', () => {
  const edits = GROUP_EDITS()
  const { rerender } = render(<PartsList outputs={model(fixture240())} selected={null} edits={edits} onSelect={() => {}} />)
  fireEvent.click(screen.getByRole('button', { name: 'Hide Part 0 group' }))
  expect(edits.setPartsHidden).toHaveBeenCalledTimes(1)
  expect(edits.setPartsHidden).toHaveBeenCalledWith(ids0, true)
  rerender(<PartsList outputs={model(fixture240().map((p) => (p.id.startsWith('g0/') ? { ...p, hidden: true } : p)))} selected={null} edits={edits} onSelect={() => {}} />)
  fireEvent.click(screen.getByRole('button', { name: 'Show Part 0 group' }))
  expect(edits.setPartsHidden).toHaveBeenLastCalledWith(ids0, false)
})

it('the colour control on a group row sends one colour for its 20 parts', () => {
  const edits = GROUP_EDITS()
  render(<PartsList outputs={model(fixture240())} selected={null} edits={edits} onSelect={() => {}} />)
  fireEvent.click(screen.getByRole('button', { name: 'Colour Part 0 group' }))
  const group = screen.getByRole('group', { name: 'Colours' })
  expect(screen.queryByRole('button', { name: 'Default colour' })).toBeNull()
  fireEvent.click(within(group).getByRole('button', { name: 'Apricot' }))
  expect(edits.setPartsColor).toHaveBeenCalledTimes(1)
  const [ids, rgb] = (edits.setPartsColor as unknown as { mock: { calls: [string[], number[]][] } }).mock.calls[0]!
  expect(ids).toEqual(ids0)
  expect(rgb).toEqual(PART_PALETTE.find((c) => c.name === 'Apricot')!.rgb)
})

it('the edits send one set_part_override naming 20 ids, and one colors edit with 20 entries', async () => {
  const edit = vi.fn(async () => ({ type: 'ok' }))
  const store = { edit, reload: vi.fn() }
  const { result } = renderHook(() => useFeatureEdits({ store: store as unknown as ConnectionStore, tab: 'T1', readOnly: false, documentName: 'D', onError: () => {} }))
  await act(async () => { result.current.setPartsHidden(ids0, true) })
  expect(edit).toHaveBeenCalledTimes(1)
  expect(edit).toHaveBeenLastCalledWith('T1', { op: 'set_part_override', parts: ids0, hidden: true })
  await act(async () => { await result.current.setPartsColor(ids0, [1, 0, 0]) })
  expect(edit).toHaveBeenCalledTimes(2)
  const sent = (edit.mock.calls[1] as unknown as [string, { op: string; colors: Record<string, number[]> }])[1]
  expect(sent.op).toBe('set_part_override')
  expect(Object.keys(sent.colors)).toEqual(ids0)
  expect(sent.colors['g0/3']).toEqual([1, 0, 0])
})
