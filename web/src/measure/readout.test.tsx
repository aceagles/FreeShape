import { act, cleanup, render, screen, waitFor } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { installSurfaceGuards } from '../input/surface'
import { idOfItem } from '../selection/store'
import type { SelectionItem } from '../selection/store'
import { Shell } from '../shell/Shell'
import { holderOf, makeStore, stubFetch, tab } from '../test/fakes'
import { displayReply } from '../test/displayServer'
import type { Call } from '../test/fakes'
import { fixture } from '../test/fixtures'
import { MeasureReadout } from './MeasureReadout'
import { MAX_MEASURE_PICKS, measurePicks } from './measureApi'
import type { Measure } from './measureApi'

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
})

const item = (kind: SelectionItem['kind'], i: number, extra: Partial<SelectionItem> = {}): SelectionItem => ({
  id: idOfItem(kind, 'F2/1', `${kind}${i}`, i, null, extra.instance),
  kind,
  part: 'F2/1',
  index: i,
  name: `${kind}${i}`,
  key: null,
  ...extra,
})
const distance: Measure = {
  title: 'Measurement',
  rows: [
    ['Minimum distance', '40 mm'],
    ['ΔX · ΔY · ΔZ', '40 · 0 · 0'],
    ['Angle', '0°'],
  ],
  line: [
    [0, 0, 0],
    [40, 0, 0],
  ],
}

describe('measurePicks', () => {
  it('sends faces, edges, parts and regions with a 1-based index, and leaves the rest out', () => {
    const part: SelectionItem = { id: 'part|F2/1', kind: 'part', part: 'F2/1', index: -1, name: null, key: null }
    const plane: SelectionItem = { id: 'plane|Top', kind: 'plane', part: null, index: -1, name: null, key: 'Top' }
    expect(measurePicks([item('face', 0), item('edge', 4), item('vertex', 2), part, plane, item('region', 1, { part: 'F1' })])).toEqual([
      { part: 'F2/1', kind: 'face', index: 1 },
      { part: 'F2/1', kind: 'edge', index: 5 },
      { part: 'F2/1', kind: 'part' },
      { part: 'F1', kind: 'region', index: 2 },
    ])
  })

  it('names an Assembly item by its instance', () => {
    const inst: SelectionItem = { id: 'part|I1', kind: 'part', part: 'hash', index: -1, name: null, key: null, instance: 'I1' }
    expect(measurePicks([inst, item('face', 3, { part: 'hash', instance: 'I2' })])).toEqual([
      { part: 'I1', kind: 'part' },
      { part: 'I2', kind: 'face', index: 4 },
    ])
  })

  it('is null for nothing measurable and for more than the route takes', () => {
    expect(measurePicks([])).toBeNull()
    expect(measurePicks([item('vertex', 0)])).toBeNull()
    expect(measurePicks(Array.from({ length: MAX_MEASURE_PICKS }, (_, i) => item('face', i)))).toHaveLength(MAX_MEASURE_PICKS)
    expect(measurePicks(Array.from({ length: MAX_MEASURE_PICKS + 1 }, (_, i) => item('face', i)))).toBeNull()
  })
})

describe('MeasureReadout', () => {
  it('shows the title and each label with its value', () => {
    render(<MeasureReadout measure={distance} />)
    const box = screen.getByTestId('measure-readout')
    expect(box.getAttribute('role')).toBe('status')
    expect(box.getAttribute('aria-busy')).toBeNull()
    expect(screen.getByTestId('measure-title').textContent).toBe('Measurement')
    const rows = screen.getAllByTestId('measure-row')
    expect(rows.map((r) => [r.querySelector('dt')!.textContent, r.querySelector('dd')!.textContent])).toEqual(distance.rows)
  })

  it('shows a title alone when there are no rows, and says when its answer is on the way', () => {
    render(<MeasureReadout measure={{ title: '3 items selected', rows: [], line: null }} pending />)
    expect(screen.getByTestId('measure-title').textContent).toBe('3 items selected')
    expect(screen.queryAllByTestId('measure-row')).toEqual([])
    expect(screen.getByTestId('measure-readout').getAttribute('aria-busy')).toBe('true')
  })

  it('lets the browser select its text, which the surface guards refuse everywhere else', () => {
    const off = installSurfaceGuards()
    try {
      render(
        <div>
          <span data-testid="other">1 face</span>
          <MeasureReadout measure={distance} />
        </div>,
      )
      const fire = (el: Element, type: string) => {
        const e = new Event(type, { bubbles: true, cancelable: true })
        el.dispatchEvent(e)
        return e.defaultPrevented
      }
      const value = screen.getAllByTestId('measure-row')[0]!.querySelector('dd')!
      expect(fire(value, 'selectstart')).toBe(false)
      expect(fire(value, 'contextmenu')).toBe(false)
      expect(fire(screen.getByTestId('other'), 'selectstart')).toBe(true)
    } finally {
      off()
    }
  })
})

describe('the measure readout in the shell', () => {
  const hello = (extra: object = {}) => ({
    type: 'hello',
    client: 'abcdefgh',
    document: { id: 'd', name: 'Bracket' },
    tabs: [tab('T1', 'studio', 'Part Studio 1')],
    read_only: false,
    holder: null,
    ...extra,
  })
  const measures = (calls: Call[]) => calls.filter((c) => c.url.endsWith('/measure'))

  async function open(answer: (c: Call) => { status?: number; json?: unknown } | undefined, extra: object = {}) {
    const bytes = fixture('bracket').bytes
    const calls = stubFetch((c) => (displayReply(c, bytes) ?? (c.url.endsWith('/measure') ? answer(c) : undefined)))
    const { store, sock } = makeStore()
    store.watch('d')
    render(<Shell store={store} documentId="d" onLeave={() => {}} />)
    sock.say(hello(extra))
    await screen.findByRole('list', { name: 'Parts (1)' })
    return { calls, shell: () => window.__freeshape!.shell }
  }
  const reply = (measure: Measure | null) => ({ json: { document: 'd', tab: 'T1', revision: 1, measure } })

  it('asks for the selection and shows the answer in the viewport; clearing the selection removes it', async () => {
    const { calls, shell } = await open(() => reply(distance))
    expect(screen.queryByTestId('measure-readout')).toBeNull()
    act(() => shell().selection.set([item('face', 0), item('face', 1)]))
    const box = await screen.findByTestId('measure-readout')
    expect(measures(calls)).toHaveLength(1)
    expect(measures(calls)[0]!.method).toBe('POST')
    expect(measures(calls)[0]!.url).toBe('/documents/d/tabs/T1/measure')
    expect(measures(calls)[0]!.body).toEqual({ picks: [{ part: 'F2/1', kind: 'face', index: 1 }, { part: 'F2/1', kind: 'face', index: 2 }] })
    expect(box.textContent).toContain('Minimum distance')
    expect(box.textContent).toContain('40 mm')
    // it sits in the viewport's own box, not in the dialog column or a toolbar
    expect(screen.getByTestId('shell-viewport').contains(box)).toBe(true)
    expect(screen.getByTestId('left-column').contains(box)).toBe(false)
    act(() => shell().selection.clear())
    expect(screen.queryByTestId('measure-readout')).toBeNull()
  })

  it('shows nothing when the server refuses or measures nothing', async () => {
    let mode: 'fail' | 'null' = 'fail'
    const { calls, shell } = await open(() => (mode === 'fail' ? { status: 400, json: { error: 'picks[0].index: no' } } : reply(null)))
    act(() => shell().selection.set([item('face', 0)]))
    await waitFor(() => expect(measures(calls)).toHaveLength(1))
    await act(async () => {
      await new Promise((r) => setTimeout(r, 20))
    })
    expect(screen.queryByTestId('measure-readout')).toBeNull()
    mode = 'null'
    act(() => shell().selection.set([item('face', 0), item('edge', 0)]))
    await waitFor(() => expect(measures(calls)).toHaveLength(2))
    await act(async () => {
      await new Promise((r) => setTimeout(r, 20))
    })
    expect(screen.queryByTestId('measure-readout')).toBeNull()
  })

  it('asks nothing for a selection with nothing to measure, and nothing while a dialog is open', async () => {
    const { calls, shell } = await open(() => reply(distance))
    act(() => shell().selection.set([item('vertex', 0)]))
    await act(async () => {
      await new Promise((r) => setTimeout(r, 250))
    })
    expect(measures(calls)).toHaveLength(0)
    act(() => shell().selection.set([item('face', 0), item('face', 1)]))
    await screen.findByTestId('measure-readout')
    act(() => shell().openDialog('Move', <p>pad</p>))
    expect(screen.queryByTestId('measure-readout')).toBeNull()
    act(() => shell().selection.set([item('face', 2)]))
    await act(async () => {
      await new Promise((r) => setTimeout(r, 250))
    })
    expect(measures(calls)).toHaveLength(1)
    act(() => shell().closeDialog())
    await screen.findByTestId('measure-readout')
    expect(measures(calls)).toHaveLength(2)
    expect(measures(calls)[1]!.body).toEqual({ picks: [{ part: 'F2/1', kind: 'face', index: 3 }] })
  })

  it('answers on a read-only Document too', async () => {
    const { shell } = await open(() => reply(distance), { read_only: true, holder: holderOf('desktop') })
    act(() => shell().selection.set([item('face', 0), item('face', 1)]))
    expect((await screen.findByTestId('measure-readout')).textContent).toContain('Measurement')
  })
})
