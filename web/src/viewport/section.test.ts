import { describe, expect, it } from 'vitest'
import { DEFAULT_VIEW, TabView } from './visibility'

describe('Section view state (card I5.3)', () => {
  it('starts off, turns on unflipped, flips, and turning off clears it', () => {
    const v = new TabView()
    expect(v.getState().section).toBeNull()
    expect(v.getState()).toBe(DEFAULT_VIEW)
    expect(v.toggleSection()).toBe(true)
    expect(v.getState().section).toEqual({ flip: false })
    v.flipSection()
    expect(v.getState().section).toEqual({ flip: true })
    v.flipSection()
    expect(v.getState().section).toEqual({ flip: false })
    expect(v.toggleSection()).toBe(false)
    expect(v.getState().section).toBeNull()
  })

  it('flip does nothing while the section is off, and a turn-on after a flip starts unflipped', () => {
    const v = new TabView()
    const before = v.getState()
    v.flipSection()
    expect(v.getState()).toBe(before)
    v.toggleSection()
    v.flipSection()
    v.toggleSection()
    v.toggleSection()
    expect(v.getState().section).toEqual({ flip: false })
  })

  it('tells its listeners once for each change', () => {
    const v = new TabView()
    let n = 0
    v.subscribe(() => n++)
    v.toggleSection()
    v.flipSection()
    v.toggleSection()
    expect(n).toBe(3)
  })
})
