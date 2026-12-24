import { expect, it } from 'vitest'
import type { Points, PointsMaterial } from 'three'
import type { LineSegments2 } from 'three/addons/lines/LineSegments2.js'
import { sceneColor, sceneDraw } from '../theme/tokens'
import { MeasureLine } from './measureLine'

it('draws nothing until it has two ends, then a dashed line over the model with a dot at each end', () => {
  const m = new MeasureLine()
  expect(m.group.visible).toBe(false)
  expect(m.ends).toBeNull()
  m.set([
    [0, 0, 0],
    [0, 30, 40],
  ])
  expect(m.group.visible).toBe(true)
  expect(m.ends).toEqual([
    [0, 0, 0],
    [0, 30, 40],
  ])
  const [line, dots] = m.group.children as [LineSegments2, Points]
  // the desktop's style: orange, dashed, never hidden by the model
  expect(line.material.dashed).toBe(true)
  expect(line.material.depthTest).toBe(false)
  expect(line.material.linewidth).toBe(sceneDraw.measureWidth)
  // the colour reaches the screen as the desktop's: it goes in as linear, because the material encodes to sRGB
  expect(line.material.color.clone().convertLinearToSRGB().toArray().map((c) => Math.round(c * 100) / 100)).toEqual([...sceneColor.measure])
  expect((dots.material as PointsMaterial).color.equals(line.material.color)).toBe(true)
  expect(Array.from(line.geometry.getAttribute('instanceDistanceEnd').array as ArrayLike<number>)).toContain(50)
  expect(Array.from(dots.geometry.getAttribute('position').array)).toEqual([0, 0, 0, 0, 30, 40])
  // dashes keep their length on screen: 4 px per mm makes a dash 16 px for 4 mm
  m.update(800, 600, 0.25)
  expect(line.material.dashScale).toBe(4)
  expect([line.material.resolution.x, line.material.resolution.y]).toEqual([800, 600])
  m.set(null)
  expect(m.group.visible).toBe(false)
  expect(m.ends).toBeNull()
  m.dispose()
})
