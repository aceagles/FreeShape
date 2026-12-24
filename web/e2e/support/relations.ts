import { expect } from '@playwright/test'
import type { Page } from '@playwright/test'
import { openApp } from './app.ts'
import { readAssembly, settledAssembly } from './assembly.ts'
import { idOf } from './docs.ts'

/** The relation dialog's dialog (card I2.5): its title is the relation's name, "Gear 1". */
export const relationDialog = (page: Page) => page.getByRole('dialog', { name: /^(Linear|Gear|Rack and pinion|Screw) \d/ })
export const relationRows = (page: Page) => page.locator('[data-relation-row]')
export const mateRowsOf = (page: Page) => page.getByTestId('mate-list').locator('li.mate-row')

const CLIENT = 'client-p2-relations-setup'

async function ok(res: Awaited<ReturnType<Page['request']['post']>>, what: string): Promise<unknown> {
  if (!res.ok()) throw new Error(`${what} failed: ${res.status()} ${await res.text()}`)
  return res.json()
}

export interface Twin {
  doc: string
  tab: string
  /** The two revolute mates' ids, "Revolute 1" and "Revolute 2". */
  mates: [string, string]
}

/**
 * The hinge Document with a new Assembly tab of its three parts (I1 the Base plate, fixed, I2 the Arm, I3 the Pin) and two Revolute
 * mates made through the mate dialog's routes, as a client would: the Arm to the Base plate and the Pin to the Base plate, each between
 * the two instances' origin connectors, so both turn about the same world Z axis. The new tab is the one on screen, in the mode the page is in.
 */
export async function twoRevolutes(page: Page): Promise<Twin> {
  await openApp(page, { document: 'Hinge', model: false })
  await page.getByRole('button', { name: 'Add tab' }).click()
  await page.getByRole('menuitem', { name: /^(Create )?Assembly/ }).click()
  await expect(page.locator('.tab-button[aria-current="page"]')).toHaveAttribute('data-kind', 'assembly')
  await expect(page.getByTestId('instance-list')).toBeAttached()
  const doc = await idOf(page.request, 'Hinge')
  const tabs = ((await ok(await page.request.get(`/documents/${doc}/tabs`), 'list the tabs')) as { tabs: Array<{ id: string; kind: string }> }).tabs
  const tab = tabs.filter((t) => t.kind === 'assembly').map((t) => t.id).find((id) => id !== 'T2')!
  const edit = async (data: Record<string, unknown>, what: string) => ok(await page.request.post(`/documents/${doc}/tabs/${tab}/edit`, { data }), what)
  await edit({ op: 'insert', tab: 'T1' }, 'insert the parts')
  await expect(page.locator('[data-instance-row]')).toHaveCount(3)
  for (const instance of ['I1', 'I2', 'I3']) await edit({ op: 'add_origin_connector', instance }, `add a connector to ${instance}`)
  // the connectors' ids are the page's: open each instance's list of them
  await expect(page.locator('[data-instance-caret]')).toHaveCount(3)
  for (const caret of await page.locator('[data-instance-caret]').all()) await caret.click()
  const connector = async (instance: string): Promise<string> => (await page.locator(`[data-connector-of="${instance}"]`).first().getAttribute('data-connector'))!
  const base = await connector('I1')
  const made: string[] = []
  for (const instance of ['I2', 'I3']) {
    const headers = { 'X-Client-Id': CLIENT }
    const path = `/documents/${doc}/tabs/${tab}/mates/dialog`
    const opened = (await ok(await page.request.post(path, { data: { type: 'revolute' }, headers }), 'open a mate')) as { dialog: string }
    await ok(await page.request.post(`${path}/${opened.dialog}/update`, { data: { a: { instance: 'I1', connector: base }, b: { instance, connector: await connector(instance) } }, headers }), 'pick the connectors')
    const accepted = (await ok(await page.request.post(`${path}/${opened.dialog}/accept`, { data: {}, headers }), 'accept the mate')) as { mate: string }
    made.push(accepted.mate)
  }
  await expect(mateRowsOf(page)).toHaveCount(2)
  await page.locator('[data-tool="fit"]').first().click()
  await settledAssembly(page)
  return { doc, tab, mates: [made[0]!, made[1]!] }
}

/** The angle about world Z that an instance is placed at, in degrees, as drawn. */
export async function turnOf(page: Page, instance: string): Promise<number> {
  const T = (await readAssembly(page)).placements[instance]!
  return (Math.atan2(T[1]![0]!, T[0]![0]!) * 180) / Math.PI
}

/**
 * Turn an instance about the world Z axis through the origin by `deg` more degrees, as a drag of it does (move_begin, move_to with that
 * world motion, move_end), which the solver then holds to the mates. (A move_instance of the same pose does not: it solves from a
 * start with every origin on the axis and settles on another angle.)
 */
export async function turnBy(page: Page, twin: Twin, instance: string, deg: number): Promise<void> {
  const c = Math.cos((deg * Math.PI) / 180)
  const s = Math.sin((deg * Math.PI) / 180)
  const R = [[c, -s, 0, 0], [s, c, 0, 0], [0, 0, 1, 0], [0, 0, 0, 1]]
  const edit = async (data: Record<string, unknown>, what: string) => ok(await page.request.post(`/documents/${twin.doc}/tabs/${twin.tab}/edit`, { data }), what)
  await edit({ op: 'move_begin', instance }, 'begin the drag')
  await edit({ op: 'move_to', T: R }, 'turn the instance')
  await edit({ op: 'move_end' }, 'end the drag')
}
