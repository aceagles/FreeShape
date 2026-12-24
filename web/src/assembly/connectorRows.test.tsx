import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import { decodeOutputs, isAssembly } from '../wire'
import type { AssemblyOutputs, InstanceConnector } from '../wire'
import { idOfItem, itemOf } from '../selection/store'
import { connectorHit } from '../viewport/pick'
import { MODE_KEY, ModeProvider } from '../shell/mode'
import { AssemblyPanel } from './AssemblyPanel'
import type { AssemblyEdits } from './useAssembly'
import { connectorItem } from './select'

// FS-78: the Instances list shows each instance's mate connectors as rows under it, as the desktop's does (PR #61): a
// caret before an instance that offers any (shut at first), and while open one row per connector, in the order the
// instance offers them, named, with no icon and no menu. A click is one end of the mate being made, else selects the instance.

afterEach(() => {
  cleanup()
  localStorage.clear()
})

const frame = { o: [0, 0, 0], z: [0, 0, 1], x: [1, 0, 0] } as const
const conn = (id: string, name: string, kind: 'connector' | 'origin'): InstanceConnector => ({ id, name, kind, frame, world: frame })

function outputs(): AssemblyOutputs {
  const b = readFileSync(resolve(process.cwd(), 'fixtures', 'hinge.assembly.fsw'))
  const out = decodeOutputs(b.buffer.slice(b.byteOffset, b.byteOffset + b.byteLength) as ArrayBuffer)
  if (!isAssembly(out)) throw new Error('fixture is not an Assembly')
  const given: Record<string, InstanceConnector[]> = { I1: [conn('F7', 'Pin hole', 'connector'), conn('C1', '', 'origin')] }
  return { ...out, instances: out.instances.map((i) => ({ ...i, connectors: given[i.id] ?? [] })) }
}

const edits = { disabled: false, busy: false } as unknown as AssemblyEdits

function panel(extra: Partial<Parameters<typeof AssemblyPanel>[0]> = {}) {
  const onSelect = vi.fn()
  const onConnector = vi.fn()
  const onContext = vi.fn()
  const out = outputs()
  render(
    <ModeProvider>
      <AssemblyPanel collapsed={false} locked={false} outputs={out} selected={null} edits={edits} onSelect={onSelect} onConnector={onConnector} onContext={onContext} onCollapsedChange={() => {}} {...extra} />
    </ModeProvider>,
  )
  return { out, onSelect, onConnector, onContext }
}

const rows = () => [...document.querySelectorAll<HTMLElement>('[data-connector-row]')]

for (const mode of ['tablet', 'desktop'] as const) {
  it(`${mode}: a caret before the instance with connectors, shut at first; open, its connectors are rows under it in order`, () => {
    localStorage.setItem(MODE_KEY, mode)
    panel()
    const carets = [...document.querySelectorAll<HTMLButtonElement>('button[data-instance-caret]')]
    expect(carets.map((c) => c.dataset['instanceCaret'])).toEqual(['I1'])
    expect(carets[0]!.getAttribute('aria-expanded')).toBe('false')
    expect(rows()).toEqual([])
    // the instances without connectors keep the caret's column, so the names line up
    expect(document.querySelectorAll('span.instance-caret').length).toBe(2)

    fireEvent.click(screen.getByRole('button', { name: 'Show the mate connectors of Base plate <1>' }))
    expect(carets[0]!.getAttribute('aria-expanded')).toBe('true')
    expect(rows().map((r) => r.dataset['connectorRow'])).toEqual(['I1/F7', 'I1/C1'])
    // the name, or the desktop's "Mate connector" for one with none; no icon
    expect(rows().map((r) => r.textContent)).toEqual(['Pin hole', 'Mate connector'])
    expect(rows().every((r) => r.querySelector('svg') === null)).toBe(true)
    // straight under their instance, before the next one
    const list = [...document.querySelectorAll<HTMLElement>('[data-testid="instance-list"] > li')]
    expect(list.map((l) => l.dataset['instanceRow'] ?? l.dataset['connectorRow'])).toEqual(['I1', 'I1/F7', 'I1/C1', 'I2', 'I3'])

    fireEvent.click(screen.getByRole('button', { name: 'Hide the mate connectors of Base plate <1>' }))
    expect(rows()).toEqual([])
  })
}

it('a click on a connector row hands the instance and the connector over; without a handler it selects the instance', () => {
  const { out, onConnector, onSelect } = panel()
  fireEvent.click(document.querySelector('button[data-instance-caret="I1"]')!)
  fireEvent.click(screen.getByRole('button', { name: 'Mate connector' }))
  expect(onConnector).toHaveBeenCalledWith(out.instances[0], out.instances[0]!.connectors[1])
  expect(onSelect).not.toHaveBeenCalled()
  cleanup()
  const second = panel({ onConnector: undefined })
  fireEvent.click(document.querySelector('button[data-instance-caret="I1"]')!)
  fireEvent.click(screen.getByRole('button', { name: 'Pin hole' }))
  expect(second.onSelect).toHaveBeenCalledWith(second.out.instances[0])
})

it('a connector row has no menu: a right click opens nothing, as on the desktop', () => {
  localStorage.setItem(MODE_KEY, 'desktop')
  const { onContext } = panel()
  fireEvent.click(document.querySelector('button[data-instance-caret="I1"]')!)
  fireEvent.contextMenu(screen.getByRole('button', { name: 'Pin hole' }))
  expect(onContext).not.toHaveBeenCalled()
  expect(screen.queryByRole('menu')).toBeNull()
})

it("a connector row's item is the one a pick of the connector's triad gives, so a mate field takes it alike", () => {
  const hit = connectorHit({ kind: 'connector', id: 'F7', instance: 'I1', o: [0, 0, 0] } as unknown as Parameters<typeof connectorHit>[0], 0)
  const item = connectorItem('I1', 'F7')
  expect(item.id).toBe(itemOf(hit).id)
  expect(item.id).toBe(idOfItem('connector', null, null, -1, 'F7', 'I1'))
  const picked = itemOf(hit)
  expect([item.kind, item.key, item.instance, item.part, item.index]).toEqual([picked.kind, picked.key, picked.instance, picked.part, picked.index])
})
