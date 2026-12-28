import { expect, test } from '@playwright/test'
import { makeRepeatedDocument, repeatedSpacing } from './repeated.ts'
import { cachingContext, checkFirstLoad, checkPicksLandOnTheirCopy, checkReload, checkSpacingByMeasure, openDocument, serverMeshLog, watchRequests } from './support/loader.ts'

// Large Assembly Loading, slice S2, folder mode (card I2.8): a Part Studio of 240 parts (12 shapes, 20 copies each) opens
// with its largest shapes first, downloads each shape once, draws without any exact geometry reaching the browser, comes
// back from the browser's cache on a reload, and a pick or a measure lands on the right copy. hosted: h22_loader.spec.ts.
test('a big Part Studio loads largest first, once per shape, and comes back from the cache', async ({ request }) => {
  test.setTimeout(420_000)
  const name = 'Repeated l2'
  const doc = await makeRepeatedDocument(request, name)
  const browser = await cachingContext()
  try {
    const page = await browser.context.newPage()
    const watch = watchRequests(page)
    await openDocument(page, name)
    const parts = await checkFirstLoad(page, watch, doc)
    await checkPicksLandOnTheirCopy(page, parts)
    await checkSpacingByMeasure(page, parts, repeatedSpacing())
    const before = serverMeshLog().filter((l) => l.doc === doc).length
    expect(before).toBe(12)
    await checkReload(page, doc, before)
  } finally {
    await browser.close()
  }
})
