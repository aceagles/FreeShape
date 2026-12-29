import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import { Shell } from '../shell/Shell'
import { fixture } from '../test/fixtures'
import { makeStore, stubFetch, tab } from '../test/fakes'
import { displayReply } from '../test/displayServer'
import type { Call } from '../test/fakes'

afterEach(() => {
  cleanup()
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
})

const hello = {
  type: 'hello',
  client: 'abcdefgh',
  document: { id: 'd', name: 'Bracket' },
  tabs: [tab('T1', 'studio', 'Part Studio 1')],
  read_only: false,
  holder: null,
}

const job = (extra: object = {}) => ({
  id: 'j1', document: 'd', tab: 'T1', person: 'local', name: 'cabinet.step', blob: 'a'.repeat(64),
  state: 'queued', stage: '', done: 0, total: 0, reason: '', created: 1, ...extra,
})

async function open(listed: object[] = [], hold?: Promise<void>) {
  const { bytes } = fixture('bracket')
  const calls = stubFetch((c) => {
    if (c.url.endsWith('/import-jobs') && c.method === 'GET') return { json: { jobs: listed } }
    if (c.url.includes('/import-jobs/')) return { json: {} }
    return displayReply(c, bytes)
  })
  if (hold) {
    // the list reply waits for `hold`; every other request is answered at once
    const answered = globalThis.fetch
    vi.stubGlobal('fetch', async (url: string, init?: RequestInit) => {
      const reply = await answered(url, init)
      if (url.endsWith('/import-jobs') && (init?.method ?? 'GET') === 'GET') await hold
      return reply
    })
  }
  const { store, sock } = makeStore()
  store.watch('d')
  render(<Shell store={store} documentId="d" onLeave={() => {}} />)
  sock.say(hello)
  await screen.findByRole('list', { name: 'Features' })
  const say = (j: object) => act(() => sock.say({ type: 'import_job', document: 'd', job: j }))
  return { calls, say }
}

it('shows queued, then progress, then no row once the job is done', async () => {
  const { say } = await open()
  await say(job())
  expect(await screen.findByText('Queued')).toBeTruthy()
  await say(job({ state: 'running', stage: 'shapes', done: 5, total: 10 }))
  expect(await screen.findByText('Building shapes 5 of 10')).toBeTruthy()
  await say(job({ state: 'done', stage: 'done', done: 10, total: 10 }))
  await waitFor(() => expect(screen.queryByTestId('import-job')).toBeNull())
})

it('says how many imports are ahead, and words each stage', async () => {
  const { say } = await open([job({ id: 'a', state: 'running', stage: 'reading', created: 1 })])
  await say(job({ id: 'b', name: 'second.step', created: 2 }))
  expect(await screen.findByText('Queued behind 1 import')).toBeTruthy()
  expect(screen.getByText('Reading the file')).toBeTruthy()
  await say(job({ id: 'a', state: 'running', stage: 'shapes', done: 412, total: 1223, created: 1 }))
  expect(await screen.findByText('Building shapes 412 of 1,223')).toBeTruthy()
  await say(job({ id: 'a', state: 'running', stage: 'meshes', done: 3, total: 9, created: 1 }))
  expect(await screen.findByText('Making meshes 3 of 9')).toBeTruthy()
  await say(job({ id: 'a', state: 'running', stage: 'storing', done: 40, total: 483, created: 1 }))
  expect(await screen.findByText('Storing the results 40 of 483')).toBeTruthy()
})

it('shows a failed job with its reason; Retry posts retry and Remove hides the row and posts cancel', async () => {
  const { say, calls } = await open()
  await say(job({ state: 'failed', reason: 'the file is not a STEP file' }))
  expect(await screen.findByText('the file is not a STEP file')).toBeTruthy()
  fireEvent.click(screen.getByRole('button', { name: 'Retry' }))
  await waitFor(() => expect(calls.some((c: Call) => c.method === 'POST' && c.url.endsWith('/tabs/T1/import-jobs/j1/retry'))).toBe(true))
  await say(job({ state: 'failed', reason: 'the file is not a STEP file' }))
  fireEvent.click(await screen.findByRole('button', { name: 'Remove' }))
  await waitFor(() => expect(calls.some((c: Call) => c.method === 'POST' && c.url.endsWith('/tabs/T1/import-jobs/j1/cancel'))).toBe(true))
  expect(screen.queryByTestId('import-job')).toBeNull()
})

it('shows a job that was already running when the client connected, from the list route', async () => {
  await open([job({ state: 'running', stage: 'shapes', done: 2, total: 8 })])
  expect(await screen.findByText('Building shapes 2 of 8')).toBeTruthy()
  expect(screen.getByRole('button', { name: 'Cancel' })).toBeTruthy()
})

it('shows no row for a job of another tab', async () => {
  const { say } = await open()
  await say(job({ tab: 'T9' }))
  expect(screen.queryByTestId('import-job')).toBeNull()
})

it('keeps a job announced while the list loads when the list, which the server read before the job, arrives after it', async () => {
  let release = () => {}
  const hold = new Promise<void>((r) => { release = r })
  const { say } = await open([], hold)
  await say(job())
  expect(await screen.findByText('Queued')).toBeTruthy()
  await act(async () => { release(); await hold; await new Promise((r) => setTimeout(r, 20)) })
  expect(screen.getByText('Queued')).toBeTruthy()
})

it('remembers an event that came before anything listened, until the next hello', () => {
  const { store, sock } = makeStore()
  store.watch('d')
  sock.say(hello)
  sock.say({ type: 'import_job', document: 'd', job: job() })
  expect(store.recentImportJobs().map((j) => j.id)).toEqual(['j1'])
  sock.say(hello)
  expect(store.recentImportJobs()).toEqual([])
})

it('lets a finished event win over a stale list that still shows the job running', async () => {
  let release = () => {}
  const hold = new Promise<void>((r) => { release = r })
  const { say } = await open([job({ state: 'running', stage: 'shapes', done: 1, total: 10 })], hold)
  await say(job({ state: 'done', stage: 'done', done: 10, total: 10 }))
  await act(async () => { release(); await hold; await new Promise((r) => setTimeout(r, 20)) })
  expect(screen.queryByTestId('import-job')).toBeNull()
})
