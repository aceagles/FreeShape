import { expect, test } from '@playwright/test'
import type { Page } from '@playwright/test'
import type { DisplayPart } from '../src/wire/index.ts'
import { makeRepeatedDocument, repeatedSpacing } from './repeated.ts'
import { checkSpacingByMeasure, firstTwoCopies, openDocument, waitForAllParts, watchRequests, COPIES, PARTS } from './support/loader.ts'
import { closeAll } from './support/docs.ts'
import { desktopMode } from './support/mode.ts'
import { project } from './support/pick.ts'
import { readViewport, settled } from './support/viewport.ts'

// Large Assembly Loading, slice S5, folder mode (card I5.3): the read-only tools on a model of Repeated parts. Measuring
// copy 0 against copy 1 gives the placed distance, a section plane through the middle of the grid leaves the parts on
// its kept side (and the parts it cuts away cannot be picked), and Isolate on a group leaves its 20 parts drawn.
// The fixture (tests/fixtures/repeated_parts.py) has no ordinary part: every shape is repeated 20 times.
test.afterEach(async ({ page }) => closeAll(page.request))

const NAME = 'Repeated l5'

/** Open the Document and wait for every part; returns the manifest's parts. */
async function openAll(page: Page) {
  const watch = watchRequests(page)
  await openDocument(page, NAME)
  await waitForAllParts(page)
  const parts = await watch.display!
  expect(parts).toHaveLength(PARTS)
  return parts
}

test.describe.configure({ mode: 'serial' })

/**
 * Section view through its controls, from the Front view (the view looks along y, so the plane is square to y, through the middle
 * of the model's box: between shape 5 and shape 6 of the fixture's twelve rows, which no part straddles). `turnOn` and `flip` are
 * the controls of the mode; `turnOff` ends it. On: the 120 parts at or beyond the middle (the side away from the eye); Flip: the
 * other 120; off: all 240 and no section.
 */
async function checkCentreSection(page: Page, parts: DisplayPart[], controls: { front: () => Promise<void>; turnOn: () => Promise<void>; flip: () => Promise<void>; turnOff: () => Promise<void> }) {
  await controls.front()
  await expect.poll(async () => (await readViewport(page)).camera.back[1]).toBeLessThan(-0.9)
  const lo = Math.min(...parts.map((p) => p.bbox[0][1]!))
  const hi = Math.max(...parts.map((p) => p.bbox[1][1]!))
  const middle = (lo + hi) / 2
  const far = parts.filter((p) => p.bbox[1][1]! >= middle).map((p) => p.id)
  const near = parts.filter((p) => p.bbox[0][1]! < middle).map((p) => p.id)
  expect(far.length + near.length, 'no part straddles the middle').toBe(PARTS)
  expect(far).toHaveLength(PARTS / 2)
  const kept = async () => [...((await readViewport(page)).sectionKept ?? [])].sort()
  expect((await readViewport(page)).sectionKept).toBeNull()
  await controls.turnOn()
  await expect.poll(async () => (await kept()).length).toBe(far.length)
  expect(await kept()).toEqual([...far].sort())
  await controls.flip()
  await expect.poll(async () => (await kept())[0]).toBe([...near].sort()[0])
  expect(await kept()).toEqual([...near].sort())
  await controls.turnOff()
  await expect.poll(async () => (await readViewport(page)).sectionKept).toBeNull()
  await expect.poll(async () => (await readViewport(page)).visibleParts).toBe(PARTS)
}

// Tablet mode, the pen: the helper of the loader slice, which picks the same face on both copies and reads the measure
test('measure copy 0 against copy 1 gives the fixture spacing', async ({ page, request }) => {
  test.setTimeout(420_000)
  await makeRepeatedDocument(request, NAME)
  const parts = await openAll(page)
  await checkSpacingByMeasure(page, parts, repeatedSpacing())

  // Tablet mode has the view cube's menu: its Front view, Section view and Flip section
  const cube = page.locator('[data-region="view-cube"]')
  const item = (name: string) => page.getByRole('menuitem', { name, exact: true }).or(page.getByRole('menuitemcheckbox', { name, exact: true }))
  await checkCentreSection(page, parts, {
    front: async () => {
      await cube.click()
      await item('Front').click()
    },
    turnOn: async () => {
      await cube.click()
      await item('Section view').click()
    },
    flip: async () => {
      await cube.click()
      await item('Flip section').click()
    },
    turnOff: async () => {
      await cube.click()
      await item('Section view').click()
    },
  })
})

test.describe('Desktop', () => {
  test.use(desktopMode)

  test('a section cuts where the parts sit, and isolate on a group leaves its parts', async ({ page, request }) => {
    test.setTimeout(420_000)
    await makeRepeatedDocument(request, NAME)
    const parts = await openAll(page)

    // section: a plane through the middle of the grid (the copies' columns sit 50 mm apart, 0 to 200 mm: x = 125 is between two)
    const cut = 125
    const expected = parts.filter((p) => p.bbox[1][0]! >= cut).map((p) => p.id)
    const dropped = parts.filter((p) => p.bbox[1][0]! < cut)
    expect(expected.length).toBe((PARTS * 2) / 5)
    expect(dropped.every((p) => p.bbox[1][0]! < cut - 1)).toBe(true) // no part straddles the plane: the counts are exact
    const [c0] = firstTwoCopies(parts)
    const centre = [0, 1, 2].map((i) => (c0.bbox[0][i]! + c0.bbox[1][i]!) / 2) as [number, number, number]
    const picksOn = async (id: string) => {
      const cam = (await settled(page)).camera
      const c = project(cam, centre)
      const spots: { x: number; y: number }[] = []
      for (let dy = -8; dy <= 8; dy += 2) for (let dx = -8; dx <= 8; dx += 2) spots.push({ x: c.x + dx, y: c.y + dy })
      const hits = await page.evaluate((spots) => spots.map((s) => window.__freeshapeViewport!.pickAt(s.x, s.y, 'mouse', ['face'])), spots)
      return hits.filter((h) => h !== null && h.part === id).length
    }
    expect(await picksOn(c0.id)).toBeGreaterThan(0)
    await page.evaluate((at) => window.__freeshapeViewport!.setSection({ normal: [1, 0, 0], at }), cut)
    await expect.poll(async () => (await readViewport(page)).sectionKept?.length ?? -1).toBe(expected.length)
    const kept = (await readViewport(page)).sectionKept!
    expect([...kept].sort()).toEqual([...expected].sort())
    expect(kept.length).toBeLessThan(PARTS)
    // the copy that is cut away is no longer there to pick
    expect(await picksOn(c0.id)).toBe(0)
    await page.evaluate(() => window.__freeshapeViewport!.setSection(null))
    await expect.poll(async () => (await readViewport(page)).sectionKept).toBeNull()
    expect(await picksOn(c0.id)).toBeGreaterThan(0)

    // Section view through the toolbar button and the View menu, then Ctrl+Shift+X (Desktop mode)
    const button = page.locator('.desktop-toolbar [data-tool="section"]')
    const view = page.locator('[data-region="top-bar"]').getByRole('button', { name: 'View', exact: true })
    await checkCentreSection(page, parts, {
      front: async () => void (await page.keyboard.press('Shift+1')),
      turnOn: async () => {
        await expect(button).toHaveAttribute('aria-pressed', 'false')
        await button.click()
        await expect(button).toHaveAttribute('aria-pressed', 'true')
      },
      flip: async () => {
        await view.click()
        await page.getByRole('menuitem', { name: 'Flip section', exact: true }).click()
      },
      turnOff: async () => {
        await button.click()
        await expect(button).toHaveAttribute('aria-pressed', 'false')
      },
    })
    await page.keyboard.press('Control+Shift+X')
    await expect.poll(async () => (await readViewport(page)).sectionKept?.length ?? -1).toBe(PARTS / 2)
    await expect(button).toHaveAttribute('aria-pressed', 'true')
    await page.keyboard.press('Control+Shift+X')
    await expect.poll(async () => (await readViewport(page)).sectionKept).toBeNull()

    // isolate: a group row selects its copies; Shift+I draws only those
    await page.locator('[data-group-row] .part-select').first().click()
    await expect(page.getByTestId('selection-count')).toContainText(String(COPIES))
    await page.keyboard.press('Shift+I')
    await expect.poll(async () => (await readViewport(page)).visibleParts).toBe(COPIES)
    const ids = (await readViewport(page)).visiblePartIds
    expect(new Set(ids.map((id) => parts.find((p) => p.id === id)!.mesh)).size).toBe(1)
    await page.keyboard.press('Shift+I')
    await expect.poll(async () => (await readViewport(page)).visibleParts).toBe(PARTS)
  })
})
