import { describe, expect, it } from 'vitest'
import type { ViewSnap } from '../wire'
import { pickPoint, SNAP_PX, snapIn } from './snap'

// A 60 x 40 plate's front-on outline at (100, 100) .. (160, 140) with an r 5 hole centred at (115, 120): its corners, the
// hole's centre (also listed as a plain point at the same spot, as the engine can), the four edges and the hole's circle.
const SNAP: ViewSnap = {
  points: [
    [100, 100],
    [160, 100],
    [160, 140],
    [100, 140],
    [115, 120],
    [115, 120],
  ],
  centre: [false, false, false, false, false, true],
  lines: [
    [100, 100, 160, 100],
    [160, 100, 160, 140],
    [160, 140, 100, 140],
    [100, 140, 100, 100],
  ],
  circles: [[115, 120, 5]],
}

/** The touch radius in mm at a zoom of 2 px per mm. */
const TOL = SNAP_PX / 2

describe('snapping under the pen', () => {
  it('picks the nearest snap point within the touch radius', () => {
    const a = snapIn('V1', SNAP, [161, 101], TOL)
    expect(a).toEqual({ kind: 'point', view: 'V1', k: 1, at: [160, 100], centre: false })
    // nearer the top right corner than the bottom right one, both within reach of a large radius
    expect(snapIn('V1', SNAP, [158, 104], 30)).toMatchObject({ kind: 'point', k: 1 })
    expect(snapIn('V1', SNAP, [158, 136], 30)).toMatchObject({ kind: 'point', k: 2 })
  })

  it('picks nothing outside the touch radius', () => {
    // the bottom edge is the nearest thing: 6.9 mm away is within the radius of 7 mm, 7.1 mm is not
    expect(snapIn('V1', SNAP, [130, 106.9], TOL)).toMatchObject({ kind: 'line', k: 0 })
    expect(snapIn('V1', SNAP, [130, 107.1], TOL)).toBeNull()
    // off the top right corner diagonally: 7.2 mm is out of reach, 6.9 mm picks it
    expect(snapIn('V1', SNAP, [160 + 5.1, 140 + 5.1], TOL)).toBeNull()
    expect(snapIn('V1', SNAP, [160 + 4.9, 140 + 4.9], TOL)).toMatchObject({ kind: 'point', k: 2 })
    expect(snapIn('V1', SNAP, [137.5, 120], TOL)).toBeNull()
    expect(snapIn('V1', SNAP, [100 - TOL - 0.01, 70], TOL)).toBeNull()
  })

  it('takes a hole centre over a corner at the same spot, and a point over an edge or circle', () => {
    expect(snapIn('V1', SNAP, [115.5, 120.2], TOL)).toMatchObject({ kind: 'point', k: 5, centre: true })
    // on the bottom edge 2 mm from its corner: the corner is within reach and wins
    expect(snapIn('V1', SNAP, [102, 100], TOL)).toMatchObject({ kind: 'point', k: 0 })
  })

  it('picks the nearer of a circle and an edge when no point is in reach', () => {
    const rim = snapIn('V1', SNAP, [115, 126], 3)
    expect(rim).toEqual({ kind: 'circle', view: 'V1', k: 0, c: [115, 120], r: 5 })
    expect(pickPoint(rim!)).toEqual([115, 120])
    const edge = snapIn('V1', SNAP, [130, 101], 3)
    expect(edge).toEqual({ kind: 'line', view: 'V1', k: 0, a: [100, 100], b: [160, 100] })
    expect(pickPoint(edge!)).toBeNull()
  })
})
