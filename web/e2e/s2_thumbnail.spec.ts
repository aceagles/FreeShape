import { expect, test } from '@playwright/test'
import { openApp } from './support/app.ts'
import { closeAll, idOf } from './support/docs.ts'

// Slice S2, FS-78: the card of a Document on the home screen shows a picture of its model. The picture is taken from
// the 3D view when a Document with nothing unsaved is left (or saved), sent to the server and listed by GET /documents.

test('a Document that was opened and left shows a picture of its model on its card', async ({ page }) => {
  try {
    await closeAll(page.request)
    const id = await idOf(page.request, 'Bracket')
    const stampOf = async (): Promise<number | null> => {
      const list = (await (await page.request.get('/documents')).json()) as { documents: Array<{ id: string; thumbnail?: number | null }> }
      return list.documents.find((d) => d.id === id)?.thumbnail ?? null
    }
    const before = await stampOf()

    await openApp(page) // Bracket, with its model drawn
    // The server tells the socket the Document closed before its reply to the close arrives, and on a slow runner the
    // picture was still on its way then: the socket's message sent the screen home early, listing the card without it.
    // Make that order happen every time: the picture reaches the server 1 s late (under PICTURE_WAIT_MS in Shell.tsx),
    // the close's reply 0.5 s late. Leaving must send the picture before it closes, and go home only after the close.
    await page.route('**/documents/*/thumbnail', async (route) => {
      if (route.request().method() === 'POST') await new Promise((r) => setTimeout(r, 1000))
      await route.continue()
    })
    await page.route('**/documents/*/close', async (route) => {
      const reply = await route.fetch()
      await new Promise((r) => setTimeout(r, 500))
      await route.fulfill({ response: reply })
    })
    await page.getByRole('button', { name: 'Back to Documents' }).click()
    await expect(page.getByTestId('home')).toBeVisible()

    const after = await stampOf()
    expect(after).not.toBeNull()
    expect(after).not.toBe(before) // this visit's picture, not one an earlier spec left

    const card = page.locator('.doc-row', { has: page.locator('.doc-name', { hasText: /^Bracket$/ }) })
    const img = card.locator('img.doc-picture')
    // Home lists the Documents once, when it opens: no reload (one would resume the Document if it were still open)
    await expect(img).toBeVisible()
    await expect(img).toHaveAttribute('src', `/documents/${id}/thumbnail?v=${after}`)
    // a real picture of the view: its size, and more colours than an empty or cleared canvas has
    const seen = await img.evaluate(async (el: HTMLImageElement) => {
      await el.decode()
      const c = document.createElement('canvas')
      c.width = el.naturalWidth
      c.height = el.naturalHeight
      const g = c.getContext('2d')!
      g.drawImage(el, 0, 0)
      const d = g.getImageData(0, 0, c.width, c.height).data
      const colours = new Set<number>()
      for (let i = 0; i < d.length; i += 4) colours.add((d[i]! << 16) | (d[i + 1]! << 8) | d[i + 2]!)
      return { width: el.naturalWidth, height: el.naturalHeight, colours: colours.size }
    })
    expect([seen.width, seen.height]).toEqual([288, 216])
    expect(seen.colours).toBeGreaterThan(16)
  } finally {
    await closeAll(page.request)
  }
})
