import { readdirSync, readFileSync } from 'node:fs'
import { join, resolve } from 'node:path'
import { expect, it } from 'vitest'

// Card I2.7: the browser loads a tab from GET .../display and .../meshes/<key>. The server's full-outputs route stays for the
// desktop and other consumers, but no code in web/src asks for it. Any mention counts, a comment included (the wire module
// that decodes a full payload is wire/tabOutputs.ts for that reason).

const ROUTE = '/outputs'
const root = resolve(process.cwd(), 'src')

function sources(dir: string): string[] {
  return readdirSync(dir, { withFileTypes: true }).flatMap((e) => {
    const path = join(dir, e.name)
    if (e.isDirectory()) return sources(path)
    return /\.(ts|tsx)$/.test(e.name) && !/\.test\.(ts|tsx)$/.test(e.name) ? [path] : []
  })
}

it('no file under web/src other than a test names the /outputs route', () => {
  const files = sources(root)
  expect(files.length).toBeGreaterThan(50)
  const named = files.filter((f) => readFileSync(f, 'utf8').includes(ROUTE)).map((f) => f.slice(root.length + 1))
  expect(named).toEqual([])
})
