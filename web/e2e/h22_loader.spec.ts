import { expect, test } from '@playwright/test'
import { DEV_PERSON_HEADER, asPerson } from './hosted.ts'
import { makeRepeatedDocument, repeatedSpacing } from './repeated.ts'
import { cachingContext, checkFirstLoad, checkPicksLandOnTheirCopy, checkReload, checkSpacingByMeasure, openDocument, serverMeshLog, watchRequests } from './support/loader.ts'

// Large Assembly Loading, slice S2, hosted (card I2.8): the same checks as l2_loader.spec.ts, as a person of a hosted server.
test('a big Part Studio loads largest first, once per shape, and comes back from the cache', async ({ browser }) => {
  test.setTimeout(420_000)
  const email = 'alice-h22@example.test'
  const person = await asPerson(browser, email)
  const caching = await cachingContext({ [DEV_PERSON_HEADER]: email })
  try {
    const name = 'Repeated h22'
    const doc = await makeRepeatedDocument(person.request, name)
    const page = await caching.context.newPage()
    const watch = watchRequests(page)
    await openDocument(page, name)
    const parts = await checkFirstLoad(page, watch, doc)
    await checkPicksLandOnTheirCopy(page, parts)
    await checkSpacingByMeasure(page, parts, repeatedSpacing())
    const before = serverMeshLog().filter((l) => l.doc === doc).length
    expect(before).toBe(12)
    await checkReload(page, doc, before)
  } finally {
    await caching.close()
    await person.close()
  }
})
