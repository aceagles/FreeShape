// @vitest-environment jsdom
import { act, cleanup, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { FeatureList } from '../features/FeatureList'
import { SketchStore } from '../sketch/store'
import { makeStore, tab } from '../test/fakes'
import { ClaimNotices, ClaimPrompts, WatchView } from './ClaimViews'
import { ClaimsStore } from './ClaimsStore'
import type { ClaimsDeps } from './ClaimsStore'
import { lostText, restoredText, takeEnabled } from './claims'

afterEach(() => {
  cleanup()
  vi.useRealTimers()
})

const hello = { type: 'hello', client: 'abcdefgh', document: { id: 'doc-1', name: 'D' }, tabs: [tab('T1', 'studio', 'Part Studio 1')], read_only: false, holder: null }
const SAM = { person: '9', name: 'Sam Brown' }
const where = { document: 'doc-1', workspace: 'w', tab: 'T1', feature: 'sk1' }
const claimed = { type: 'claimed', ...where, holder: SAM, since: '2026-12-27T10:00:00Z' }
const names = (_tab: string, feature: string) => (feature === 'sk1' ? 'Sketch 1' : feature)

const solved = (points: Record<string, [number, number]>) => ({
  sketch: { points, entities: { e1: { type: 'line', p1: 'p1', p2: 'p2' } }, constraints: [] },
  status: { ok: true, dof: 0, entities: {}, points: {}, constraints: {} },
})

function setup(deps: Partial<ClaimsDeps> = {}) {
  const r = makeStore()
  r.store.watch('doc-1')
  r.sock.say(hello)
  const claims = new ClaimsStore(r.store, { document: () => 'doc-1', ...deps })
  r.sock.sent.length = 0
  return { ...r, claims }
}

const buttons = () => ({
  request: screen.getByRole('button', { name: 'Request' }) as HTMLButtonElement,
  take: screen.getByRole('button', { name: 'Take over' }) as HTMLButtonElement,
})

describe('a claimed message', () => {
  it('opens the watch view, and watch.sketch messages update its geometry', () => {
    const { store, sock, claims } = setup()
    const sketch = new SketchStore(store)
    render(<WatchView store={claims} nameOf={names} />)
    expect(screen.queryByTestId('watch-view')).toBeNull()

    sketch.open({ document: 'doc-1', tab: 'T1', feature: 'sk1' })
    expect(sketch.getState().opening).toBe(true)
    sock.say({ ...claimed, id: 3, for: 'sketch.open' })
    expect(sketch.getState().opening).toBe(false)
    expect(sketch.getState().error).toBeNull()
    expect(screen.getByRole('region', { name: 'Sam Brown is editing Sketch 1' })).toBeTruthy()

    sock.say({ type: 'watch.sketch', of: 'sketch.changed', ...where, ...solved({ p1: [0, 0], p2: [10, 0] }) })
    const line = () => screen.getByTestId('watch-drawing').querySelector('path[data-entity="e1"]')!.getAttribute('d')
    expect(line()).toBe('M0 0L10 0')

    sock.say({ type: 'watch.sketch', of: 'sketch.drag.moved', ...where, points: { p2: [10, 5] }, radii: {} })
    expect(line()).toBe('M0 0L10 5')
    sketch.detach()
  })

  it('also opens from the 409 of a dialog, and shows a preview that does not build', () => {
    const { sock, claims } = setup()
    render(<WatchView store={claims} nameOf={names} />)
    act(() => claims.noteClaimed({ type: 'claimed', ...where, feature: 'ex1', holder: SAM, since: '', error: 'held' }))
    expect(screen.getByRole('region', { name: 'Sam Brown is editing ex1' })).toBeTruthy()
    sock.say({ type: 'watch.preview', ...where, feature: 'ex1', dialog: null, preview: 2, revision: 4, ok: false, error: 'depth is zero' })
    expect(screen.getByTestId('watch-preview').textContent).toContain('depth is zero')
  })

  it('goes away on Close, and tells the server', () => {
    const { sock, claims } = setup()
    render(<WatchView store={claims} nameOf={names} />)
    sock.say(claimed)
    fireEvent.click(screen.getByRole('button', { name: 'Close this view' }))
    expect(screen.queryByTestId('watch-view')).toBeNull()
    expect(sock.sent).toContainEqual({ type: 'unwatch', document: 'doc-1', tab: 'T1', feature: 'sk1' })
  })
})

describe('Request and Take over', () => {
  beforeEach(() => vi.useFakeTimers())

  it('keeps Take over disabled until the request is refused or 20 s pass', () => {
    const { sock, claims } = setup()
    render(<WatchView store={claims} nameOf={names} />)
    sock.say(claimed)
    expect(buttons().take.disabled).toBe(true) // nothing asked yet

    fireEvent.click(buttons().request)
    expect(sock.sent).toContainEqual({ type: 'claim.request', document: 'doc-1', tab: 'T1', feature: 'sk1' })
    sock.say({ ...claimed, type: 'claim.asked', take_after: 20 })
    expect(buttons().take.disabled).toBe(true)
    act(() => void vi.advanceTimersByTime(19_999))
    expect(buttons().take.disabled).toBe(true)
    act(() => void vi.advanceTimersByTime(1))
    expect(buttons().take.disabled).toBe(false)

    fireEvent.click(buttons().take)
    expect(sock.sent).toContainEqual({ type: 'claim.take', document: 'doc-1', tab: 'T1', feature: 'sk1' })
  })

  it('opens Take over at once when the holder refuses', () => {
    const { sock, claims } = setup()
    render(<WatchView store={claims} nameOf={names} />)
    sock.say(claimed)
    fireEvent.click(buttons().request)
    sock.say({ ...claimed, type: 'claim.asked', take_after: 20 })
    expect(buttons().take.disabled).toBe(true)
    sock.say({ type: 'claim.refused', ...where })
    expect(buttons().take.disabled).toBe(false)
    expect(screen.getByTestId('watch-note').textContent).toContain('Sam Brown')
  })

  it('does not take before the wait even when asked to', () => {
    const { sock, claims } = setup()
    sock.say(claimed)
    claims.request()
    sock.say({ ...claimed, type: 'claim.asked', take_after: 20 })
    sock.sent.length = 0
    claims.take()
    expect(sock.sent).toEqual([])
    expect(takeEnabled({ refused: false, asked: 0, takeAfterMs: 20_000 }, 19_999)).toBe(false)
  })

  it('hands the feature to the caller when it is granted, and closes the view', () => {
    const onGranted = vi.fn()
    const { sock, claims } = setup({ onGranted })
    render(<WatchView store={claims} nameOf={names} />)
    sock.say(claimed)
    sock.say({ ...claimed, type: 'claim.granted', holder: { person: '7', name: 'Ann' }, how: 'granted' })
    expect(screen.queryByTestId('watch-view')).toBeNull()
    expect(onGranted).toHaveBeenCalledWith(expect.objectContaining({ tab: 'T1', feature: 'sk1' }), 'granted')
  })
})

describe('a request for a feature this client holds', () => {
  it('shows Give and Keep, which send claim.answer with the right value', () => {
    const { sock, claims } = setup()
    render(<ClaimPrompts store={claims} nameOf={names} />)
    sock.say({ type: 'claim.requested', ...where, by: SAM, since: '2026-12-27T10:01:00Z', take_after: 20 })
    expect(screen.getByTestId('claim-prompt').textContent).toContain('Sam Brown would like to edit Sketch 1.')

    fireEvent.click(screen.getByRole('button', { name: 'Give' }))
    expect(sock.sent).toContainEqual({ type: 'claim.answer', document: 'doc-1', tab: 'T1', feature: 'sk1', grant: true })
    expect(screen.queryByTestId('claim-prompt')).toBeNull()

    sock.say({ type: 'claim.requested', ...where, by: SAM, since: '', take_after: 20 })
    fireEvent.click(screen.getByRole('button', { name: 'Keep' }))
    expect(sock.sent.filter((m) => m.type === 'claim.answer').pop()).toEqual({ type: 'claim.answer', document: 'doc-1', tab: 'T1', feature: 'sk1', grant: false })
    expect(screen.queryByTestId('claim-prompt')).toBeNull()
  })

  it('drops the prompt when the request was answered elsewhere', () => {
    const { sock, claims } = setup()
    render(<ClaimPrompts store={claims} nameOf={names} />)
    sock.say({ type: 'claim.requested', ...where, by: SAM, since: '', take_after: 20 })
    sock.say({ type: 'claim.answered', ...where, grant: false })
    expect(screen.queryByTestId('claim-prompt')).toBeNull()
  })
})

describe('notices', () => {
  it('tells a former holder who took the feature and whether changes were discarded', () => {
    const onLost = vi.fn()
    const { sock, claims } = setup({ onLost })
    render(<ClaimNotices store={claims} nameOf={names} />)
    sock.say({ type: 'claim.lost', ...where, by: SAM, reason: 'taken', discarded: true })
    expect(screen.getByTestId('claim-lost').textContent).toContain('Sam Brown took over Sketch 1. Your changes were discarded.')
    expect(onLost).toHaveBeenCalledWith(expect.objectContaining({ tab: 'T1', feature: 'sk1', discarded: true }))
    fireEvent.click(screen.getByRole('button', { name: 'Dismiss' }))
    expect(screen.queryByTestId('claim-lost')).toBeNull()
  })

  it('says the sketch was saved when the server committed it, and that nothing was lost otherwise', () => {
    expect(lostText('Sketch 1', SAM, 'taken', false, true)).toBe('Sam Brown took over Sketch 1. Your sketch was saved.')
    expect(lostText('Sketch 1', SAM, 'granted', false, undefined)).toBe('You gave Sketch 1 to Sam Brown. No changes were lost.')
  })

  it('says by whom and when a sketch was restored from a draft', () => {
    const { sock, claims } = setup()
    render(<ClaimNotices store={claims} nameOf={names} />)
    sock.say({ type: 'sketch.opened', ...where, restored: { by: SAM, updated: '2026-12-27T09:30:00Z' } })
    expect(screen.getByTestId('claim-restored').textContent).toContain("Restored from Sam Brown's draft")
    expect(restoredText(SAM, 'not a time')).toBe("Restored from Sam Brown's draft.")
  })
})

describe('the feature list', () => {
  const outputs = {
    folders: [],
    features: [{ id: 'sk1', name: 'Sketch 1', type: 'sketch', suppressed: false, hidden: false, error: null }],
    rollback: 1,
    revision: 1,
  } as unknown as Parameters<typeof FeatureList>[0]['outputs']
  const edits = { busy: false, disabled: false } as unknown as Parameters<typeof FeatureList>[0]['edits']

  it('marks a claimed feature with its holder\'s initials', () => {
    render(<FeatureList outputs={outputs} selected={null} edits={edits} onSelect={() => {}} claims={new Map([['sk1', { name: 'Sam Brown', colour: '#4363d8' }]])} />)
    const badge = screen.getByTestId('claim-badge')
    expect(badge.textContent).toBe('SB')
    expect(badge.style.background).toBe('rgb(67, 99, 216)')
  })

  it('shows no badge without a claim', () => {
    render(<FeatureList outputs={outputs} selected={null} edits={edits} onSelect={() => {}} />)
    expect(screen.queryByTestId('claim-badge')).toBeNull()
  })
})

describe('knowing who holds what', () => {
  it('forgets a claim that the server says nobody holds now', () => {
    const { sock, claims } = setup()
    sock.say(claimed)
    claims.leave()
    sock.sent.length = 0
    claims.verify()
    const ask = sock.sent.find((m) => m.type === 'watch')!
    sock.say({ type: 'error', id: ask.id, for: 'watch', message: 'nobody holds it' })
    expect(Object.keys(claims.getState().claims)).toEqual([])
  })

  it('keeps a claim that still stands, and stops the stream the check started', () => {
    const { sock, claims } = setup()
    sock.say(claimed)
    claims.leave()
    sock.sent.length = 0
    claims.verify()
    const ask = sock.sent.find((m) => m.type === 'watch')!
    sock.say({ ...claimed, type: 'watching', id: ask.id })
    expect(Object.keys(claims.getState().claims)).toEqual(['T1/sk1'])
    expect(sock.sent).toContainEqual({ type: 'unwatch', document: 'doc-1', tab: 'T1', feature: 'sk1' })
  })
})
