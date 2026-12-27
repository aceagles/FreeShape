// @vitest-environment node
import { describe, expect, it } from 'vitest'
import { idOfItem, itemOf, SelectionStore } from '../selection/store'
import type { SelectionItem } from '../selection/store'
import { fixture } from '../test/fixtures'
import type { Sketch, StudioOutputs } from '../wire'
import type { SelItem } from './dialogApi'
import { baseIndex, highlightItems, itemLabel, pickKinds, refPick } from './selectionFields'

// FS-78: a Mate connector's element field takes sketch geometry. The filter, the pick sent to the refs route, the check
// against the dialog's base model, what the chip says and what the view highlights.

const bracket = fixture('bracket').outputs
const DATA = { points: { origin: [0, 0], k: [40, 0], a: [0, 0], b: [20, 0] }, entities: { ring: { type: 'circle', c: 'k', r: 4 }, open: { type: 'line', p1: 'a', p2: 'b' }, dot: { type: 'point', p: 'k' } }, constraints: [] }
const sketch = { id: 'S3', name: 'Sketch 3', plane: { origin: [0, 0, 0], xdir: [1, 0, 0], normal: [0, 0, 1] }, sketch: DATA, regions: [], names: { face: new Map(), edge: new Map(), vertex: new Map() }, regionNames: [], hash: '', outlines: [] } as unknown as Sketch
const model: StudioOutputs = { ...bracket, sketches: [sketch], features: [...bracket.features, { id: 'S3', type: 'sketch', label: 'Sketch', name: 'Sketch 3', suppressed: false, error: null, folder: null, hidden: false }] }

const picked = (kind: 'sketch_line' | 'sketch_point', entity: string): SelectionItem => itemOf({ kind, part: 'S3', index: -1, name: null, key: entity, point: [44, 0, 0], distancePx: 2 })
const ref = (entity: string, role: string, etype: string): SelItem => ({ ok: true, kind: 'sketch', ref: { sketch: 'S3', entity, role, etype, sig: { at: [0, 0] } }, name: null })

describe('a field that wants an element', () => {
  it('lets the view pick faces, edges and sketch geometry; other fields are as before', () => {
    expect(pickKinds(['element'])).toEqual(['face', 'edge', 'sketch_line', 'sketch_point'])
    expect(pickKinds(['edge'])).toEqual(['edge', 'face'])
    expect(pickKinds(['region'])).toEqual(['region'])
  })

  it('sends a sketch pick by the sketch and the entity ids, with where it was hit', () => {
    const item = picked('sketch_line', 'ring')
    expect(item.id).toBe(idOfItem('sketch_line', 'S3', null, -1, 'ring'))
    expect(refPick(item, ['element'])).toEqual({ part: 'S3', kind: 'sketch_line', entity: 'ring', want: ['element'], point: [44, 0, 0] })
    expect(refPick(picked('sketch_point', 'dot'), ['element'])).toMatchObject({ part: 'S3', kind: 'sketch_point', entity: 'dot' })
  })

  it('takes a sketch pick only when the base model has that entity', () => {
    expect(baseIndex(picked('sketch_line', 'ring'), model, model)).toBe(-1)
    expect(baseIndex(picked('sketch_line', 'ring'), model, bracket)).toBeNull()
    expect(baseIndex(picked('sketch_line', 'gone'), model, model)).toBeNull()
    expect(baseIndex(picked('sketch_line', 'ring'), model, null)).toBeUndefined()
  })
})

describe('what the chip says', () => {
  it('names where on the entity and the sketch', () => {
    expect(itemLabel(ref('ring', 'centre', 'circle'), model)).toBe('Centre of circle in Sketch 3')
    expect(itemLabel(ref('open', 'mid', 'line'), model)).toBe('Middle of line in Sketch 3')
    expect(itemLabel(ref('open', 'end1', 'line'), model)).toBe('Start of line in Sketch 3')
    expect(itemLabel(ref('open', 'end2', 'line'), model)).toBe('End of line in Sketch 3')
    expect(itemLabel(ref('dot', 'point', 'point'), model)).toBe('Point in Sketch 3')
    expect(itemLabel(ref('ring', 'centre', 'circle'), null)).toBe('Centre of circle in S3')
  })
})

describe('what the view highlights', () => {
  it('is the entity of the sketch, while the sketch has it', () => {
    expect(highlightItems([ref('ring', 'centre', 'circle')], model)).toEqual([{ id: 'sketch_line|S3|ring', kind: 'sketch_line', part: 'S3', index: -1, name: null, key: 'ring' }])
    expect(highlightItems([ref('dot', 'point', 'point')], model)[0]).toMatchObject({ kind: 'sketch_point', key: 'dot' })
    expect(highlightItems([ref('gone', 'mid', 'line')], model)).toEqual([])
    expect(highlightItems([ref('ring', 'centre', 'circle')], bracket)).toEqual([])
  })

  it('stays over a rebuild that keeps the entity and goes when the entity does', () => {
    const store = new SelectionStore()
    const items = highlightItems([ref('ring', 'centre', 'circle')], model)
    store.set(items)
    store.reconcile(model)
    expect(store.getState().items).toHaveLength(1)
    store.reconcile({ ...model, sketches: [{ ...sketch, sketch: { ...DATA, entities: { open: DATA.entities.open } } } as unknown as Sketch] })
    expect(store.getState().items).toHaveLength(0)
  })
})
