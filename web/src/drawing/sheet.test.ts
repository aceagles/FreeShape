import { describe, expect, it } from 'vitest'
import type { SheetGroup } from '../wire'
import { FIT_MARGIN, FIT_TOP, fitCamera, ownerAt, ownerBoxes, ownerLabel, panCamera, toPaper, toScreen, zoomCamera } from './sheet'

describe('the sheet camera', () => {
  it('fits an A3 sheet in the view, centred, the margin clear on the tighter side', () => {
    const cam = fitCamera([420, 297], 1000, 600)
    expect(cam.cx).toBe(210)
    expect(cam.cy).toBe(148.5)
    expect(cam.k).toBeCloseTo((600 - 2 * FIT_MARGIN) / 297)
    const [x0, y0] = toScreen(cam, 1000, 600, [0, 297])
    const [x1, y1] = toScreen(cam, 1000, 600, [420, 0])
    expect(y0).toBeCloseTo(FIT_MARGIN)
    expect(y1).toBeCloseTo(600 - FIT_MARGIN)
    expect(x0).toBeGreaterThan(FIT_MARGIN)
    expect(x1 - 500).toBeCloseTo(500 - x0)
  })

  it('fits the sheet below the band the chip covers, centred in the rest of the view', () => {
    const cam = fitCamera([420, 297], 768, 900, FIT_TOP)
    const [, y0] = toScreen(cam, 768, 900, [0, 297])
    const [, y1] = toScreen(cam, 768, 900, [420, 0])
    expect(y0).toBeGreaterThan(FIT_TOP + FIT_MARGIN - 1e-9)
    expect(y0 - FIT_TOP).toBeCloseTo(900 - y1)
    const tall = fitCamera([297, 420], 1000, 600, FIT_TOP)
    expect(toScreen(tall, 1000, 600, [0, 420])[1]).toBeCloseTo(FIT_TOP + FIT_MARGIN)
    expect(toScreen(tall, 1000, 600, [0, 0])[1]).toBeCloseTo(600 - FIT_MARGIN)
  })

  it('maps paper to screen and back, y up on the paper and down on the screen', () => {
    const cam = { cx: 100, cy: 50, k: 2 }
    expect(toScreen(cam, 400, 300, [100, 50])).toEqual([200, 150])
    expect(toScreen(cam, 400, 300, [110, 60])).toEqual([220, 130])
    expect(toPaper(cam, 400, 300, 220, 130)).toEqual([110, 60])
  })

  it('pans with the finger and zooms about the pinch, inside the limits', () => {
    const cam = { cx: 100, cy: 50, k: 2 }
    const panned = panCamera(cam, 20, -10)
    expect(toScreen(panned, 400, 300, [100, 50])).toEqual([220, 140])
    const zoomed = zoomCamera(cam, 400, 300, 300, 100, 2, 0.5, 10)
    expect(zoomed.k).toBe(4)
    const p = toPaper(cam, 400, 300, 300, 100)
    expect(toScreen(zoomed, 400, 300, p)[0]).toBeCloseTo(300)
    expect(toScreen(zoomed, 400, 300, p)[1]).toBeCloseTo(100)
    expect(zoomCamera(cam, 400, 300, 0, 0, 100, 0.5, 10).k).toBe(10)
    expect(zoomCamera(cam, 400, 300, 0, 0, 0.01, 0.5, 10).k).toBe(0.5)
  })
})

describe('picking an owner', () => {
  const groups: SheetGroup[] = [
    { owner: null, items: [{ kind: 'line', layer: 'TRIM', p0: [0, 0], p1: [420, 297] }] },
    {
      owner: 'V1',
      items: [
        { kind: 'line', layer: 'VISIBLE', p0: [50, 50], p1: [150, 50] },
        { kind: 'arc', layer: 'VISIBLE', c: [100, 100], r: 20, a0: 0, a1: 360 },
      ],
    },
    { owner: 'A1', items: [{ kind: 'text', layer: 'DIM', at: [100, 60], text: '40', height: 3.5, angle: 0, halign: 'center', valign: 'bottom' }] },
  ]
  const boxes = ownerBoxes(groups)

  it('boxes every owner but the border', () => {
    expect([...boxes.keys()]).toEqual(['V1', 'A1'])
    expect(boxes.get('V1')).toEqual([50, 50, 150, 120])
  })

  it('takes the smallest box under the point, within the tolerance, and nothing on bare paper', () => {
    expect(ownerAt(boxes, [100, 60], 1)).toBe('A1')
    expect(ownerAt(boxes, [140, 110], 1)).toBe('V1')
    expect(ownerAt(boxes, [151, 110], 2)).toBe('V1')
    expect(ownerAt(boxes, [300, 200], 2)).toBeNull()
  })

  it('names a view, a dimension and a note', () => {
    const views = [{ id: 'V1' }]
    const annots = [
      { id: 'A1', type: 'lin' },
      { id: 'A2', type: 'note' },
    ]
    expect(ownerLabel('V1', views, annots)).toBe('View V1')
    expect(ownerLabel('A1', views, annots)).toBe('Dimension A1')
    expect(ownerLabel('A2', views, annots)).toBe('Note A2')
  })
})
