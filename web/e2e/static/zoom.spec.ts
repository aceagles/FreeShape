import { expect, test } from '@playwright/test'
import type { Page } from '@playwright/test'
import { singleDocument } from '../support/scripted.ts'

// FS-78: the page itself never zooms. Two fingers on a bar, a panel or a menu used to zoom the whole app shell; only the
// view zooms, and that is the model. Against a scripted socket (no freeshape serve).
// No test here makes the gesture itself: Playwright has no pinch for WebKit, and headless Chromium does not zoom the page
// for a synthesised one with or without the fix, so such a test passes either way. These check what the fix is made of.
async function open(page: Page) {
  await singleDocument().install(page)
  await page.goto('/')
  await expect(page.getByTestId('document-name')).toHaveText('Bracket')
}

/** What a finger lands on outside the view. */
const SHELL_PARTS = ['[data-region="top-bar"]', '[data-region="top-bar"] button', '[data-region="tool-strip"] button', '[data-region="left-column"]']

test('the root allows panning only, and the view takes every gesture itself', async ({ page }) => {
  await open(page)
  const action = (sel: string) => page.locator(sel).first().evaluate((el) => getComputedStyle(el).touchAction)
  // pan-x pan-y: one finger scrolls a list, two fingers do not zoom the page. `manipulation` would allow the pinch.
  expect(await action('html')).toBe('pan-x pan-y')
  expect(await action('body')).toBe('pan-x pan-y')
  expect(await action('.viewport')).toBe('none')
  const meta = await page.locator('meta[name="viewport"]').getAttribute('content')
  expect(meta).toContain('maximum-scale=1')
  expect(meta).toContain('user-scalable=no')
})

test("Safari's pinch events and Ctrl+wheel are cancelled on the bars and panels; a plain wheel is not", async ({ page }) => {
  await open(page)
  for (const sel of SHELL_PARTS) {
    const got = await page.locator(sel).first().evaluate((el) => {
      const fire = (e: Event): boolean => {
        el.dispatchEvent(e)
        return e.defaultPrevented
      }
      const ev = (type: string): Event => new Event(type, { bubbles: true, cancelable: true })
      const wheel = (init: WheelEventInit): Event => new WheelEvent('wheel', { bubbles: true, cancelable: true, deltaY: -40, ...init })
      return {
        gesturestart: fire(ev('gesturestart')),
        gesturechange: fire(ev('gesturechange')),
        gestureend: fire(ev('gestureend')),
        ctrlWheel: fire(wheel({ ctrlKey: true })),
        plainWheel: fire(wheel({})),
      }
    })
    expect(got, sel).toEqual({ gesturestart: true, gesturechange: true, gestureend: true, ctrlWheel: true, plainWheel: false })
  }
})
