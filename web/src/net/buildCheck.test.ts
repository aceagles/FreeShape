import { afterEach, expect, it, vi } from 'vitest'
import { BuildCheck, buildOf, fetchServedBuild } from './buildCheck'

const page = (head: string) => new DOMParser().parseFromString(`<!doctype html><html><head>${head}</head><body><div id="root"></div></body></html>`, 'text/html')
const built = (js: string, css: string) =>
  `<link rel="manifest" href="/manifest.webmanifest"><script type="module" crossorigin src="/assets/index-${js}.js"></script><link rel="stylesheet" crossorigin href="/assets/index-${css}.css">`
const html = (head: string) => `<!doctype html><html><head>${head}</head><body></body></html>`

afterEach(() => vi.restoreAllMocks())

it('reads a build from the hashed files index.html names, whatever their order', () => {
  expect(buildOf(page(built('AAA', 'BBB')))).toBe('/assets/index-AAA.js /assets/index-BBB.css')
  const swapped = page('<link rel="stylesheet" href="/assets/index-BBB.css"><script type="module" src="/assets/index-AAA.js"></script>')
  expect(buildOf(swapped)).toBe(buildOf(page(built('AAA', 'BBB'))))
})

it('a changed script or a changed stylesheet is a different build', () => {
  const own = buildOf(page(built('AAA', 'BBB')))
  expect(buildOf(page(built('AAC', 'BBB')))).not.toBe(own)
  expect(buildOf(page(built('AAA', 'BBC')))).not.toBe(own)
})

it('has no build under the Vite dev server, in a test page, or for a page that is not the client', () => {
  expect(buildOf(page('<script type="module" src="/src/main.tsx"></script>'))).toBeNull()
  expect(buildOf(document)).toBeNull()
  expect(buildOf(page('<title>Sign in</title><script src="https://login.example/app.js"></script>'))).toBeNull()
})

it('fetches / without the cache and reads the served build from it', async () => {
  const fetcher = vi.fn(async () => new Response(html(built('NEW', 'BBB'))))
  expect(await fetchServedBuild(fetcher as unknown as typeof fetch)).toBe('/assets/index-BBB.css /assets/index-NEW.js')
  expect(fetcher).toHaveBeenCalledWith('/', { cache: 'no-store' })
})

it('cannot tell the served build when the server is down or answers an error', async () => {
  expect(await fetchServedBuild((async () => new Response('gone', { status: 502 })) as unknown as typeof fetch)).toBeNull()
  expect(
    await fetchServedBuild((async () => {
      throw new TypeError('Load failed')
    }) as unknown as typeof fetch),
  ).toBeNull()
})

it('is stale when the server serves another build, and not when it serves the same one', async () => {
  let served: string | null = 'A'
  const check = new BuildCheck('A', async () => served)
  const heard = vi.fn()
  check.subscribe(heard)
  await check.check()
  expect(check.getState().stale).toBe(false)
  expect(heard).not.toHaveBeenCalled()
  served = 'B'
  await check.check()
  expect(check.getState()).toEqual({ stale: true, dismissed: false })
  expect(heard).toHaveBeenCalledTimes(1)
  // the old build is served again (a rollback): nothing to reload for
  served = 'A'
  await check.check()
  expect(check.getState().stale).toBe(false)
})

it('a check that cannot tell, or that fails, changes nothing', async () => {
  let served: () => Promise<string | null> = async () => 'B'
  const check = new BuildCheck('A', () => served())
  await check.check()
  expect(check.getState().stale).toBe(true)
  served = async () => null
  await check.check()
  expect(check.getState().stale).toBe(true)
  served = async () => {
    throw new Error('down')
  }
  await check.check()
  expect(check.getState().stale).toBe(true)
})

it('does nothing with no build of its own: the server is never asked', async () => {
  const served = vi.fn(async () => 'B')
  const check = new BuildCheck(null, served)
  await check.check()
  expect(served).not.toHaveBeenCalled()
  expect(check.getState().stale).toBe(false)
})

it('Later hides the prompt until the next check that still finds another build', async () => {
  const check = new BuildCheck('A', async () => 'B')
  check.dismiss()
  expect(check.getState()).toEqual({ stale: false, dismissed: false })
  await check.check()
  check.dismiss()
  expect(check.getState()).toEqual({ stale: true, dismissed: true })
  await check.check()
  expect(check.getState()).toEqual({ stale: true, dismissed: false })
})

it('checks made while one is under way share it', async () => {
  const served = vi.fn(async () => 'B')
  const check = new BuildCheck('A', served)
  await Promise.all([check.check(), check.check()])
  expect(served).toHaveBeenCalledTimes(1)
  await check.check()
  expect(served).toHaveBeenCalledTimes(2)
})

it('follows the connection: not on the first hello, on every later one, and when the page comes back into view', async () => {
  const served = vi.fn(async () => 'B')
  const check = new BuildCheck('A', served)
  let hello = () => {}
  const off = vi.fn()
  const stop = check.follow({
    onHello: (l) => {
      hello = l
      return off
    },
  })
  hello()
  expect(served).toHaveBeenCalledTimes(0)
  hello()
  await check.check()
  expect(served).toHaveBeenCalledTimes(1)

  const visibility = vi.spyOn(document, 'visibilityState', 'get')
  visibility.mockReturnValue('hidden')
  document.dispatchEvent(new Event('visibilitychange'))
  expect(served).toHaveBeenCalledTimes(1)
  visibility.mockReturnValue('visible')
  document.dispatchEvent(new Event('visibilitychange'))
  await check.check()
  expect(served).toHaveBeenCalledTimes(2)

  stop()
  expect(off).toHaveBeenCalled()
  document.dispatchEvent(new Event('visibilitychange'))
  await check.check() // this one is the test's own
  expect(served).toHaveBeenCalledTimes(3)
})
