import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { Shell } from '../shell/Shell'
import { MODE_KEY } from '../shell/mode'
import { fixture } from '../test/fixtures'
import { makeStore, stubFetch, tab } from '../test/fakes'
import { displayReply } from '../test/displayServer'
import type { Call } from '../test/fakes'
import type { Description, FieldSpec, OpenReply, SelItem } from './dialogApi'
import { featureCandidates, labelWithoutListNote } from './featureField'
import { itemLabel } from './selectionFields'

// FS-78: a field that wants features (Mirror and the patterns, "What to mirror: Features") could not be filled in the
// browser client. Nothing sent a feature to the field: the view has no pick for one, and a click on a row of the feature
// list only selected the row. In Tablet mode the dialog also covers the list. The field now lists the features itself.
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
  vi.stubGlobal('ResizeObserver', class { observe() {} disconnect() {} })
  window.localStorage.clear()
})
afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
  window.localStorage.clear()
})

const SERVER_LABEL = 'Features (click them in the feature list)'
const bracket = fixture('bracket').outputs
const fields: FieldSpec[] = [
  { key: 'type', kind: 'choice', standard: true, visible: true, label: 'What to mirror', options: [['parts', 'Parts'], ['features', 'Features']] },
  { key: 'features', kind: 'sel', standard: true, visible: true, label: SERVER_LABEL, want: ['feature'], multi: true, number: false, list: false, tip: null },
  { key: 'plane', kind: 'sel', standard: true, visible: true, label: 'Mirror plane', want: ['plane', 'face'], multi: false, number: false, list: false, tip: null },
]
/** A feature in a field, as the server holds it (`FeatureDialog._item` of freeshape/session.py). */
const feat = (id: string): SelItem => ({ ok: true, kind: 'feature', ref: id, name: null })
const plane: SelItem = { ok: true, kind: 'plane', ref: { kind: 'std', name: 'Right' }, name: null }

// the bracket's F7 ("Slot cut") stands in for a Mirror: F1 to F6 come before it, F8 after
const open = (items: SelItem[] = []): OpenReply => ({
  dialog: 'did1',
  document: 'd',
  tab: 'T1',
  feature: 'F7',
  name: 'Mirror 1',
  revision: 1,
  description: { type: 'mirror', fields, custom: [] } as Description,
  values: { type: { value: 'features' } },
  fields: { features: items, plane: [plane] },
  active: null,
})

async function setup(mode: 'desktop' | 'tablet', items: SelItem[] = []) {
  window.localStorage.setItem(MODE_KEY, mode)
  const { bytes } = fixture('bracket')
  const script = open(items)
  const calls = stubFetch((c) => {
    {
      const shown = displayReply(c, bytes, 'T1')
      if (shown) return shown
    }
    if (c.url.endsWith('/features/F7/dialog')) return { status: 201, json: script }
    if (c.url.endsWith('/update')) {
      const values = (c.body as { values: Record<string, SelItem[]> }).values
      return { json: { ...script, fields: { ...script.fields, ...values }, errors: {}, preview: null } }
    }
    if (c.url.endsWith('/cancel')) return { json: { cancelled: true } }
    if (c.method === 'GET' && c.url.endsWith('/dialog/did1/base')) return { bytes, headers: { 'X-Revision': String(bracket.revision) } }
    return undefined
  })
  const { store, sock } = makeStore()
  store.watch('d')
  render(<Shell store={store} documentId="d" onLeave={() => {}} />)
  sock.say({ type: 'hello', client: 'abcdefgh', document: { id: 'd', name: 'Bracket' }, tabs: [tab('T1', 'studio', 'Part Studio 1')], read_only: false, holder: null })
  const list = await screen.findByRole('list', { name: 'Features' })
  await waitFor(() => expect(window.__freeshapeViewport?.revision).toBe(bracket.revision))
  const row = within(list).getByRole('button', { name: 'Slot cut' })
  fireEvent.click(row)
  fireEvent.click(row)
  await screen.findByTestId('dialog-form')
  await waitFor(() => expect(screen.getByTestId('shell-viewport').hasAttribute('data-dialog-base')).toBe(true))
  const updates = () => calls.filter((c: Call) => c.method === 'POST' && c.url.endsWith('/update')).map((c) => c.body)
  return { updates, list }
}

const field = () => screen.getByTestId('sel-features')
const chips = () => within(field()).queryAllByTestId('sel-chip').map((c) => c.textContent)
const offered = () => within(field()).getByRole('group', { name: 'Features to choose from' })
const option = (name: string) => within(offered()).getByRole('button', { name })

it('Tablet mode: the empty feature field is active and lists the features before the edited one, in list order', async () => {
  await setup('tablet')
  expect(field().getAttribute('data-active')).toBe('')
  expect(within(offered()).getAllByRole('button').map((b) => b.textContent)).toEqual(['Bracket profile', 'Extrude 1', 'Fillet 1', 'Hole positions', 'Hole 1', 'Slot'])
  // each has its type's icon, and none is chosen yet
  for (const b of within(offered()).getAllByRole('button')) {
    expect(b.querySelector('svg')).not.toBeNull()
    expect(b.getAttribute('aria-pressed')).toBe('false')
  }
  // the edited feature (F7, "Slot cut") and the one after it (F8, "Chamfer 1") are not offered
  expect(within(offered()).queryByRole('button', { name: 'Slot cut' })).toBeNull()
  expect(within(offered()).queryByRole('button', { name: 'Chamfer 1' })).toBeNull()
})

it('Tablet mode: the wording does not send the person to the view or to a list that is not on screen', async () => {
  await setup('tablet')
  expect(field().getAttribute('aria-label')).toBe('Features')
  expect(screen.getByTestId('dialog-form').textContent).not.toContain('click them in the feature list')
  expect(field().textContent).not.toContain('Pick in the view')
  expect(field().textContent).toContain('Choose from the list')
  expect(within(field()).getByRole('button', { name: /^Features, Nothing selected/ }).getAttribute('aria-label')).not.toMatch(/in the view/)
  // a field the view does fill keeps its words
  fireEvent.click(within(screen.getByTestId('sel-plane')).getByRole('button', { name: /Tap, then pick in the view/ }))
  expect(within(field()).queryByRole('group', { name: 'Features to choose from' })).toBeNull()
})

it('Tablet mode: two toggles add two chips and send the list; the chip cross un-toggles', async () => {
  const { updates } = await setup('tablet')
  fireEvent.click(option('Extrude 1'))
  await waitFor(() => expect(updates()).toEqual([{ values: { features: [feat('F2')] } }]))
  await waitFor(() => expect(chips()).toEqual(['Extrude 1']))
  fireEvent.click(option('Hole 1'))
  await waitFor(() => expect(updates()[1]).toEqual({ values: { features: [feat('F2'), feat('F5')] } }))
  await waitFor(() => expect(chips()).toEqual(['Extrude 1', 'Hole 1']))
  expect(option('Extrude 1').getAttribute('aria-pressed')).toBe('true')
  expect(option('Hole 1').getAttribute('aria-pressed')).toBe('true')
  expect(option('Slot').getAttribute('aria-pressed')).toBe('false')
  fireEvent.click(within(field()).getByRole('button', { name: 'Remove Extrude 1' }))
  await waitFor(() => expect(updates()[2]).toEqual({ values: { features: [feat('F5')] } }))
  await waitFor(() => expect(chips()).toEqual(['Hole 1']))
  expect(option('Extrude 1').getAttribute('aria-pressed')).toBe('false')
  // a tap on a chosen one takes it out again
  fireEvent.click(option('Hole 1'))
  await waitFor(() => expect(updates()[3]).toEqual({ values: { features: [] } }))
})

it('Tablet mode: the features a stored Mirror holds are chips with their names, and are marked in the list once the field is tapped', async () => {
  await setup('tablet', [feat('F5')])
  expect(chips()).toEqual(['Hole 1'])
  fireEvent.click(within(field()).getByRole('button', { name: /^Features, 1 item/ }))
  expect(option('Hole 1').getAttribute('aria-pressed')).toBe('true')
})

it('Desktop mode: a click on a row of the feature list toggles it in the active feature field, with the update the in-field list sends', async () => {
  const { updates, list } = await setup('desktop')
  // the list is on screen here, so the server's label stands
  expect(field().getAttribute('aria-label')).toBe(SERVER_LABEL)
  fireEvent.click(within(list).getByRole('button', { name: 'Extrude 1' }))
  await waitFor(() => expect(updates()).toEqual([{ values: { features: [feat('F2')] } }]))
  await waitFor(() => expect(chips()).toEqual(['Extrude 1']))
  // the in-field list is there too and shows the same choice
  expect(option('Extrude 1').getAttribute('aria-pressed')).toBe('true')
  fireEvent.click(within(list).getByRole('button', { name: 'Extrude 1' }))
  await waitFor(() => expect(updates()[1]).toEqual({ values: { features: [] } }))
})

it('Desktop mode: a row after the edited feature, or the edited feature itself, is not taken', async () => {
  const { updates, list } = await setup('desktop')
  fireEvent.click(within(list).getByRole('button', { name: 'Chamfer 1' }))
  expect((await screen.findAllByRole('alert')).map((a) => a.textContent)).toContain('Choose a feature that comes before this one and is not suppressed.')
  fireEvent.click(within(list).getByRole('button', { name: 'Slot cut' }))
  expect(updates()).toEqual([])
  expect(chips()).toEqual([])
})

it('Desktop mode: with another field active a row click is not sent to the feature field', async () => {
  const { updates, list } = await setup('desktop', [feat('F5')])
  // the feature field holds an item, so no field is active when the dialog opens
  expect(field().getAttribute('data-active')).toBeNull()
  fireEvent.click(within(list).getByRole('button', { name: 'Extrude 1' }))
  await Promise.resolve()
  expect(updates()).toEqual([])
})

// the tree fixture: F3 is suppressed, and the rollback bar stands after the seventh feature (F6), before F7 and F8
const tree = fixture('tree').outputs
const ids = (edited: string | null) => featureCandidates(tree, edited).map((f) => f.id)

it('the candidates are the unsuppressed features before the edited one, and for a new feature those above the rollback bar', () => {
  expect(tree.features.map((f) => f.id)).toEqual(['F1', 'F2', 'F3', 'F4', 'F5', 'F9', 'F6', 'F7', 'F8'])
  expect(tree.rollback).toBe(7)
  expect(ids('F9')).toEqual(['F1', 'F2', 'F4', 'F5'])
  expect(ids('F1')).toEqual([])
  // a new feature goes in at the rollback bar
  expect(ids(null)).toEqual(['F1', 'F2', 'F4', 'F5', 'F9', 'F6'])
  // a rolled-back feature being edited is offered nothing below the bar
  expect(ids('F8')).toEqual(['F1', 'F2', 'F4', 'F5', 'F9', 'F6'])
  expect(featureCandidates(null, 'F9')).toEqual([])
})

it('the label loses only the note about the feature list, and a feature chip says the name', () => {
  expect(labelWithoutListNote(SERVER_LABEL)).toBe('Features')
  expect(labelWithoutListNote('Features')).toBe('Features')
  expect(labelWithoutListNote('Merge scope (empty = every part it touches)')).toBe('Merge scope (empty = every part it touches)')
  expect(itemLabel(feat('F2'), bracket)).toBe('Extrude 1')
  expect(itemLabel(feat('F2'), null, bracket)).toBe('Extrude 1')
  expect(itemLabel(feat('gone'), bracket)).toBe('Feature')
})
