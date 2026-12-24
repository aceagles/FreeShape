import { Vector3 } from 'three'
import { describe, expect, it } from 'vitest'
import { ORBIT_RATE, STANDARD_VIEWS, ViewCamera } from './camera'
import type { StandardView } from './camera'

const near = (a: readonly number[], b: readonly number[], tol = 1e-3) => a.forEach((v, i) => expect(v).toBeCloseTo(b[i]!, -Math.log10(tol)))

describe('standard views', () => {
  const expected: Record<StandardView, { right: number[]; up: number[] }> = {
    front: { right: [1, 0, 0], up: [0, 0, 1] },
    back: { right: [-1, 0, 0], up: [0, 0, 1] },
    left: { right: [0, -1, 0], up: [0, 0, 1] },
    right: { right: [0, 1, 0], up: [0, 0, 1] },
    top: { right: [1, 0, 0], up: [0, 1, 0] },
    bottom: { right: [1, 0, 0], up: [0, -1, 0] },
    iso: { right: [0.7071, 0.7071, 0], up: [-0.4082, 0.4082, 0.8165] },
  }
  for (const name of Object.keys(STANDARD_VIEWS) as StandardView[]) {
    it(`${name} looks the right way with the right axes on screen`, () => {
      const v = new ViewCamera()
      v.roll = 1
      v.setBack(STANDARD_VIEWS[name])
      expect(v.roll).toBe(0)
      const { right, up } = v.axes()
      near(right.toArray(), expected[name].right)
      near(up.toArray(), expected[name].up)
    })
  }

  it('top and bottom look straight along Z', () => {
    expect(STANDARD_VIEWS.top).toEqual([0, 0, 1])
    expect(STANDARD_VIEWS.bottom).toEqual([0, 0, -1])
  })

  it('Normal to snaps to the nearest axis view, or looks at a given normal', () => {
    const v = new ViewCamera()
    v.setBack([0.3, -0.2, 1])
    v.normalTo()
    near(v.state().back, [0, 0, 1])
    v.setBack([0.2, -1, 0.3])
    v.normalTo()
    near(v.state().back, [0, -1, 0])
    v.normalTo([-0.1, 0.1, -0.9])
    near(v.state().back, [0, 0, -1])
  })
})

describe('orbit', () => {
  const PIVOT = new Vector3(12, -7, 5)
  const frame = (v: ViewCamera) => {
    const { right, up, back } = v.axes()
    return { right: right.toArray(), up: up.toArray(), back: back.toArray(), target: v.target.toArray() }
  }
  /** A view with the pivot off centre, so a pivot that slips shows. */
  const start = (name: StandardView): ViewCamera => {
    const v = new ViewCamera()
    v.setBack(STANDARD_VIEWS[name])
    v.target.set(3, 4, -2)
    v.apply()
    return v
  }

  it('a quarter turn right from Front gives Left, a quarter turn down gives Top with X to the right', () => {
    const quarter = Math.PI / 2 / ORBIT_RATE
    const a = start('front')
    a.orbit(quarter, 0, PIVOT)
    near(a.axes().back.toArray(), [-1, 0, 0], 1e-9)
    near(a.axes().up.toArray(), [0, 0, 1], 1e-9)
    const b = start('front')
    b.orbit(0, quarter, PIVOT)
    near(b.axes().back.toArray(), [0, 0, 1], 1e-9)
    near(b.axes().right.toArray(), [1, 0, 0], 1e-9)
    near(b.axes().up.toArray(), [0, 1, 0], 1e-9)
  })

  for (const way of [1, -1]) {
    it(`a long vertical drag ${way > 0 ? 'down' : 'up'} goes over the pole and round in even steps, the pivot fixed on screen`, () => {
      for (const name of ['front', 'iso'] as const) {
        // the first lands exactly on the poles (a quarter turn is 25 steps from Front); the second steps over them
        for (const steps of [100, 157]) {
          const v = start(name)
          const first = frame(v)
          const at = v.project([PIVOT.x, PIVOT.y, PIVOT.z])
          const dy = (way * 2 * Math.PI) / ORBIT_RATE / steps
          const side = v.axes().right.clone()
          let highest = -Infinity
          let lowest = Infinity
          let upsideDown = false
          let before = v.axes()
          for (let k = 0; k < steps; k++) {
            v.orbit(0, dy, PIVOT)
            const now = v.axes()
            // every step turns the view by the same angle: no clamp at the pole, no flip of the image past it
            expect(before.back.angleTo(now.back)).toBeCloseTo(Math.abs(dy) * ORBIT_RATE, 9)
            expect(before.up.angleTo(now.up)).toBeCloseTo(Math.abs(dy) * ORBIT_RATE, 9)
            // dragging down brings the top of the model towards the eye: the eye goes the way that was up
            expect(now.back.clone().sub(before.back).dot(before.up) * way).toBeGreaterThan(0)
            near(now.right.toArray(), side.toArray(), 1e-9)
            const p = v.project([PIVOT.x, PIVOT.y, PIVOT.z])
            expect(p.x).toBeCloseTo(at.x, 6)
            expect(p.y).toBeCloseTo(at.y, 6)
            highest = Math.max(highest, now.back.z)
            lowest = Math.min(lowest, now.back.z)
            if (now.up.z < -0.5) upsideDown = true
            before = now
          }
          if (name === 'front') {
            // the eye went through straight above and straight below
            expect(highest).toBeGreaterThan(0.999)
            expect(lowest).toBeLessThan(-0.999)
          }
          expect(upsideDown).toBe(true)
          // a full turn comes back to where it began
          const last = frame(v)
          near(last.back, first.back, 1e-9)
          near(last.up, first.up, 1e-9)
          near(last.right, first.right, 1e-9)
          near(last.target, first.target, 1e-6)
          expect(Math.abs(Math.sin(v.roll / 2))).toBeLessThan(1e-9)
        }
      }
    })
  }

  it('a horizontal drag turns the view about its own up axis: upside down, at the pole, and rolled', () => {
    const half = Math.PI / ORBIT_RATE
    const cases: Record<string, () => ViewCamera> = {
      'upside down': () => {
        const v = start('iso')
        v.orbit(0, half, PIVOT)
        expect(v.axes().up.z).toBeLessThan(0)
        return v
      },
      'at the top view': () => start('top'),
      'at the bottom view': () => start('bottom'),
      'at the pole reached by a drag': () => {
        const v = start('front')
        v.orbit(0, half / 2, PIVOT)
        expect(v.axes().back.z).toBeGreaterThan(1 - 1e-12)
        return v
      },
      rolled: () => {
        const v = start('iso')
        v.gesture(400, 300, 400, 300, 1, 0.4)
        return v
      },
    }
    for (const [name, make] of Object.entries(cases)) {
      for (const way of [1, -1]) {
        const v = make()
        const first = frame(v)
        const at = v.project([PIVOT.x, PIVOT.y, PIVOT.z])
        const steps = 60
        const dx = (way * 2 * Math.PI) / ORBIT_RATE / steps
        const up = v.axes().up.clone()
        let before = v.axes()
        for (let k = 0; k < steps; k++) {
          v.orbit(dx, 0, PIVOT)
          const now = v.axes()
          expect(before.back.angleTo(now.back), name).toBeCloseTo(Math.abs(dx) * ORBIT_RATE, 9)
          // dragging right brings the model's left side round to the front: the eye goes left
          expect(now.back.clone().sub(before.back).dot(before.right) * way, name).toBeLessThan(0)
          near(now.up.toArray(), up.toArray(), 1e-9)
          const p = v.project([PIVOT.x, PIVOT.y, PIVOT.z])
          expect(p.x, name).toBeCloseTo(at.x, 6)
          expect(p.y, name).toBeCloseTo(at.y, 6)
          before = now
        }
        const last = frame(v)
        near(last.back, first.back, 1e-9)
        near(last.right, first.right, 1e-9)
        near(last.target, first.target, 1e-6)
      }
    }
  })

  it('a diagonal drag keeps the pivot fixed and a standard view puts Z back up afterwards', () => {
    const v = start('iso')
    const at = v.project([PIVOT.x, PIVOT.y, PIVOT.z])
    for (let k = 0; k < 200; k++) {
      v.orbit(7, -11, PIVOT)
      const p = v.project([PIVOT.x, PIVOT.y, PIVOT.z])
      expect(p.x).toBeCloseTo(at.x, 6)
      expect(p.y).toBeCloseTo(at.y, 6)
      const { right, up, back } = v.axes()
      expect(right.dot(up)).toBeCloseTo(0, 12)
      expect(new Vector3().crossVectors(right, up).dot(back)).toBeCloseTo(1, 12)
    }
    v.setBack(STANDARD_VIEWS.iso)
    expect(v.roll).toBe(0)
    near(v.axes().up.toArray(), [-0.4082, 0.4082, 0.8165])
  })

  it('a view put back from its state is the same view after an orbit over the pole', () => {
    const v = start('iso')
    v.orbit(30, 260, PIVOT)
    const w = new ViewCamera()
    w.restore(v.state())
    near(frame(w).right, frame(v).right, 1e-12)
    near(frame(w).up, frame(v).up, 1e-12)
    near(w.state().up, v.state().up, 1e-12)
  })
})

describe('fit', () => {
  it('keeps a fitted model out from under the view cube in every standard view', () => {
    const lo = [0, -20, 0] as const
    const hi = [60, 20, 45] as const
    for (const [w, h] of [
      [1024, 768],
      [1366, 1024],
    ] as const) {
      for (const name of Object.keys(STANDARD_VIEWS) as StandardView[]) {
        const v = new ViewCamera()
        v.resize(w, h)
        v.setBack(STANDARD_VIEWS[name])
        v.fit({ lo, hi })
        for (const x of [lo[0], hi[0]])
          for (const y of [lo[1], hi[1]])
            for (const z of [lo[2], hi[2]]) {
              const p = v.project([x, y, z])
              expect(p.y).toBeGreaterThanOrEqual(84 - 1e-6)
              expect(p.y).toBeLessThanOrEqual(h - 60 + 1e-6)
            }
      }
    }
  })
})
