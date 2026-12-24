import { expect, test } from '@playwright/test'
import type { Locator, Page } from '@playwright/test'
import { openApp } from './support/app.ts'
import { closeAll } from './support/docs.ts'
import { viewCanvas } from './support/viewport.ts'

// FS-78: a phone on its side. The page covers the whole screen (viewport-fit=cover), so the bars and the view run to the
// screen's edges and only what is read or tapped keeps clear of the notch and the home indicator. No browser emulates
// env(safe-area-inset-*), so these tests set the custom properties shell.css reads them through (--safe-*) to what an
// iPhone reports on its side: 59 px left and right, 21 px at the foot. What a real phone reports is not tested here.
const PHONE = { width: 874, height: 402 }
const INSET = { right: 59, bottom: 21, left: 59 }

test.afterEach(async ({ page }) => closeAll(page.request))

const setInsets = (page: Page) =>
  page.addStyleTag({ content: `:root{--safe-top:0px;--safe-right:${INSET.right}px;--safe-bottom:${INSET.bottom}px;--safe-left:${INSET.left}px}` })

async function rect(target: Locator): Promise<{ left: number; right: number; top: number; bottom: number }> {
  const b = await target.boundingBox()
  if (!b) throw new Error('not on screen')
  return { left: b.x, right: b.x + b.width, top: b.y, bottom: b.y + b.height }
}

test.describe('a phone on its side, 874 x 402', () => {
  test.use({ viewport: PHONE })

  test('the bars and the view span the screen; the controls keep clear of the notch and the home indicator', async ({ page }) => {
    await openApp(page, { document: 'Hinge' })
    await setInsets(page)
    const viewport = page.getByTestId('shell-viewport')
    await expect.poll(async () => (await rect(viewport)).right).toBe(PHONE.width)

    // backgrounds: the shell, both bars and the view reach the screen's edges
    for (const region of [page.getByTestId('shell'), page.locator('.top-bar'), page.locator('.tool-strip')]) {
      const r = await rect(region)
      expect([r.left, r.right]).toEqual([0, PHONE.width])
    }
    expect((await rect(page.getByTestId('shell'))).bottom).toBe(PHONE.height)
    const view = await rect(viewport)
    expect([view.right, view.bottom]).toEqual([PHONE.width, PHONE.height])
    // the canvas fills the view and was resized with it: its drawing buffer has the shape of its box
    const canvas = await rect(viewCanvas(page))
    expect(canvas).toEqual(view)
    await expect
      .poll(() => viewCanvas(page).evaluate((c: HTMLCanvasElement) => Math.abs(c.width / c.height - c.clientWidth / c.clientHeight)))
      .toBeLessThan(0.01)

    // controls: nothing to tap in the bars, the column or the view's corners is under an inset
    const safeRight = PHONE.width - INSET.right
    const topBar = page.locator('.top-bar > *')
    expect((await rect(topBar.first())).left).toBeGreaterThanOrEqual(INSET.left)
    expect((await rect(topBar.last())).right).toBeLessThanOrEqual(safeRight)
    expect((await rect(page.locator('.tool-strip > *').first())).left).toBeGreaterThanOrEqual(INSET.left)
    expect((await rect(page.getByTestId('left-column'))).left).toBe(INSET.left)
    expect((await rect(page.locator('.left-column .panel'))).bottom).toBeLessThanOrEqual(PHONE.height - INSET.bottom)
    expect((await rect(page.locator('.viewport-cube-slot'))).right).toBeLessThanOrEqual(safeRight)
  })

  test("the second tab's name is whole, and the link shows as its dot", async ({ page }) => {
    await openApp(page, { document: 'Hinge' })
    await setInsets(page)
    const strip = await rect(page.locator('.top-bar-tabs'))
    const tabs = page.locator('.top-bar-tabs .tab-button')
    await expect(tabs.nth(1)).toHaveText('hinge')
    for (const tab of [tabs.nth(0), tabs.nth(1)]) {
      const r = await rect(tab)
      expect(r.left).toBeGreaterThanOrEqual(strip.left)
      expect(r.right).toBeLessThanOrEqual(strip.right + 0.5)
    }
    const link = page.getByTestId('link-status')
    await expect(link.locator('.link-label')).toBeHidden()
    await expect(link.locator('.link-dot')).toBeVisible()
    await expect(link).toHaveAccessibleName('Connected, connection details')
    const box = await rect(link)
    expect(box.right - box.left).toBeGreaterThanOrEqual(44)
  })

  test('the mode switch is one button: it shows the current mode, and a tap changes to the other and back', async ({ page }) => {
    await openApp(page, { document: 'Hinge' })
    await setInsets(page)
    const buttons = page.getByTestId('mode-toggle').getByRole('button')
    await expect(buttons).toHaveCount(1)
    await expect(buttons).toHaveText('Tablet')
    await expect(buttons).toHaveAccessibleName('Tablet mode, switch to Desktop mode')
    const box = await rect(buttons)
    expect(box.right - box.left).toBeGreaterThanOrEqual(44)
    expect(box.bottom - box.top).toBe(44)
    const twoWide = 150 // the two-button switch at this width took about this much of the bar
    expect(box.right - box.left).toBeLessThan(twoWide / 2 + 20)

    await buttons.tap()
    await expect(page.getByTestId('shell')).toHaveAttribute('data-mode', 'desktop')
    await expect(buttons).toHaveCount(1)
    await expect(buttons).toHaveText('Desktop')
    await expect(buttons).toHaveAccessibleName('Desktop mode, switch to Tablet mode')
    // Desktop mode's bar still ends inside the screen
    expect((await rect(buttons)).right).toBeLessThanOrEqual(PHONE.width - INSET.right)
    await buttons.tap()
    await expect(page.getByTestId('shell')).toHaveAttribute('data-mode', 'tablet')
    await expect(buttons).toHaveText('Tablet')
  })
})

test('a tablet (1024 x 768, no insets) keeps its top bar: 8 px in from each edge, the link with its words', async ({ page }) => {
  await openApp(page, { document: 'Hinge' })
  const items = page.locator('.top-bar > *')
  expect((await rect(items.first())).left).toBe(8)
  expect((await rect(items.last())).right).toBe(1024 - 8)
  await expect(page.getByTestId('link-status').locator('.link-label')).toBeVisible()
  // the mode switch keeps its two buttons, the current mode pressed
  const modes = page.getByTestId('mode-toggle').getByRole('button')
  await expect(modes).toHaveText(['Desktop', 'Tablet'])
  await expect(modes.nth(1)).toHaveAttribute('aria-pressed', 'true')
  expect((await rect(page.getByTestId('left-column'))).left).toBe(0)
  expect((await rect(page.getByTestId('shell-viewport'))).right).toBe(1024)
  expect((await rect(page.locator('.viewport-cube-slot'))).right).toBe(1024 - 12)
})
