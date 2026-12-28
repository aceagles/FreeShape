import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { act, cleanup, render, screen } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import { ConnectionStore, type SocketLike } from '../net/connection'
import { displayManifest, meshReply } from '../test/displayServer'
import { fixture } from '../test/fixtures'
import { Shell } from './Shell'

// FS-78: a tab whose outputs do not load says so. The fetch's failure used to be dropped (`.then(ok, () => {})`), so a
// payload the decoder could not read left a blank view and "Loading the features" for ever, with nothing in the console.

class Sock implements SocketLike {
  readyState = 1
  onopen: SocketLike['onopen'] = null
  onmessage: SocketLike['onmessage'] = null
  onclose: SocketLike['onclose'] = null
  onerror: SocketLike['onerror'] = null
  send() {}
  close() {}
}

const tab = (id: string, kind: string, name: string) => ({ id, kind, name, state: 'ok', error: null, dirty: false, revision: 1 })
const hello = { type: 'hello', client: 'c', document: { id: 'd', name: 'Bracket' }, tabs: [tab('T1', 'studio', 'Part Studio 1'), tab('T2', 'assembly', 'Assembly 1')] }

/** A well-formed payload whose root is a tag no decoder knows: what a server newer than the page could send. */
function unreadable(): ArrayBuffer {
  const text = new TextEncoder().encode(JSON.stringify({ version: 1, buffers_size: 0, root: { $: 'bogus' } }))
  const out = new Uint8Array(Math.ceil((8 + text.length) / 8) * 8).fill(0x20)
  out.set([0x46, 0x53, 0x57, 0x31])
  new DataView(out.buffer).setUint32(4, out.length - 8, true)
  out.set(text, 8)
  return out.buffer
}
const hinge = (): ArrayBuffer => {
  const b = readFileSync(resolve(process.cwd(), 'fixtures', 'hinge.assembly.fsw'))
  return b.buffer.slice(b.byteOffset, b.byteOffset + b.byteLength) as ArrayBuffer
}
const refusal = (status: number, error: string) => () => new Response(JSON.stringify({ error }), { status, headers: { 'content-type': 'application/json' } })

/** The shell on a Document whose GET .../tabs/<tab>/display is answered by `answer.outputs` (changeable between asks). */
async function setup(first: (tab: string) => Response) {
  const answer = { outputs: first, asked: [] as string[] }
  vi.stubGlobal('fetch', async (url: string) => {
    const m = /\/tabs\/([^/]+)\/display$/.exec(String(url))
    if (m === null) {
      const mesh = meshReply({ method: 'GET', url: String(url), body: undefined, headers: {} })
      return mesh?.bytes ? new Response(mesh.bytes) : new Response('', { status: 404 })
    }
    answer.asked.push(m[1]!)
    const r = await answer.outputs(m[1]!)
    return r.ok ? new Response(displayManifest(await r.arrayBuffer())) : r
  })
  const sock = new Sock()
  const store = new ConnectionStore({ clientId: 'abcdefgh', url: 'ws://t/ws', createSocket: () => sock, visible: () => true, pingMs: 3_600_000, backoff: () => 3_600_000 })
  store.start()
  render(<Shell store={store} documentId="d" onLeave={() => {}} />)
  /** Let the fetch, the decoding and the state they set finish. */
  const settle = () => act(async () => { for (let i = 0; i < 20; i++) await Promise.resolve() })
  const say = async (m: object) => {
    act(() => sock.onmessage?.({ data: JSON.stringify(m) }))
    await settle()
  }
  await say(hello)
  return { answer, say, settle }
}

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
})

const banner = () => screen.queryByTestId('load-error-banner')
const panel = () => screen.getByTestId('panel-body').textContent ?? ''

it('says in a banner and in the panel that a Part Studio could not be read, and Try again loads it', async () => {
  const { answer, settle } = await setup(() => new Response(unreadable()))
  expect(banner()?.getAttribute('role')).toBe('alert')
  expect(banner()?.textContent).toContain('This Part Studio could not be loaded.')
  expect(banner()?.textContent).toContain('unknown tag bogus')
  expect(panel()).toContain('The features could not be loaded.')
  expect(panel()).not.toContain('Loading the features')

  answer.outputs = () => new Response(fixture('bracket').bytes)
  const asked = answer.asked.length
  act(() => screen.getByRole('button', { name: 'Try again' }).click())
  await settle()
  expect(answer.asked.length).toBe(asked + 1)
  expect(banner()).toBeNull()
  expect(panel()).toContain('Extrude 1')
})

it('shows no banner while the outputs load, nor once they have', async () => {
  let give!: (r: Response) => void
  const { settle } = await setup(() => new Promise<Response>((r) => (give = r)) as unknown as Response)
  expect(banner()).toBeNull()
  expect(panel()).toContain('Loading the features')
  give(new Response(fixture('bracket').bytes))
  await settle()
  expect(banner()).toBeNull()
  expect(panel()).toContain('Extrude 1')
})

it('keeps the model on screen and says it may be out of date when a later revision does not load', async () => {
  const { answer, say } = await setup(() => new Response(fixture('bracket').bytes))
  expect(banner()).toBeNull()
  answer.outputs = refusal(500, 'The engine stopped.')
  await say({ type: 'changed', client: 'other', rebuilt: ['T1'], revisions: { T1: 2 } })
  expect(banner()?.textContent).toContain('The latest change to this Part Studio could not be loaded, so the view may be out of date.')
  expect(banner()?.textContent).toContain('The engine stopped.')
  expect(panel()).toContain('Extrude 1')
  // the next revision that loads takes the banner away
  answer.outputs = () => new Response(fixture('bracket').bytes)
  await say({ type: 'changed', client: 'other', rebuilt: ['T1'], revisions: { T1: 3 } })
  expect(banner()).toBeNull()
})

it('says the same for an Assembly, and nothing about one tab on another', async () => {
  const { answer, settle } = await setup((t) => (t === 'T2' ? refusal(503, 'The server is busy.')() : new Response(fixture('bracket').bytes)))
  expect(banner()).toBeNull()
  act(() => screen.getByRole('button', { name: 'Assembly 1' }).click())
  await settle()
  expect(banner()?.textContent).toContain('This Assembly could not be loaded. The server is busy.')
  expect(screen.getByTestId('assembly-panel').textContent).toContain('The Assembly could not be loaded.')
  expect(screen.getByTestId('assembly-panel').textContent).not.toContain('Loading the Assembly')

  act(() => screen.getByRole('button', { name: 'Part Studio 1' }).click())
  await settle()
  expect(banner()).toBeNull()

  answer.outputs = () => new Response(hinge())
  act(() => screen.getByRole('button', { name: 'Assembly 1' }).click())
  await settle()
  expect(banner()).toBeNull()
  expect(screen.getByTestId('assembly-panel').textContent).not.toContain('could not be loaded')
})
