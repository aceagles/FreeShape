import { readFileSync } from 'node:fs'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { SelectionStore } from '../selection/store'
import { decodeOutputs, isStudio } from '../wire'
import type { StudioOutputs } from '../wire'
import { ViewportController } from './controller'

// When the view fits itself: the first scene drawn, and the first model after a scene with nothing drawn, unless the
// person has moved the view since. A Part Studio with only a sketch has nothing drawn, and a feature dialog over it draws
// its base and a preview for every change: none of them may move a view the person has zoomed.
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

beforeEach(() => vi.stubGlobal('ResizeObserver', class { observe() {} disconnect() {} }))
afterEach(() => vi.unstubAllGlobals())

// read by path from the package folder (vitest's root): under jsdom `import.meta.url` is not a file URL
const bytes = readFileSync('fixtures/bracket.outputs.fsw')

function studio(): StudioOutputs {
  const out = decodeOutputs(bytes.buffer.slice(bytes.byteOffset, bytes.byteOffset + bytes.byteLength) as ArrayBuffer)
  if (!isStudio(out)) throw new Error('fixture is not a studio')
  return out
}

const full = (revision = 1): StudioOutputs => ({ ...studio(), revision })
const empty = (revision = 1): StudioOutputs => ({ ...studio(), parts: [], revision })

function rig(first: StudioOutputs) {
  const canvas = document.createElement('canvas')
  document.body.append(canvas)
  const c = new ViewportController(canvas, new SelectionStore())
  c.resize(1024, 768)
  c.setOutputs(first)
  return c
}

/** What a person does to the view: zoom in off the middle and turn it. */
function move(c: ViewportController) {
  c.view.zoomAt(3, 300, 500)
  c.view.setBack([1, 0.2, 0.1])
  return c.view.state()
}

it('with nothing drawn, a moved view is kept through a dialog: its base, its previews, a resize and the first solid', () => {
  const c = rig(empty())
  const moved = move(c)
  // the dialog's base, then a preview drawn as a ghost over it, for each pick and each number
  c.setOutputs(empty(1))
  expect(c.view.state()).toEqual(moved)
  c.setOutputs(empty(1), { number: 1, feature: 'F2', ghost: full(1) })
  c.setOutputs(empty(1), { number: 2, feature: 'F2', ghost: full(1) })
  expect(c.view.state()).toEqual(moved)
  // the panel beside the view changes its width
  c.resize(900, 768)
  expect(c.view.state()).toEqual({ ...moved, width: 900 })
  // Accept: the preview is drawn in place of the model, then the revision it made
  c.setOutputs(full(1), { number: 2, feature: 'F2', ghost: null })
  c.setOutputs(full(2))
  expect(c.view.state()).toEqual({ ...moved, width: 900 })
  // and the view stays the person's from then on
  c.setOutputs(empty(3))
  c.setOutputs(full(4))
  expect(c.view.state()).toEqual({ ...moved, width: 900 })
  c.dispose()
})

it('with nothing drawn and the view not moved, the first model is fitted, and later ones keep the view', () => {
  const c = rig(empty())
  const start = c.view.state()
  c.setOutputs(empty(2))
  expect(c.view.state()).toEqual(start)
  c.setOutputs(full(3))
  const fitted = c.view.state()
  expect(fitted.scale).not.toBeCloseTo(start.scale, 6)
  const moved = move(c)
  c.setOutputs(full(4))
  c.setOutputs(empty(5))
  c.setOutputs(full(6))
  expect(c.view.state()).toEqual(moved)
  c.dispose()
})

it('a model that opens is fitted once; Zoom to fit and a cleared view fit again', () => {
  const c = rig(full())
  const moved = move(c)
  c.setOutputs(full(2))
  expect(c.view.state()).toEqual(moved)
  // Zoom to fit: the direction stays, the model is framed
  c.fit()
  const again = c.view.state()
  expect(again.scale).not.toBeCloseTo(moved.scale, 3)
  // another tab, then this one again: fitted afresh
  move(c)
  c.clear('assembly')
  c.setOutputs(full(2))
  expect(c.view.state().scale).not.toBeCloseTo(moved.scale, 3)
  c.dispose()
})

it('Zoom to fit with nothing drawn: the first model after it is fitted, as the view is still where the fit left it', () => {
  const c = rig(empty())
  move(c)
  c.fit()
  const asked = c.view.state()
  c.setOutputs(full(2))
  expect(c.view.state().scale).not.toBeCloseTo(asked.scale, 6)
  c.dispose()
})
