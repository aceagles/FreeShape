import { mkdirSync } from 'node:fs'
import { expect, test } from '@playwright/test'
import type { Locator, Page } from '@playwright/test'
import { openApp } from './support/app.ts'
import { closeAll } from './support/docs.ts'
import { featureRow } from './support/features.ts'

// FS-78: a tab left open across a server restart on a new build keeps running the old client. The client compares the
// hashed files its own index.html named with the ones `/` names now (src/net/buildCheck.ts), on a reconnect and when
// the page comes back into view, and offers a reload in a row above the app. Here the newer build is played by
// answering the client's own fetch of `/` with other file names; the page's navigations go to the real server.
// FS_SHOT_DIR, when set, gets a screenshot of each size.

test.afterEach(async ({ page }) => closeAll(page.request))

const banner = (page: Page) => page.getByTestId('update-banner')

/** From now on the server "serves a newer build" to the client's check (not to a page load). */
async function serveNewerBuild(page: Page): Promise<void> {
  await page.route(
    (url) => url.pathname === '/',
    async (route) => {
      if (route.request().resourceType() === 'document') return route.fallback()
      const real = await (await route.fetch()).text()
      expect(real).toContain('/assets/index-')
      await route.fulfill({ contentType: 'text/html', body: real.replace(/\/assets\/index-/g, '/assets/index-NEWER') })
    },
  )
}
/** What the browser does when the tab or the installed app is brought back to the front. */
const comeBackIntoView = (page: Page) => page.evaluate(() => void document.dispatchEvent(new Event('visibilitychange')))

async function box(target: Locator): Promise<{ left: number; right: number; top: number; bottom: number }> {
  const b = await target.boundingBox()
  if (!b) throw new Error('not on screen')
  return { left: b.x, right: b.x + b.width, top: b.y, bottom: b.y + b.height }
}

async function shot(page: Page, name: string): Promise<void> {
  const dir = process.env.FS_SHOT_DIR
  if (!dir) return
  mkdirSync(dir, { recursive: true })
  await page.screenshot({ path: `${dir}/${name}.png` })
}

async function openExtrude(page: Page): Promise<Locator> {
  await openApp(page)
  await featureRow(page, 'Extrude 1').dblclick()
  const dialog = page.getByRole('dialog', { name: 'Extrude 1' })
  await expect(dialog).toBeVisible()
  return dialog
}

/** The banner is a row of its own: the whole app, the open dialog included, sits under it and still ends at the window's foot. */
async function expectClearOf(page: Page, dialog: Locator, size: { width: number; height: number }): Promise<void> {
  const b = await box(banner(page))
  expect([b.left, b.top, b.right]).toEqual([0, 0, size.width])
  const shell = await box(page.getByTestId('shell'))
  expect(shell.top).toBeCloseTo(b.bottom, 0)
  expect(shell.bottom).toBeCloseTo(size.height, 0)
  await expect(dialog).toBeVisible()
  expect((await box(dialog)).top).toBeGreaterThanOrEqual(b.bottom)
  expect((await box(page.locator('.top-bar'))).top).toBeGreaterThanOrEqual(b.bottom - 0.5)
}

test('no banner while the server serves the build the page runs', async ({ page }) => {
  await openApp(page, { model: false })
  const asked = page.waitForResponse((r) => new URL(r.url()).pathname === '/' && r.request().resourceType() !== 'document')
  await comeBackIntoView(page)
  expect((await asked).status()).toBe(200)
  await expect(banner(page)).toHaveCount(0)
})

test('a newer build on the server brings the banner; it leaves an open dialog alone, and Reload reloads the page', async ({ page }) => {
  const dialog = await openExtrude(page)
  const before = await box(dialog)
  await expect(banner(page)).toHaveCount(0)
  const focused = () => page.evaluate(() => document.activeElement?.outerHTML.slice(0, 120) ?? null)
  const hadFocus = await focused()

  await serveNewerBuild(page)
  await comeBackIntoView(page)
  await expect(banner(page)).toBeVisible()
  await expect(banner(page)).toContainText('A new version is available')
  // nothing reloaded by itself, the dialog is still open and the same size, and the focus is where it was
  await expectClearOf(page, dialog, { width: 1024, height: 768 })
  const after = await box(dialog)
  expect(after.right - after.left).toBeCloseTo(before.right - before.left, 0)
  expect(await focused()).toBe(hadFocus)
  await shot(page, 'reload-prompt-1024x768')

  // Later puts it off; the next check brings it back
  await banner(page).getByRole('button', { name: 'Later' }).click()
  await expect(banner(page)).toHaveCount(0)
  await expect(dialog).toBeVisible()
  await comeBackIntoView(page)
  await expect(banner(page)).toBeVisible()

  // Reload loads the page again; the server (the real one now) serves the build the new page runs, so no banner
  await page.unrouteAll({ behavior: 'wait' })
  await page.evaluate(() => {
    ;(window as unknown as { __beforeReload?: boolean }).__beforeReload = true
  })
  const loaded = page.waitForEvent('load')
  await banner(page).getByRole('button', { name: 'Reload' }).click()
  await loaded
  await expect.poll(() => page.evaluate(() => (window as unknown as { __beforeReload?: boolean }).__beforeReload ?? false)).toBe(false)
  // as after any reload with one Document open: straight back into it, and the dialog that was open is gone
  await expect(page.getByTestId('shell')).toBeVisible({ timeout: 30_000 })
  await expect(page.getByTestId('link-status')).toHaveText('Connected', { timeout: 30_000 })
  await expect(banner(page)).toHaveCount(0)
  await expect(page.getByRole('dialog')).toHaveCount(0)
})

test.describe('a phone on its side, 874 x 402', () => {
  const PHONE = { width: 874, height: 402 }
  const INSET = { right: 59, bottom: 21, left: 59 }
  test.use({ viewport: PHONE })

  test('the banner is one short row that keeps clear of the notch, over an open dialog', async ({ page }) => {
    const dialog = await openExtrude(page)
    // no browser emulates env(safe-area-inset-*): set the properties the styles read them through (as s9_phone does)
    await page.addStyleTag({ content: `:root{--safe-top:0px;--safe-right:${INSET.right}px;--safe-bottom:${INSET.bottom}px;--safe-left:${INSET.left}px}` })
    await serveNewerBuild(page)
    await comeBackIntoView(page)
    await expect(banner(page)).toBeVisible()
    await expectClearOf(page, dialog, PHONE)
    const b = await box(banner(page))
    expect(b.bottom - b.top).toBeLessThanOrEqual(40)
    expect((await box(banner(page).locator('.update-text'))).left).toBeGreaterThanOrEqual(INSET.left)
    for (const name of ['Reload', 'Later']) {
      const button = await box(banner(page).getByRole('button', { name }))
      expect(button.right, name).toBeLessThanOrEqual(PHONE.width - INSET.right)
    }
    await shot(page, 'reload-prompt-874x402')
  })
})

test('the banner shows on the home screen too', async ({ page }) => {
  await closeAll(page.request)
  await page.goto('/')
  await expect(page.getByTestId('home')).toBeVisible()
  await serveNewerBuild(page)
  await comeBackIntoView(page)
  await expect(banner(page)).toBeVisible()
  const b = await box(banner(page))
  expect((await box(page.getByTestId('home'))).top).toBeCloseTo(b.bottom, 0)
})
