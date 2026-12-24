import { afterEach, expect, it, vi } from 'vitest'
import { SNAPSHOT_HEIGHT, SNAPSHOT_WIDTH, coverCrop, setSnapshotSource, snapshot } from './snapshot'

afterEach(() => vi.restoreAllMocks())

/** jsdom draws nothing: stand in for the 2D context and the PNG encoder, and say what was drawn. */
function fakeCanvas() {
  const drawImage = vi.fn()
  vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockReturnValue({ drawImage } as unknown as CanvasRenderingContext2D)
  vi.spyOn(HTMLCanvasElement.prototype, 'toBlob').mockImplementation((done) => done(new Blob(['png'], { type: 'image/png' })))
  return drawImage
}
const view = (w: number, h: number) => Object.assign(document.createElement('canvas'), { width: w, height: h })

it('takes the middle of the view in the shape of the picture', () => {
  expect(coverCrop(1600, 600)).toEqual({ x: 400, y: 0, w: 800, h: 600 })
  expect(coverCrop(600, 1200)).toEqual({ x: 0, y: 375, w: 600, h: 450 })
  expect(coverCrop(800, 600)).toEqual({ x: 0, y: 0, w: 800, h: 600 })
})

it('gives no picture when no 3D view is showing', async () => {
  const drawImage = fakeCanvas()
  expect(await snapshot()).toBeNull()
  expect(drawImage).not.toHaveBeenCalled()
})

it('asks the view for a frame and copies it at once into a small PNG', async () => {
  const drawImage = fakeCanvas()
  const from = view(1600, 600)
  const source = vi.fn(() => from)
  const drop = setSnapshotSource(source)
  const pending = snapshot()
  expect(source).toHaveBeenCalledTimes(1) // drawn and copied before anything is awaited: the drawing is gone a task later
  expect(drawImage).toHaveBeenCalledWith(from, 400, 0, 800, 600, 0, 0, SNAPSHOT_WIDTH, SNAPSHOT_HEIGHT)
  const png = await pending
  expect(png?.type).toBe('image/png')
  drop()
  expect(await snapshot()).toBeNull()
})

it('a view that went away does not take a newer view with it, and a failing view gives no picture', async () => {
  fakeCanvas()
  const dropOld = setSnapshotSource(() => view(10, 10))
  const drop = setSnapshotSource(() => view(20, 20))
  dropOld()
  expect(await snapshot()).not.toBeNull()
  drop()
  const dropBad = setSnapshotSource(() => {
    throw new Error('context lost')
  })
  expect(await snapshot()).toBeNull()
  dropBad()
  const dropNone = setSnapshotSource(() => null)
  expect(await snapshot()).toBeNull()
  dropNone()
})
