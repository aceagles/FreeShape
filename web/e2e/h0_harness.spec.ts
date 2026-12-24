import { expect, test } from '@playwright/test'
import { asPerson } from './hosted.ts'

// The hosted harness's own spec: two people, two browser contexts, one server. Each context's requests name its person,
// so each sees its own /me. (I2.2 gave the server GET /me; I2.6 is only the harness.)
const ALICE = 'alice-h0@example.test'
const BOB = 'bob-h0@example.test'

test('two contexts each see their own /me', async ({ browser }) => {
  const alice = await asPerson(browser, ALICE)
  const bob = await asPerson(browser, BOB)
  try {
    const a = await (await alice.request.get('/me')).json()
    const b = await (await bob.request.get('/me')).json()
    expect(a.email).toBe(ALICE)
    expect(b.email).toBe(BOB)
    expect(a.id).not.toBe(b.id)

    // The header also rides on a page's own fetch, not just on the context's request helper.
    const page = await bob.newPage()
    await page.goto('/health')
    const seen = await page.evaluate(async () => (await (await fetch('/me')).json()).email)
    expect(seen).toBe(BOB)

    // Asking again as the first person still answers as that person.
    expect((await (await alice.request.get('/me')).json()).id).toBe(a.id)
  } finally {
    await alice.close()
    await bob.close()
  }
})
