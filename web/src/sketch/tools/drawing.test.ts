import { afterEach, beforeEach, describe, expect, it } from 'vitest'
import { attachKeys, suspendKeys } from '../../input/keys'
import { installSurfaceGuards } from '../../input/surface'
import { sketchKeys } from '../keys'
import { OUTSIDE_MARGIN } from './drawing'
import { rig } from './testRig'
import type { Rig } from './testRig'

let r: Rig
beforeEach(() => {
  r = rig()
})
afterEach(() => r.dispose())

const close = (a: unknown, b: readonly number[], digits = 1) => {
  const p = a as number[]
  expect(p[0]).toBeCloseTo(b[0]!, digits)
  expect(p[1]).toBeCloseTo(b[1]!, digits)
}

// the open sketch is the fixture's 60 x 48 rectangle with a circle (centre 30, 24, radius 10) and a diagonal;
// the points below are in empty places of it, a pen's reach (10 px, about a millimetre) from nothing
const A: [number, number] = [5, 30]
const B: [number, number] = [25, 40]

describe('the line tool', () => {
  beforeEach(() => r.store.chooseTool('line'))

  it('down-move-up at A then down-move-up at B sends one add-line message from A to B', async () => {
    r.stroke(r.at(A))
    expect(r.adds()).toHaveLength(0)
    expect(r.mode.report()!.draw.picks).toHaveLength(1)
    r.stroke(r.at(B))
    await r.flush()
    expect(r.adds()).toHaveLength(1)
    const m = r.adds()[0]!
    expect(m['shape']).toBe('line')
    const picks = m['picks'] as number[][]
    close(picks[0]!, A)
    close(picks[1]!, B)
    expect(m['constraints']).toBeUndefined()
  })

  it('shows the aim while the pen is down and places nothing until it lifts', () => {
    r.pen('pointerdown', r.at(A))
    r.pen('pointermove', r.at(B))
    r.mode.update()
    const aim = r.mode.report()!.draw.aim!
    close(aim.uv, B)
    expect(r.parent.querySelector('[data-kind="aim"]')).not.toBeNull()
    expect(r.mode.report()!.draw.picks).toHaveLength(0)
    r.pen('pointerup', r.at(B))
    expect(r.mode.report()!.draw.picks).toHaveLength(1)
    r.mode.update()
    expect(r.parent.querySelector('[data-kind="aim"]')).toBeNull()
  })

  it('an Aim that ends on an existing point sends a coincident constraint to it, and the preview showed the snap', async () => {
    r.stroke(r.at(A))
    const p4 = [0, 48] as const
    const near = r.at([p4[0] + 0.3, p4[1] - 0.2])
    r.pen('pointerdown', near)
    r.mode.update()
    expect(r.mode.report()!.draw.aim!.snap).toBe('point')
    expect(r.parent.querySelector('[data-kind="aim"][data-snap="point"]')).not.toBeNull()
    r.pen('pointerup', near)
    await r.flush()
    const m = r.adds()[0]!
    expect(m['constraints']).toEqual([{ type: 'coincident', refs: ['$p1', 'p4'] }])
    close((m['picks'] as number[][])[1]!, p4)
  })

  it('a second point within 3 degrees of horizontal sends a horizontal constraint on the line', async () => {
    r.stroke(r.at(A))
    const dv = 20 * Math.tan((2 * Math.PI) / 180)
    r.pen('pointerdown', r.at([25, A[1] + dv]))
    r.mode.update()
    expect(r.mode.report()!.draw.aim!.infer).toBe('H')
    expect(r.parent.querySelector('[data-kind="guide"]')).not.toBeNull()
    r.pen('pointerup', r.at([25, A[1] + dv]))
    await r.flush()
    const m = r.adds()[0]!
    expect(m['constraints']).toEqual([{ type: 'horizontal', refs: ['$e0'] }])
    close((m['picks'] as number[][])[1]!, [25, A[1]]) // snapped onto the level
  })

  it('chains: the next line starts from the end the server made, and a tap of the tool ends the chain', async () => {
    r.stroke(r.at(A))
    r.stroke(r.at(B))
    await r.flush()
    r.stroke(r.at([45, 42]))
    await r.flush()
    expect(r.adds()).toHaveLength(2)
    const second = r.adds()[1]!['picks'] as { at: number[]; point: string }[]
    expect(second[0]!.point).toBe('n2') // the end point of the first line
    close(second[0]!.at, B)
    r.store.chooseTool('line')
    expect(r.mode.report()!.draw.picks).toHaveLength(0)
  })

  it('a line that closes onto an existing point ends the chain', async () => {
    r.stroke(r.at(A))
    r.stroke(r.at([0, 48]))
    await r.flush()
    expect(r.mode.report()!.draw.picks).toHaveLength(0)
  })

  it('a finger tap places nothing', async () => {
    r.fire('pointerdown', { pointerId: 3, pointerType: 'touch', clientX: r.at(A).x, clientY: r.at(A).y })
    r.fire('pointerup', { pointerId: 3, pointerType: 'touch', clientX: r.at(A).x, clientY: r.at(A).y })
    await r.flush()
    expect(r.mode.report()!.draw.picks).toHaveLength(0)
    expect(r.adds()).toHaveLength(0)
    expect(r.store.getState().selected).toEqual([])
  })

  it('a pen lifted far outside the view cancels the point in progress', async () => {
    r.stroke(r.at(A))
    r.pen('pointerdown', r.at(B))
    r.pen('pointerup', { x: -OUTSIDE_MARGIN - 10, y: 300 })
    await r.flush()
    expect(r.adds()).toHaveLength(0)
    expect(r.mode.report()!.draw.picks).toHaveLength(1) // only A
  })

  it('a point on the same place as the start makes no line', async () => {
    r.stroke(r.at(A))
    r.stroke(r.at(A))
    await r.flush()
    expect(r.adds()).toHaveLength(0)
  })
})

describe('the other drawing tools', () => {
  it('the rectangle tool sends one corner-rectangle message from two Commits', async () => {
    r.store.chooseTool('rectangle')
    r.stroke(r.at(A))
    r.stroke(r.at(B))
    await r.flush()
    expect(r.adds()).toHaveLength(1)
    expect(r.adds()[0]!['shape']).toBe('rect')
    close((r.adds()[0]!['picks'] as number[][])[1]!, B)
  })

  it('the Center rectangle tool sends a centre rectangle', async () => {
    r.store.chooseTool('center_rectangle')
    r.stroke(r.at(A))
    r.stroke(r.at(B))
    await r.flush()
    expect(r.adds()[0]!['shape']).toBe('center_rect')
  })

  it('the circle tool sends the centre and the radius', async () => {
    r.store.chooseTool('circle')
    r.stroke(r.at(A))
    r.stroke(r.at([A[0] + 6, A[1]]))
    await r.flush()
    const m = r.adds()[0]!
    expect(m['shape']).toBe('circle')
    expect(m['picks']).toHaveLength(1)
    expect(m['radius'] as number).toBeCloseTo(6, 1)
  })

  it('the arc tool sends start, end and a point it passes through after three Commits', async () => {
    r.store.chooseTool('arc')
    r.stroke(r.at(A))
    r.stroke(r.at(B))
    expect(r.adds()).toHaveLength(0)
    r.stroke(r.at([15, 41]))
    await r.flush()
    expect(r.adds()).toHaveLength(1)
    expect(r.adds()[0]!['shape']).toBe('arc3')
    expect(r.adds()[0]!['picks']).toHaveLength(3)
  })

  it('the point tool sends one point, with a point_on when it lies on a curve', async () => {
    r.store.chooseTool('point')
    r.stroke(r.at([30, 34.2])) // on the circle (top: 30, 34)
    await r.flush()
    const m = r.adds()[0]!
    expect(m['shape']).toBe('point')
    expect(m['constraints']).toEqual([{ type: 'point_on', refs: ['$p0', 'e5'] }])
  })

  it('a refused message ends the wait: the next shape is still sent, and a refused line leaves a plain start for the next', async () => {
    r.store.chooseTool('line')
    r.refuse.on = true
    r.stroke(r.at(A))
    r.stroke(r.at(B))
    await r.flush()
    expect(r.store.getState().error).toBe('refused')
    r.refuse.on = false
    r.stroke(r.at([45, 42]))
    await r.flush()
    expect(r.adds()).toHaveLength(2)
    const start = (r.adds()[1]!['picks'] as unknown[])[0]
    expect(Array.isArray(start)).toBe(true) // the end the server never made is a plain point, not {at, point}
  })

  it('with Select on, the pen selects and draws nothing', () => {
    r.stroke(r.at([60, 0]))
    expect(r.store.getState().selected).toEqual([{ kind: 'point', id: 'p2' }])
    expect(r.adds()).toHaveLength(0)
  })

  it('switching tool drops the shape in progress', () => {
    r.store.chooseTool('line')
    r.stroke(r.at(A))
    expect(r.store.getState().drawing).toBe(1)
    r.store.chooseTool('circle')
    expect(r.mode.report()!.draw.picks).toHaveLength(0)
    expect(r.store.getState().drawing).toBe(0)
  })
})

describe('the centre arc and polygon tools', () => {
  const C: [number, number] = [10, 30]
  const S: [number, number] = [15, 30]
  /** The pen goes down at the first angle and moves round the centre through the others, lifting at the last. */
  const turnThrough = (degrees: number[]) => {
    const at = (a: number) => r.at([C[0] + 8 * Math.cos((a * Math.PI) / 180), C[1] + 8 * Math.sin((a * Math.PI) / 180)])
    r.pen('pointerdown', at(degrees[0]!))
    for (const a of degrees.slice(1)) r.pen('pointermove', at(a))
    r.pen('pointerup', at(degrees[degrees.length - 1]!))
  }

  it('the Center arc tool sends the centre, the start and the end with the pen\'s counterclockwise turn as the sweep', async () => {
    r.store.chooseTool('arc_center')
    r.stroke(r.at(C))
    r.stroke(r.at(S))
    expect(r.mode.report()!.draw.picks).toHaveLength(2)
    // 300 degrees round, past half way: the arc is the long way
    turnThrough([60, 120, 180, 240, 300])
    await r.flush()
    expect(r.adds()).toHaveLength(1)
    const m = r.adds()[0]!
    expect(m['shape']).toBe('arc_center')
    const picks = m['picks'] as number[][]
    close(picks[0]!, C)
    close(picks[1]!, S)
    expect(m['sweep'] as number).toBeCloseTo((300 * Math.PI) / 180, 1)
  })

  it('a pen that turns clockwise sends a sweep below zero', async () => {
    r.store.chooseTool('arc_center')
    r.stroke(r.at(C))
    r.stroke(r.at(S))
    turnThrough([-60, -120, -170])
    await r.flush()
    expect(r.adds()[0]!['sweep'] as number).toBeLessThan(-2.5)
  })

  it('the Polygon tool sends its centre and corner with the sides and mode of the panel', async () => {
    r.store.chooseTool('polygon')
    r.stroke(r.at(C))
    r.stroke(r.at(S))
    await r.flush()
    expect(r.adds()[0]).toMatchObject({ shape: 'polygon', sides: 6, mode: 'inscribed' })
    r.store.setPolygon({ sides: 5, mode: 'circumscribed' })
    r.stroke(r.at(C))
    r.stroke(r.at(S))
    await r.flush()
    expect(r.adds()[1]).toMatchObject({ shape: 'polygon', sides: 5, mode: 'circumscribed' })
    expect((r.adds()[1]!['picks'] as number[][]).length).toBe(2)
  })

  it('shows the polygon\'s outline as the band once the centre is placed', () => {
    r.store.chooseTool('polygon')
    r.stroke(r.at(C))
    r.pen('pointerdown', r.at(S))
    r.mode.update()
    expect(r.parent.querySelectorAll('[data-kind="band"]').length).toBe(1)
  })
})

describe('the slot and ellipse tools', () => {
  const A2: [number, number] = [10, 30]
  const B2: [number, number] = [20, 30]
  it('a slot takes two centres and a third point whose distance from the line is half the width', async () => {
    r.store.chooseTool('slot')
    r.stroke(r.at(A2))
    r.stroke(r.at(B2))
    expect(r.adds()).toHaveLength(0)
    r.stroke(r.at([15, 33]))
    await r.flush()
    expect(r.adds()).toHaveLength(1)
    const m = r.adds()[0]!
    expect(m['shape']).toBe('slot')
    expect((m['picks'] as number[][]).length).toBe(2)
    expect(m['width'] as number).toBeGreaterThan(4) // twice the pen's distance from the line (3 units there)
  })
  it('an ellipse takes the centre, the major end and a minor radius from the third point', async () => {
    r.store.chooseTool('ellipse')
    r.stroke(r.at(A2))
    r.stroke(r.at(B2))
    r.stroke(r.at([15, 27]))
    await r.flush()
    const m = r.adds()[0]!
    expect(m['shape']).toBe('ellipse')
    expect(m['minor'] as number).toBeGreaterThan(2)
  })
  it('a width set on the pad ends the slot at its second centre', async () => {
    r.store.setDims({ width: 4 })
    r.store.chooseTool('slot')
    r.stroke(r.at(A2))
    r.stroke(r.at(B2))
    await r.flush()
    expect(r.adds()).toHaveLength(1)
    expect(r.adds()[0]).toMatchObject({ shape: 'slot', width: 4 })
  })
  it('shows the outline as the band once both centres are placed', () => {
    r.store.chooseTool('slot')
    r.stroke(r.at(A2))
    r.stroke(r.at(B2))
    r.pen('pointerdown', r.at([15, 33]))
    r.mode.update()
    expect(r.parent.querySelectorAll('[data-kind="band"]').length).toBe(2)
  })
})

// F13: a line chain ends the way the desktop sketcher ends it (freeshape/ui/sketcher.py: escape, double_click, _draw_click)
describe('ending a shape without adding it', () => {
  const mouse = (type: 'pointerdown' | 'pointermove' | 'pointerup', p: { x: number; y: number }, button = 0) =>
    r.fire(type, { pointerId: 1, pointerType: 'mouse', clientX: p.x, clientY: p.y, button: type === 'pointermove' ? -1 : button, buttons: type === 'pointerup' ? 0 : button === 2 ? 2 : 1 })
  /** A left click: hover to it, press, release. */
  const click = (p: { x: number; y: number }) => {
    mouse('pointermove', p)
    mouse('pointerdown', p)
    mouse('pointerup', p)
    r.mode.update()
  }
  const key = (k: string, target: EventTarget = window) => target.dispatchEvent(new KeyboardEvent('keydown', { key: k, bubbles: true, cancelable: true }))
  const picks = () => r.mode.report()!.draw.picks.length
  let off: () => void
  beforeEach(() => {
    r.store.chooseTool('line')
    off = attachKeys(sketchKeys(r.store))
  })
  afterEach(() => off())

  /** A chain with one segment made, so the band runs from its end to the pointer. */
  async function chained() {
    click(r.at(A))
    click(r.at(B))
    await r.flush()
    expect(r.adds()).toHaveLength(1)
    expect(picks()).toBe(1)
    mouse('pointermove', r.at([45, 42]))
    r.mode.update()
    expect(r.parent.querySelector('[data-kind="band"]')).not.toBeNull()
  }

  it('Esc ends the chain and adds no segment; the tool stays; a second Esc leaves it for Select', async () => {
    await chained()
    key('Escape')
    await r.flush()
    expect(r.adds()).toHaveLength(1)
    expect(picks()).toBe(0)
    expect(r.store.getState().tool).toBe('line')
    r.mode.update()
    expect(r.parent.querySelector('[data-kind="band"]')).toBeNull()
    key('Escape')
    expect(r.store.getState().tool).toBe('select')
    expect(r.adds()).toHaveLength(1)
  })

  it('Esc with a first point placed drops it', () => {
    click(r.at(A))
    expect(picks()).toBe(1)
    key('Escape')
    expect(picks()).toBe(0)
    expect(r.adds()).toHaveLength(0)
  })

  it('a right click ends the chain and adds no segment, a right drag does not, and the context menu stays shut', async () => {
    await chained()
    const at = r.at([45, 42])
    mouse('pointerdown', at, 2)
    mouse('pointermove', { x: at.x + 40, y: at.y })
    mouse('pointerup', { x: at.x + 40, y: at.y }, 2)
    expect(picks()).toBe(1) // that was an orbit or pan
    mouse('pointerdown', at, 2)
    mouse('pointerup', at, 2)
    await r.flush()
    expect(picks()).toBe(0)
    expect(r.adds()).toHaveLength(1)
    expect(r.store.getState().tool).toBe('line')
    const off = installSurfaceGuards()
    const menu = new MouseEvent('contextmenu', { bubbles: true, cancelable: true })
    r.canvas.dispatchEvent(menu)
    off()
    expect(menu.defaultPrevented).toBe(true)
  })

  it('a double click ends the chain after the segment its first click made, and adds nothing more', async () => {
    click(r.at(A))
    click(r.at(B))
    click(r.at(B)) // the second click of a double click lands on the point the first one placed
    await r.flush()
    expect(r.adds()).toHaveLength(1)
    expect(picks()).toBe(0)
  })

  it('a click on the last point ends the chain', async () => {
    await chained()
    click(r.at(B))
    await r.flush()
    expect(r.adds()).toHaveLength(1)
    expect(picks()).toBe(0)
  })

  it('a click on an existing point (the first corner of a loop, closing it) makes its segment and ends the chain, as the desktop does', async () => {
    click(r.at(A))
    click(r.at([0, 48]))
    await r.flush()
    expect(r.adds()).toHaveLength(1)
    expect(picks()).toBe(0)
  })

  it('a pen tap on the last point ends the chain and adds no segment', async () => {
    r.stroke(r.at(A))
    r.stroke(r.at(B))
    await r.flush()
    expect(picks()).toBe(1)
    r.stroke(r.at([B[0] + 0.3, B[1] - 0.2])) // a pen's tap is not exact
    await r.flush()
    expect(r.adds()).toHaveLength(1)
    expect(picks()).toBe(0)
  })

  it('a finger tap on the last point ends the chain; a tap elsewhere does nothing', async () => {
    r.stroke(r.at(A))
    r.stroke(r.at(B))
    await r.flush()
    const tap = (p: { x: number; y: number }) => {
      r.fire('pointerdown', { pointerId: 3, pointerType: 'touch', clientX: p.x, clientY: p.y })
      r.fire('pointerup', { pointerId: 3, pointerType: 'touch', clientX: p.x, clientY: p.y })
    }
    tap(r.at([45, 42]))
    expect(picks()).toBe(1)
    tap(r.at(B))
    expect(picks()).toBe(0)
    expect(r.adds()).toHaveLength(1)
  })

  it('the foot hint names the endings for the pointer in use', () => {
    r.pen('pointermove', r.at(A))
    r.mode.update()
    expect(r.parent.querySelector('[data-testid="aim-hint"]')!.textContent).toContain('Tap the last point')
    mouse('pointermove', r.at(A))
    r.mode.update()
    expect(r.parent.querySelector('[data-testid="aim-hint"]')!.textContent).toMatch(/Double-click, right-click or press Esc/)
  })

  it('Esc is left alone while a field has the keys, and while the number pad is editing', async () => {
    await chained()
    const field = document.createElement('input')
    document.body.append(field)
    key('Escape', field)
    expect(picks()).toBe(1)
    field.remove()
    const resume = suspendKeys()
    key('Escape')
    expect(picks()).toBe(1)
    resume()
    key('Escape')
    expect(picks()).toBe(0)
  })
})

describe('the spline tool', () => {
  const PTS: [number, number][] = [[6, 38], [16, 42], [26, 38], [36, 42], [44, 40]]
  beforeEach(() => r.store.chooseTool('spline'))
  const place = (n: number) => PTS.slice(0, n).forEach((p) => r.stroke(r.at(p)))

  it('each commit adds a point and nothing is sent until the spline is finished', () => {
    place(4)
    expect(r.mode.report()!.draw.picks).toHaveLength(4)
    expect(r.adds()).toHaveLength(0)
    expect(r.store.getState().drawing).toBe(4)
  })

  it('Finish sends an open spline through the points placed', async () => {
    place(5)
    r.store.finishShape()
    await r.flush()
    expect(r.adds()).toHaveLength(1)
    const m = r.adds()[0]!
    expect(m['shape']).toBe('spline')
    expect(m['closed']).toBeUndefined()
    const picks = m['picks'] as number[][]
    expect(picks).toHaveLength(5)
    close(picks[0]!, PTS[0]!)
    close(picks[4]!, PTS[4]!)
    expect(r.mode.report()!.draw.picks).toHaveLength(0)
  })

  it('a second commit on the last point also finishes it open', async () => {
    place(4)
    r.stroke(r.at(PTS[3]!))
    await r.flush()
    expect(r.adds()).toHaveLength(1)
    expect((r.adds()[0]!['picks'] as number[][]).length).toBe(4)
    expect(r.adds()[0]!['closed']).toBeUndefined()
  })

  it('a commit on the first point closes it', async () => {
    place(5)
    r.stroke(r.at(PTS[0]!))
    await r.flush()
    expect(r.adds()).toHaveLength(1)
    const m = r.adds()[0]!
    expect(m['shape']).toBe('spline')
    expect(m['closed']).toBe(true)
    expect((m['picks'] as number[][]).length).toBe(5)
  })

  it('a commit on the first point with only two points places a third instead of closing', () => {
    place(2)
    r.stroke(r.at(PTS[0]!))
    expect(r.adds()).toHaveLength(0)
  })

  it('Finish with one point sends nothing and drops it', async () => {
    place(1)
    r.store.finishShape()
    await r.flush()
    expect(r.adds()).toHaveLength(0)
    expect(r.mode.report()!.draw.picks).toHaveLength(0)
  })

  it('undo takes back the last point; with none left it is the sketch\'s own undo', () => {
    place(3)
    r.store.undo()
    expect(r.mode.report()!.draw.picks).toHaveLength(2)
    expect(r.store.getState().drawing).toBe(2)
    r.store.undo()
    r.store.undo()
    expect(r.mode.report()!.draw.picks).toHaveLength(0)
    expect(r.sent.some((m) => m['type'] === 'sketch.undo')).toBe(false) // the fixture sketch has nothing to undo
  })

  it('shows the curve through the points and the aim as the band', () => {
    place(3)
    r.pen('pointerdown', r.at(PTS[3]!))
    r.mode.update()
    expect(r.parent.querySelectorAll('[data-kind="band"]').length).toBe(1)
  })
})
