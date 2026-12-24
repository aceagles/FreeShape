import { expect, test } from '@playwright/test'
import type { Page } from '@playwright/test'
import { closeAll } from './support/docs.ts'
import { desktopMode } from './support/mode.ts'
import { mateRowsOf, relationDialog, relationRows, turnBy, turnOf, twoRevolutes } from './support/relations.ts'

// Slice P2, card I2.5: the relation dialog and the relations in the Mates list. A new Assembly tab of the hinge's three parts gets two Revolute
// mates (Base plate to Arm, Base plate to Pin) through the mate dialog's routes. A Gear relation of ratio 2 is added from the toolbar, its mates
// picked from the Mates list and the dialog's choices and its ratio typed. Driving the Arm by 10 degrees (a move the solver holds to the mates)
// turns the Pin by 20; a suppressed relation lets go of the Pin; a deleted one is gone. Every check polls the page: the server answers each
// edit, the client then redraws.
test.afterEach(async ({ page }) => closeAll(page.request))

const field = (page: Page, name: string) => relationDialog(page).getByRole('group', { name, exact: true })

test.describe('Desktop mode', () => {
  test.use({ ...desktopMode, viewport: { width: 1920, height: 1080 } })

  test('a Gear of ratio 2 between two Revolute mates: add it, drive A by 10 and B follows by 20, suppress it, delete it', async ({ page }) => {
    const twin = await twoRevolutes(page)
    await expect(relationRows(page)).toHaveCount(0)
    const arm0 = await turnOf(page, 'I2')
    const pin0 = await turnOf(page, 'I3')

    await page.locator('.desktop-toolbar [data-tool="r_gear"]').click()
    await expect(relationDialog(page)).toBeVisible()
    await expect(relationDialog(page).getByRole('radio', { name: 'Gear' })).toHaveAttribute('aria-checked', 'true')
    await expect(relationDialog(page).getByTestId('relation-help')).toContainText('Gear')
    await expect(field(page, 'First mate')).toHaveAttribute('data-active', '')
    // nothing is stored before Accept, and a side still empty is refused with the dialog open
    await relationDialog(page).getByRole('button', { name: 'Accept', exact: true }).click()
    await expect(relationDialog(page).getByTestId('dialog-problem')).toContainText('Pick a mate for each side first')
    // the First field takes a mate of the list, the Second one of the dialog's choices
    await mateRowsOf(page).nth(0).click()
    await expect(field(page, 'First mate').getByTestId('sel-chip')).toContainText('Revolute 1')
    await expect(field(page, 'Second mate')).toHaveAttribute('data-active', '')
    await relationDialog(page).locator(`[data-offered-mate="${twin.mates[1]}"]`).click()
    await expect(field(page, 'Second mate').getByTestId('sel-chip')).toContainText('Revolute 2')
    const ratio = relationDialog(page).getByRole('textbox', { name: 'Ratio' })
    await ratio.fill('2')
    await ratio.press('Tab')
    await expect(ratio).toHaveValue(/^2/)
    await expect(relationDialog(page).getByTestId('relation-error')).toHaveCount(0)
    await expect(relationRows(page)).toHaveCount(0)

    await relationDialog(page).getByRole('button', { name: 'Accept', exact: true }).click()
    await expect(relationDialog(page)).toHaveCount(0)
    await expect(relationRows(page)).toHaveCount(1)
    await expect(relationRows(page).first()).toContainText('Gear 1')
    // the relation is listed under its first mate
    await expect(page.getByTestId('mate-list').locator('li').nth(1)).toHaveAttribute('data-relation-row', /./)
    // adding a relation moves nothing
    expect(Math.abs((await turnOf(page, 'I2')) - arm0)).toBeLessThan(0.01)
    expect(Math.abs((await turnOf(page, 'I3')) - pin0)).toBeLessThan(0.01)

    // drive the Arm (mate A) by 10 degrees: the Pin (mate B) turns by 20
    await turnBy(page, twin, 'I2', 10)
    await expect.poll(async () => Math.round(((await turnOf(page, 'I2')) - arm0) * 10) / 10).toBe(10)
    await expect.poll(async () => Math.round(((await turnOf(page, 'I3')) - pin0) * 10) / 10).toBe(20)
    // mate B's Mate value says so in its own dialog
    await mateRowsOf(page).nth(1).dblclick()
    const values = page.getByTestId('mate-values')
    await expect(values).toBeVisible()
    await expect.poll(async () => Number.parseFloat((await values.locator('.mate-value-number').first().textContent()) ?? '0')).toBeCloseTo(20, 0)
    await page.keyboard.press('Escape')
    await expect(values).toHaveCount(0)

    // rename it from the list's menu
    await relationRows(page).first().click({ button: 'right' })
    await page.getByRole('menuitem', { name: 'Rename…' }).click()
    const rename = page.getByRole('dialog', { name: 'Rename relation' })
    await rename.getByRole('textbox', { name: 'Name' }).fill('Gear 7')
    await rename.getByRole('button', { name: 'Rename' }).click()
    await expect(relationRows(page).first()).toContainText('Gear 7')
    // a double click edits it: the dialog has both mates and the ratio; Esc keeps the relation
    await relationRows(page).first().dblclick()
    await expect(relationDialog(page)).toBeVisible()
    await expect(field(page, 'First mate').getByTestId('sel-chip')).toContainText('Revolute 1')
    await expect(field(page, 'Second mate').getByTestId('sel-chip')).toContainText('Revolute 2')
    await expect(relationDialog(page).getByRole('textbox', { name: 'Ratio' })).toHaveValue(/^2/)
    await page.keyboard.press('Escape')
    await expect(relationDialog(page)).toHaveCount(0)
    await expect(relationRows(page)).toHaveCount(1)

    // suppressed: the Pin stays where it is when the Arm moves again
    await relationRows(page).first().click({ button: 'right' })
    await page.getByRole('menuitem', { name: 'Suppress', exact: true }).click()
    await expect(relationRows(page).first()).toHaveAttribute('data-state', 'suppressed')
    const pin = await turnOf(page, 'I3')
    await turnBy(page, twin, 'I2', 10)
    await expect.poll(async () => Math.round(((await turnOf(page, 'I2')) - arm0) * 10) / 10).toBe(20)
    expect(Math.abs((await turnOf(page, 'I3')) - pin)).toBeLessThan(0.01)

    // deleted: the row is gone
    await relationRows(page).first().click({ button: 'right' })
    await page.getByRole('menuitem', { name: 'Delete', exact: true }).click()
    await expect(relationRows(page)).toHaveCount(0)
  })

  test('Document > Add relation (Assembly) lists the four types and opens the dialog on the one chosen', async ({ page }) => {
    await twoRevolutes(page)
    await page.locator('[data-region="top-bar"]').getByRole('button', { name: 'Document', exact: true }).click()
    await page.getByRole('menuitem', { name: 'Add relation (Assembly)' }).click()
    for (const name of ['Linear relation', 'Gear relation', 'Rack pinion relation', 'Screw relation']) await expect(page.getByRole('menuitem', { name })).toBeEnabled()
    await page.getByRole('menuitem', { name: 'Screw relation' }).click()
    await expect(relationDialog(page)).toBeVisible()
    await expect(relationDialog(page).getByRole('radio', { name: 'Screw' })).toHaveAttribute('aria-checked', 'true')
    await page.keyboard.press('Escape')
    await expect(relationDialog(page)).toHaveCount(0)
  })
})

test.describe('Tablet mode', () => {
  test('the strip\'s Relation group opens the dialog over the column; its choices fill both fields and Accept lists the relation', async ({ page }) => {
    const twin = await twoRevolutes(page)
    await page.locator('[data-group="relation"]').click({ position: { x: 20, y: 20 } })
    await page.getByRole('menuitem', { name: /Gear/ }).click()
    await expect(relationDialog(page)).toBeVisible()
    await expect(field(page, 'First mate')).toHaveAttribute('data-active', '')
    await relationDialog(page).locator(`[data-offered-mate="${twin.mates[0]}"]`).click()
    await expect(field(page, 'Second mate')).toHaveAttribute('data-active', '')
    await relationDialog(page).locator(`[data-offered-mate="${twin.mates[1]}"]`).click()
    await expect(field(page, 'Second mate').getByTestId('sel-chip')).toContainText('Revolute 2')
    // the ratio is set on the pad
    await relationDialog(page).getByRole('button', { name: /^Ratio/ }).click()
    const pad = page.getByTestId('pad')
    await expect(pad).toBeVisible()
    for (const key of ['3', 'Enter']) await pad.getByRole('button', { name: key, exact: true }).click()
    await expect(pad).toHaveCount(0)
    await expect(relationDialog(page).getByRole('button', { name: /^Ratio, 3/ })).toBeVisible()
    await expect(relationDialog(page).getByTestId('relation-error')).toHaveCount(0)
    await relationDialog(page).getByRole('button', { name: 'Accept', exact: true }).click()
    await expect(relationDialog(page)).toHaveCount(0)
    await expect(relationRows(page)).toHaveCount(1)
  })
})
