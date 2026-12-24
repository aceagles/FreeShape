import { afterEach, expect, it, vi } from 'vitest'
import { notchSide, readTurn, watchNotchSide } from './notch'

afterEach(() => {
  vi.unstubAllGlobals()
  delete document.documentElement.dataset.notch
})

it('a phone turned anticlockwise has its notch on the left, clockwise on the right', () => {
  expect(notchSide({ type: 'landscape-primary', angle: 90 })).toBe('left')
  expect(notchSide({ type: 'landscape-secondary', angle: 270 })).toBe('right')
})

it('an upright phone, and a screen whose natural way up is landscape, give no side', () => {
  expect(notchSide({ type: 'portrait-primary', angle: 0 })).toBeNull()
  expect(notchSide({ type: 'portrait-secondary', angle: 180 })).toBeNull()
  // a desktop monitor or a tablet: landscape at 0 degrees says nothing about a notch
  expect(notchSide({ type: 'landscape-primary', angle: 0 })).toBeNull()
  expect(notchSide({ type: 'landscape-secondary', angle: 180 })).toBeNull()
})

it('screen.orientation wins over window.orientation; without it window.orientation decides', () => {
  expect(notchSide({ type: 'portrait-primary', angle: 0, legacy: 90 })).toBeNull()
  expect(notchSide({ legacy: 90 })).toBe('left')
  expect(notchSide({ legacy: -90 })).toBe('right')
  expect(notchSide({ legacy: 0 })).toBeNull()
  expect(notchSide({ legacy: 180 })).toBeNull()
})

it('a browser that says nothing gives no side', () => {
  expect(notchSide({})).toBeNull()
  expect(notchSide({ type: undefined, angle: undefined, legacy: undefined })).toBeNull()
  expect(notchSide({ legacy: '90' })).toBeNull()
})

/** A stand-in for screen.orientation: an event target whose type and angle the test changes. */
function fakeScreen(type: string, angle: number) {
  const orientation = Object.assign(new EventTarget(), { type, angle })
  return { orientation }
}

it('readTurn reads screen.orientation and window.orientation, and survives a screen that throws', () => {
  vi.stubGlobal('screen', fakeScreen('landscape-secondary', 270))
  vi.stubGlobal('orientation', -90)
  expect(readTurn()).toEqual({ type: 'landscape-secondary', angle: 270, legacy: -90 })
  const broken = { get screen(): never { throw new Error('blocked') } } as unknown as Window
  expect(readTurn(broken)).toEqual({})
})

it('the watcher sets data-notch, follows the screen turning, and clears it when stopped', () => {
  const screen = fakeScreen('landscape-primary', 90)
  vi.stubGlobal('screen', screen)
  const root = document.documentElement
  const stop = watchNotchSide()
  expect(root.dataset.notch).toBe('left')

  Object.assign(screen.orientation, { type: 'landscape-secondary', angle: 270 })
  screen.orientation.dispatchEvent(new Event('change'))
  expect(root.dataset.notch).toBe('right')

  Object.assign(screen.orientation, { type: 'portrait-primary', angle: 0 })
  screen.orientation.dispatchEvent(new Event('change'))
  expect(root.dataset.notch).toBeUndefined()

  // a resize alone is enough (the event a browser without `change` still sends)
  Object.assign(screen.orientation, { type: 'landscape-primary', angle: 90 })
  window.dispatchEvent(new Event('resize'))
  expect(root.dataset.notch).toBe('left')

  stop()
  expect(root.dataset.notch).toBeUndefined()
  Object.assign(screen.orientation, { type: 'landscape-secondary', angle: 270 })
  screen.orientation.dispatchEvent(new Event('change'))
  window.dispatchEvent(new Event('resize'))
  expect(root.dataset.notch).toBeUndefined()
})

it('with no screen.orientation the watcher uses window.orientation and the orientationchange event', () => {
  vi.stubGlobal('screen', {})
  vi.stubGlobal('orientation', 90)
  const root = document.documentElement
  const stop = watchNotchSide()
  expect(root.dataset.notch).toBe('left')
  vi.stubGlobal('orientation', -90)
  window.dispatchEvent(new Event('orientationchange'))
  expect(root.dataset.notch).toBe('right')
  vi.stubGlobal('orientation', undefined)
  window.dispatchEvent(new Event('orientationchange'))
  expect(root.dataset.notch).toBeUndefined()
  stop()
})
