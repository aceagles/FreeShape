import type { Browser, BrowserContext } from '@playwright/test'

/** The header a hosted server in dev identity mode reads the person from (freeshape/hosted/identity.py, DEV_HEADER). */
export const DEV_PERSON_HEADER = 'X-Dev-Person'

/**
 * A browser context for one person of a hosted server (`serve --hosted` in dev identity mode, which scripts/web/e2e-hosted.sh
 * starts): every request it makes, from its pages and from `context.request`, carries X-Dev-Person: <email>. Make one per
 * person, so two people use the same server side by side. A context made with `browser.newContext()` takes none of the
 * project's options, so the WebKit viewport and touch of the hosted config are set here again: 1024 x 768 with touch.
 * The caller closes the context.
 */
export async function asPerson(browser: Browser, email: string): Promise<BrowserContext> {
  return browser.newContext({
    viewport: { width: 1024, height: 768 },
    hasTouch: true,
    extraHTTPHeaders: { [DEV_PERSON_HEADER]: email },
  })
}
